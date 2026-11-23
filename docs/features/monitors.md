# Monitors: cron monitors and uptime monitors

Backend app `backend/monitors/`, frontend module `frontend/src/features/monitors/` (routes `/:org/:project/crons…` and
`/:org/:project/uptime…`, sidebar entries "Crons" and "Uptime").

## Cron monitors (Sentry Crons compatible)

Applications report the runs of their scheduled jobs with the official Sentry SDKs (only the DSN changes) or plain HTTP.
Warden expects a check-in on every scheduled run; missed runs, failures and hung runs open incidents and notify.

### SDK compatibility

| SDK | API | Verified |
| --- | --- | --- |
| `sentry-sdk` (Python) | `@sentry_sdk.crons.monitor(monitor_slug=…, monitor_config=…)`, `with monitor(…)`, `capture_checkin(…)` | `tests/test_monitors_sdk_e2e.py` (2.72.0 against `live_server`) |
| `@sentry/node` | `Sentry.withMonitor(slug, fn, config)`, `Sentry.captureCheckIn(checkIn, config)` | `scripts/monitors-node-e2e/` (11.2.0, manual) |
| `sentry/sentry` (PHP), Laravel | `\Sentry\withMonitor()`, `captureCheckIn()`, `->sentryMonitor()` | same envelope item (not run here) |
| any (curl, CI) | HTTP endpoint below | `tests/test_monitors_ingest.py` |

`monitor_config` (snake_case on the wire; the Node SDK converts its camelCase options):

```jsonc
{
  "schedule": {"type": "crontab", "value": "0 3 * * *"},      // or {"type": "interval", "value": 2, "unit": "hour"}
  "timezone": "America/Lima",          // IANA name, default UTC
  "checkin_margin": 5,                 // minutes, default 1
  "max_runtime": 30,                   // minutes, default 30
  "failure_issue_threshold": 1,        // consecutive failures before an incident, default 1
  "recovery_threshold": 1,             // consecutive OKs to resolve it, default 1
  "owner": "user:ana@pattern.pe"       // optional: user:<email>, user:<id> or an email of an org member
}
```

A check-in carrying `monitor_config` creates the monitor (slug = slugified `monitor_slug`, max 50 chars) or updates its
schedule/thresholds (name, owner set in the UI and notification targets are kept). Without config, check-ins for unknown
monitors are rejected (404 on HTTP, dropped in envelopes). Closing check-ins (`ok`/`error` with a `check_in_id`) that
arrive *before* the check-in that carries the config (`@sentry/node` sends both concurrently for fast jobs) are buffered
for 10 minutes and replayed when the monitor is created. Max 1000 cron monitors per project.

### Ingestion

- **Envelope item** `check_in` on `POST /api/<project_id>/envelope/` (registered with `ingest.hooks.register_item_handler`).
  Payload: `{check_in_id, monitor_slug, status, duration?, environment?, release?, monitor_config?, contexts.trace.trace_id?}`.
  Invalid check-ins are logged and dropped; the envelope still gets 200. Check-ins never count against the rate limit.
- **HTTP** (as Sentry/Relay): `GET|POST /api/<project_id>/cron/<monitor_slug>/<public_key>/?status=in_progress|ok|error&check_in_id=&environment=&duration=`
  or `/api/<project_id>/cron/<monitor_slug>/` with the key in `X-Sentry-Auth` / `?sentry_key=`. A POST with
  `Content-Type: application/json` may send the whole check-in (including `monitor_config`) in the body; query values fill
  missing fields. `duration` is in seconds. Responses (CORS open): `202 {"id": "<check_in_id hex>"}`;
  paused monitor `202 {"id": null, "detail": …}`; `400` invalid status/UUID/duration/config; `401` missing/invalid/
  inactive key or key of another project; `404` unknown project or monitor; `405` other methods.

### State machine (per monitor environment)

- Each environment (`environment`, default `production`) has its own status (`pending | ok | error | missed | timeout`),
  `last_checkin` and `next_checkin`. Like Sentry, expectations start with the first check-in (`pending` until then).
- A new check-in stores `expected_time` (= the environment's `next_checkin`) and moves `next_checkin` to the next
  scheduled time after now (crontab) or now + interval (interval schedules).
- `ok`/`error` with the `check_in_id` of an `in_progress` check-in closes it (duration = elapsed unless sent). Without an id
  (missing, nil UUID or `latest`) it closes the newest `in_progress` check-in of that environment, otherwise it is a new
  check-in (heartbeat). A repeated `in_progress` is a heartbeat. Updates to finished check-ins are ignored (a late result
  for a `timeout` only records the duration).
- Worker job `monitors.crons` (every 20 s): `in_progress` older than `max_runtime` → `timeout`; no check-in by
  `next_checkin + checkin_margin` → synthetic `missed` check-in at the expected time (at most 10 per pass; after a longer
  outage it skips ahead to the next future slot).
- Incidents (`MonitorIncident`): after `failure_issue_threshold` consecutive failures (error/missed/timeout) an incident
  opens; after `recovery_threshold` consecutive `ok` it resolves. "Consecutive" follows the runs' start times, so a run that
  finishes or times out late never overrides a newer result. Paused monitors drop check-ins and are never marked missed;
  muted monitors record incidents without notifying.

### Schedules

Crontab (5 fields or `@hourly/@daily/@weekly/@monthly/@yearly`) parsed with `croniter` and evaluated on the wall clock of
the monitor's timezone. DST: a local time that does not exist (spring forward) is expected one gap later; a repeated
local time (fall back) is expected once (first occurrence). Intervals: `minute`/`hour` are absolute durations; `day`,
`week`, `month`, `year` keep the local wall-clock time across DST. See `monitors/schedule.py` and
`tests/test_monitors_schedule.py`.

## Uptime monitors

HTTP(S) checks every 1/5/10/30/60 minutes. Fields: name, URL, method, headers, optional body, interval, timeout (1–30 s),
expected status codes (`2xx`, `200-299,301`, `200,204`), optional "response contains" text (first MB of the body), follow
redirects (max 5), environment label, active, failure/recovery thresholds (default 1/1), certificate warning days (14).

- Worker job `monitors.uptime` (every 10 s) claims due monitors (`SELECT … FOR UPDATE SKIP LOCKED` on PostgreSQL, up to
  `WARDEN_UPTIME_BATCH`), runs the HTTP requests in a bounded thread pool (`WARDEN_UPTIME_WORKERS`, no DB access in the
  threads) and records `UptimeCheck` rows in the worker thread.
- **SSRF protection**: for every connection (including each redirect hop) the host is resolved and *every* address must be
  public (`ipaddress.is_global`, not multicast; IPv4-mapped IPv6 unwrapped), otherwise the check fails with "La dirección …
  es privada o interna". The socket connects to the validated address itself (no DNS rebinding window). Environment proxies
  are never used. URLs with credentials, `Host`/`Content-Length`/`Transfer-Encoding`/`Connection` headers and CR/LF in
  header values are rejected. `Authorization`/`Cookie` headers are dropped when a redirect changes origin; 303 (and
  301/302 for non-GET) switch to GET without body. `WARDEN_UPTIME_ALLOW_PRIVATE=true` disables the address check (internal
  services).
- TLS is verified against certifi's CA bundle; an invalid/expired certificate is a failed check. For https URLs the leaf
  certificate's `notAfter` is stored (`sslExpiresAt`, `sslDaysLeft`); when it is within `sslWarningDays` one `ssl_expiry`
  notification is sent per certificate.
- Incidents (`UptimeIncident`) open after `failureThreshold` consecutive failed checks and resolve after
  `recoveryThreshold` successful ones; the notification on recovery includes the downtime.

## Notifications

Own outbox `MonitorNotification` (kinds `cron_failure`, `cron_recovery`, `uptime_down`, `uptime_up`, `ssl_expiry`, `test`)
delivered by the worker job `monitors.notifications` (every 5 s) with the senders of `alerts/senders.py` (`send_email`,
`slack_payload` + `post_json`). Max 5 attempts with exponential backoff (30 s · 2ⁿ), a 2-minute lease, and channels already
delivered are never re-sent. Targets per monitor: all org members, chosen members (`notifyUserIds`, only current active
members are mailed), the cron monitor's owner, a Slack incoming webhook and a generic webhook
(`{"text", "event", "project", "monitor", "incident", "details", "url"}`). A monitor without targets records incidents
but queues nothing. The message is a snapshot taken when the incident changed.

## Retention

Worker job `monitors.retention` (every 6 h): deletes check-ins (except `in_progress`), uptime checks, resolved incidents
and sent/failed notifications older than `WARDEN_MONITORS_RETENTION_DAYS` (default 90), plus buffered pending check-ins
older than 1 h.

## Configuration

| Var | Default | Notes |
| --- | --- | --- |
| `WARDEN_UPTIME_ALLOW_PRIVATE` | `false` | allow uptime checks to private/loopback/link-local/metadata addresses |
| `WARDEN_UPTIME_WORKERS` | `8` | concurrent uptime checks (1–32) |
| `WARDEN_UPTIME_BATCH` | `50` | max checks started per worker turn |
| `WARDEN_MONITORS_RETENTION_DAYS` | `90` | check-ins, uptime results, incidents, notifications |

Read from Django settings if defined there, else from the environment (`monitors/conf.py`).

## Web API (session auth)

Members read; admins/owners write (403 otherwise; non-members 404). Base: `/api/orgs/{org}/projects/{project}`.

### Cron monitors

- `GET /monitors?window=24h|7d&environment=` → `CronMonitor[]`
- `POST /monitors` (admin) `{name, slug?, schedule, timezone?, checkinMargin?, maxRuntime?, failureIssueThreshold?,
  recoveryThreshold?, ownerId?, notifyAllMembers?, notifyUserIds?, slackWebhookUrl?, webhookUrl?}` → `201 CronMonitor`
  (409 duplicate slug, 400 invalid schedule/timezone/members)
- `GET /monitors/{slug}?window=&environment=` → `CronMonitor`; `PATCH|PUT` (admin, same fields + `status: active|paused`,
  `muted`) → `CronMonitor`; `DELETE` (admin) → 204
- `GET /monitors/{slug}/checkins?environment=&status=&page=&limit=` → `{results: CheckIn[], total, page, pages}` (newest first)
- `GET /monitors/{slug}/incidents` → `CronIncident[]` (latest 100)
- `POST /monitors/{slug}/test-notification` (admin) → `202 {queued: true}`
- `POST /monitors/schedule-preview` `{schedule, timezone}` → `{schedule, timezone, nextRuns: string[5]}` (400 if invalid)

```
CronMonitor = {id, slug, name, status: "active"|"paused", muted, health: "pending"|"ok"|"error"|"missed"|"timeout"|"paused",
  schedule: {type:"crontab", value} | {type:"interval", value, unit}, scheduleLabel, timezone, checkinMargin, maxRuntime,
  failureIssueThreshold, recoveryThreshold, owner: {id, email, name}|null, notifyAllMembers, notifyUserIds: number[],
  slackWebhookUrl, webhookUrl, createdAt, lastCheckIn, nextCheckIn,
  environments: {name, status, lastCheckIn, nextCheckIn, nextCheckInLatest, openIncident: {id, startedAt}|null}[],
  timeline: {window, start, bucketSeconds, buckets: {ok, error, missed, timeout, inProgress}[]}}   // 24 × 1 h or 56 × 3 h
CheckIn = {id, checkInId (hex), status, environment, duration (s)|null, expectedTime, traceId, release, createdAt, updatedAt}
CronIncident = {id, environment, startedAt, resolvedAt, durationSeconds, failureStatus}
```

### Uptime monitors

- `GET /uptime` → `UptimeMonitor[]`; `POST /uptime` (admin) `UptimeConfig` (only `url` required) → `201 UptimeMonitor`
- `GET /uptime/{id}` → `UptimeMonitor`; `PATCH|PUT` (admin) → `UptimeMonitor`; `DELETE` (admin) → 204
- `GET /uptime/{id}/checks?status=up|down&page=&limit=` → paginated `UptimeCheck`
- `GET /uptime/{id}/incidents` → `UptimeIncident[]`
- `GET /uptime/{id}/series?window=24h|7d|30d` → `{window, bucketSeconds, points}` (24 h: raw checks `{t, ms, status}`;
  7 d / 30 d: hourly `{t, ms (avg of successful checks), up, down}`)
- `POST /uptime/{id}/check` (admin) → runs the check now and records it → `UptimeCheck`
- `POST /uptime/test` (admin) `UptimeConfig` → dry run, nothing stored → `{status, statusCode, responseTimeMs, error,
  finalUrl, sslExpiresAt, sslDaysLeft}`
- `POST /uptime/{id}/test-notification` (admin) → `202 {queued: true}`

```
UptimeConfig = {name, url, method, headers: {[k]: v}, body, intervalMinutes: 1|5|10|30|60, timeoutSeconds, expectedStatus,
  responseContains, followRedirects, environment, active, failureThreshold, recoveryThreshold, sslWarningDays,
  notifyAllMembers, notifyUserIds, slackWebhookUrl, webhookUrl}
UptimeMonitor = UptimeConfig + {id, status: "pending"|"up"|"down"|"paused", lastCheckedAt, nextCheckAt, sslExpiresAt,
  sslDaysLeft, uptime: {"24h", "7d", "30d"} (percent | null), avgResponseMs24h, series24h: (ms|null)[24],
  openIncident: UptimeIncident|null, lastCheck: UptimeCheck|null, createdAt}
UptimeCheck = {id, status: "up"|"down", statusCode, responseTimeMs, error, finalUrl, checkedAt}
UptimeIncident = {id, startedAt, resolvedAt, downtimeSeconds, error, statusCode}
```

Header values (and the body) are returned as `••••` to members; admins see them.

## Models and migrations

`monitors/migrations/0001_initial.py`: `Monitor`, `MonitorEnvironment`, `CheckIn`, `MonitorIncident`, `PendingCheckIn`,
`UptimeMonitor`, `UptimeCheck`, `UptimeIncident`, `MonitorNotification`. No changes to other apps' models.

## Dependencies

`croniter==6.2.4` and `python-dateutil==2.9.0.post0` (pure Python). Uptime checks use `urllib3` and `certifi`, already
installed with `requests`.

## Node SDK check (manual)

```bash
cd scripts/monitors-node-e2e
npm install --no-audit --no-fund          # @sentry/node pinned to 11.2.0; node_modules is gitignored
WARDEN_DSN="http://<key>@127.0.0.1:8105/<project_id>" npm start
```

It runs a successful `withMonitor` job (crontab config), a failing one (interval config), and a manual
`captureCheckIn` pair; expect monitors `node-backup` (ok), `node-failing` (error, incident) and `node-manual` (ok, 1.5 s).
`@sentry/node` uploads with `Transfer-Encoding: chunked`, so run Warden behind gunicorn (or waitress on Windows), not
`runserver`.

## Limitations

- One `MonitorEnvironment` per environment name; no per-environment schedules (same as Sentry).
- The `missed` back-fill is capped at 10 slots per pass; longer gaps are skipped.
- Uptime checks run inside the single `warden_worker` loop: a batch blocks it for at most the longest timeout (≤ 30 s).
- No HTTP/2, no client certificates, no custom CA bundle for uptime checks; the body match reads only the first MB.
- Owners can only be users (`team:` owners from SDK configs are ignored).
