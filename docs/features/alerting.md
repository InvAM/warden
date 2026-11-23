# Alerting: alert rules, metric alerts and inbound filters

Feature branch `feat/alerting`. Owns `backend/alerts/` (models + migrations) and the new app `backend/filters/`.
Frontend: `frontend/src/features/alerting/`.

It replaces the per-project `AlertSettings` (one form: new issue / regression → email, Slack, webhook) with:

1. **Issue alert rules** — per project, evaluated on every stored event.
2. **Metric alerts** — project-level thresholds on event volume, evaluated every minute, with incidents.
3. **Inbound data filters** — per-project filters that drop events before they are stored or rate limited.

## Permissions

Same as the rest of the API: members (and above) read everything; `admin`/`owner` create, edit, delete and send
tests. Non-members get 404, anonymous 401, members writing get 403. For members, webhook URLs in actions are masked
(`https://hooks.slack.com/…`) because they embed secrets.

## 1. Issue alert rules

### Model `alerts.AlertRule`

| Field | Notes |
| --- | --- |
| `project`, `name`, `enabled` | |
| `match` | `any` (default) / `all` — how conditions combine |
| `filter_match` | `all` (default) / `any` — how filters combine |
| `conditions`, `filters`, `actions` | JSON lists (shapes below), validated by `alerts/schema.py` |
| `frequency` | action interval in minutes: the rule does not fire again **for the same issue** within it (0 = always) |
| `last_fired_at`, `created_by`, `created_at`, `updated_at` | |

`alerts.RuleFireHistory` records every fire (`rule`, `project`, `issue`, `event_id`, `fired_at`, `reasons` = matched
condition types, `notification`). It is also the source of the action-interval check (index on `rule, issue, fired_at`).

**Conditions**

```json
{"type": "first_seen"}                                          // the event created the issue
{"type": "regression"}                                          // a resolved issue became unresolved
{"type": "reappeared"}                                          // an ignored issue received an event
{"type": "event_frequency", "value": 100, "interval": "1h"}     // issue has > value events in interval
{"type": "event_unique_users", "value": 10, "interval": "1d"}   // issue has > value distinct users in interval
```

Intervals: `1m`, `5m`, `15m`, `1h`, `1d`. Windows use the event timestamp. Ignored issues only fire through
`reappeared` (they keep counting, but no other condition alerts on them).

**Filters**

```json
{"type": "environment", "value": "production"}
{"type": "level", "match": "gte|eq|lte", "value": "fatal|error|warning|info|debug"}
{"type": "tag", "key": "browser", "match": "eq|ne|contains|starts_with|is_set|not_set", "value": "Chrome"}
{"type": "release", "value": "2.1"}                       // release contains (case-insensitive)
{"type": "issue_age", "comparison": "older|newer", "value": 3, "unit": "minute|hour|day|week"}
{"type": "issue_category", "value": "error|message"}      // error = the event has an exception
```

`contains` / `starts_with` are case-insensitive; `ne` passes when the tag is absent.

**Actions**

```json
{"type": "email", "target": "all_members"}
{"type": "email", "target": "members", "userIds": [3, 7]}         // must be org members; resolved at delivery
{"type": "email", "target": "emails", "emails": ["oncall@pattern.pe"]}
{"type": "slack", "url": "https://hooks.slack.com/services/..."}
{"type": "teams", "url": "https://...", "format": "adaptive|messagecard"}
{"type": "discord", "url": "https://discord.com/api/webhooks/..."}
{"type": "webhook", "url": "https://..."}
```

### Evaluation (`alerts/rules.py`)

Registered with `ingest.hooks.register_event_stored`, so it runs after the event/issue transaction commits and its
errors never fail ingestion (one failing rule does not stop the others). Per event:

1. one query for the project's enabled rules;
2. state conditions (`first_seen`, `regression`, `reappeared`) — no query;
3. filters — in memory on the stored event/issue;
4. frequency conditions only if still needed, and only after the action-interval check. They are bounded:
   skipped entirely when `issue.times_seen <= threshold`, otherwise they count **at most `threshold + 1` rows** of the
   `(issue, timestamp)` index (`COUNT(*) FROM (SELECT ... LIMIT n+1)`), so the cost does not grow with the issue size.
   A separate per-issue counter table was considered and not needed with this bound (no extra write per event);
5. firing locks the rule row (`select_for_update`), re-checks the interval, and creates the `RuleFireHistory` and one
   `Notification` (kind `issue_alert`) with a **snapshot of the rule's actions**.

New projects get a default rule *"Nuevos errores y regresiones"*: `first_seen` or `regression` → email to all members,
interval 0.

### Endpoints

All under `/api/orgs/{org}/projects/{project}`.

| Method & path | Role | Body / response |
| --- | --- | --- |
| `GET /alert-rules` | member | `AlertRule[]` (ordered by name) |
| `POST /alert-rules` | admin | `AlertRuleInput` → `201 AlertRule` |
| `GET /alert-rules/{id}` | member | `AlertRule` |
| `PUT /alert-rules/{id}` | admin | `AlertRuleInput` → `AlertRule` |
| `PATCH /alert-rules/{id}` | admin | partial input (e.g. `{"enabled": false}`) → `AlertRule` |
| `DELETE /alert-rules/{id}` | admin | 204 |
| `POST /alert-rules/{id}/test` | admin | `202 {"queued": true}`; 400 if the rule has no actions |
| `GET /alert-history?rule=&page=&limit=` | member | `{results: RuleFire[], total, page, pages}`, newest first |

```ts
AlertRuleInput = {name, enabled?, match?, filterMatch?, conditions, filters?, actions, frequency?}  // frequency default 30
AlertRule = AlertRuleInput & {id, createdBy: {id, email, name} | null, createdAt, updatedAt, lastFired: string | null}
RuleFire = {id, firedAt, rule: {id, name}, issue: {id, shortId, title, culprit, level, status} | null,
            eventId, reasons: string[], notification: {status, attempts, lastError} | null}
```

Validation errors are `400 {"detail": "<Spanish message>"}`. Limits: 20 conditions / filters / actions, 50 emails per
action, interval ≤ 30 days, URLs `http(s)` ≤ 500 chars.

## 2. Metric alerts

### Models

- `MetricAlert`: `name`, `enabled`, `aggregate` (`count` | `count_unique_users`, or an AI metric below), query
  filter (`environment`, `level` exact, `unresolved_only`; `agent` for AI metrics), `time_window` (minutes: 1, 5, 15, 60, 1440), `threshold_type` (`above` | `below`),
  `critical_threshold`, optional `warning_threshold` / `resolve_threshold`, `actions` (same shapes as rules, may be
  empty), `status` (`ok` | `warning` | `critical`), `last_value`, `last_evaluated_at`.
- `MetricAlertSample` (`alert`, `at`, `value`): one per evaluation, kept 7 days; feeds the chart.
- `MetricIncident` (`severity`, `started_at`, `resolved_at`, `peak_value`) and `MetricIncidentActivity`
  (`kind` = `warning` | `critical` | `resolved`, `value`, `at`).

### AI metrics (`performance/alerting.py`)

Computed over the agent runs (`AgentRun`, by run start) and opinions (`RunScore`) of the window; `environment` and
`agent` (run name) narrow them. Errors-only filters (`level`, `unresolved_only`) are cleared when an AI metric is saved,
and `agent` is cleared for error metrics.

| `aggregate` | Value |
| --- | --- |
| `ai_failed_runs` | runs that failed or had linked errors |
| `ai_failure_rate` | failed / all runs, percent (0 without runs) |
| `ai_tokens` | tokens of the runs (already de-duplicated per run) |
| `ai_p95_duration` | p95 run duration, ms (0 without runs) |
| `ai_negative_scores` | 👎 opinions (value < 0.5) received or changed in the window |

Notifications carry `agent`; the condition reads e.g. *"% de ejecuciones de IA fallidas · agente soporte en 1 h = 100
(crítico > 50)"*. The editor groups metrics (Errores / Agentes de IA), shows the agent filter for AI metrics and,
on a new alert, fills suggested thresholds; `?metric=<aggregate>&agent=<name>` opens it preset (IA page, run page).

### State machine (`alerts/metric.py`)

The periodic job `alerts.metric_alerts` (every 60 s, `warden.periodic`) evaluates each enabled alert: the value over
`(now - window, now]` from `Event` (project/timestamp index), then:

- `above`: critical if `value > critical`, warning if `value > warning`; `below` mirrors with `<`.
- From `ok`, crossing opens an incident. Escalation (warning → critical) and de-escalation (critical → warning, only
  when a warning threshold exists) are recorded as activities of the same incident.
- Without `resolve_threshold` the incident resolves as soon as the value stops crossing. With it, it resolves only when
  `value < resolve` (`> resolve` for `below`); in between the current state is kept (hysteresis).
- Every state change notifies through the alert's actions (Notification kind `metric_alert`, payload with status,
  value and thresholds).
- Changing the definition (aggregate, query, window, thresholds) or disabling the alert silently resolves the open
  incident and resets the status to `ok`.

### Endpoints

| Method & path | Role | Notes |
| --- | --- | --- |
| `GET /metric-alerts` | member | `MetricAlert[]` |
| `POST /metric-alerts` | admin | `MetricAlertInput` → 201 |
| `GET /metric-alerts/{id}?incidents=20` | member | `MetricAlert & {incidents: Incident[], series: {at, value}[]}` |
| `PUT` / `PATCH /metric-alerts/{id}` | admin | full / partial input |
| `DELETE /metric-alerts/{id}` | admin | 204 |
| `POST /metric-alerts/{id}/test` | admin | 202; 400 without actions |

```ts
MetricAlertInput = {name, enabled?, aggregate?, query?: {environment, level, unresolvedOnly}, timeWindow?,
                    thresholdType?, criticalThreshold, warningThreshold?, resolveThreshold?, actions?}
MetricAlert = MetricAlertInput & {id, status, lastValue, lastEvaluatedAt,
              openIncident: {id, severity, startedAt} | null, createdBy, createdAt, updatedAt}
Incident = {id, severity, startedAt, resolvedAt, peakValue, activities: {kind, value, at}[]}
```

`series` = last 24 h of samples, worst value per 5-minute bucket. Threshold consistency is validated (`above`: warning
< critical and resolve ≤ warning/critical; mirrored for `below`; no negatives).

## 3. Notifications (outbox + worker)

`alerts.Notification` gains `rule`, `metric_alert`, `incident` (nullable FKs, `SET_NULL`), `actions` (snapshot) and
`payload` (context). Kinds: `issue_alert`, `metric_alert`, `test` (plus legacy `new_issue` / `regression`). The worker
delivers **only `Notification.actions`**; each action is a channel named `<index>:<type>` in `delivered_channels`, so
retries (5 attempts, exponential backoff) never resend a channel that succeeded. Errors never include webhook URLs.

| Channel | Payload |
| --- | --- |
| Email | one message per email action; subject `[Warden] {project} · {label}: {title}`; plain text + HTML |
| Slack | `{text, blocks}` (headline, facts, "Ver en Warden" button) |
| Teams | `adaptive` (default): `{"type": "message", "attachments": [Adaptive Card 1.4]}` — required by Teams Workflows webhooks; `messagecard`: legacy Office 365 connector `MessageCard` |
| Discord | `{username, content, allowed_mentions: {parse: []}, embeds: [{title, url, color, fields}]}` |
| Webhook | `{text, event, project, issue, url}` + `rule` / `reasons` (issue alerts) or `metricAlert` (metric alerts) |

Labels: `Nuevo error`, `Regresión`, `Reapareció`, `Frecuencia alta`, `Muchos usuarios afectados`; metric alerts
`Crítico` / `Advertencia` / `Resuelto`; tests `Notificación de prueba`.

## 4. Inbound data filters (`filters` app)

`filters.InboundFilterConfig` (1:1 project, created on first save): `browser_extensions`, `localhost`,
`web_crawlers`, `legacy_browsers` + `legacy_browser_list` (subset of `ie_pre_9, ie9, ie10, ie11, safari_pre_6,
opera_pre_15, opera_mini_pre_8, android_pre_4, edge_pre_79`), `error_messages` (globs), `releases` (globs),
`environments` (exact, case-insensitive), `blocked_ips` (IPs / CIDR, v4 and v6).

Registered with `register_event_filter`: it runs on the raw payload **before the rate limit and before
normalization** (one PK query per event; nothing else when the project has no config). The first matching filter
raises `DropEvent(reason)`; the SDK still receives 200. Order: IP, environment, release, localhost, browser
extensions, crawlers, legacy browsers, error messages.

- Browser extensions: Sentry/Relay's known messages (`top.GLOBALS`, `Extension context invalidated`, `can't access
  dead object`, …) and sources of the newest frame (`chrome-extension:`, `moz-extension:`, `safari(-web)-extension:`,
  `ms-browser-extension:`, `webkit-masked-url:`, Facebook / Woopra / Kaspersky scripts…).
- Localhost: `server_name`, `request.url` host or `user.ip_address` in `localhost`, `127.0.0.1`, `::1`, `0.0.0.0`,
  `*.localhost`.
- Crawlers / legacy browsers: `User-Agent` from the event's `request.headers`, else the ingest request's header.
- Globs: `*` any text, `?` one character, everything else literal (so `[object Object]` works), case-insensitive,
  whole string. Error messages are matched against `Type: value` of each exception and the message / logentry.
- IPs: the client IP that sent the event (`TRUST_PROXY` rules from ingest).

`filters.FilteredStat` (`project`, `date` UTC, `reason`, `count`; unique) is incremented atomically per dropped event.
The periodic job `filters.retention` (hourly) deletes stats older than 90 days.

| Method & path | Role | Notes |
| --- | --- | --- |
| `GET /inbound-filters` | member | config + `updatedAt` (null = never saved) + `legacyBrowserChoices: {id, label}[]` |
| `PUT` / `PATCH /inbound-filters` | admin | any subset of `browserExtensions, localhost, webCrawlers, legacyBrowsers, legacyBrowserList, errorMessages, releases, environments, blockedIps` |
| `GET /inbound-filters/stats?days=30` | member | `{days, total, byReason: {reason: n}, series: {date, count}[], reasons: {id, label}[]}` (1–90 days) |

Lists: ≤ 100 entries of ≤ 200 characters, trimmed and de-duplicated; IPs normalized (`192.168.1.5/32` → `192.168.1.5`).

## Periodic jobs

| Name | Every | What |
| --- | --- | --- |
| `alerts.metric_alerts` | 60 s | evaluate enabled metric alerts |
| `alerts.retention` | 1 h | delete fire history older than `EVENT_RETENTION_DAYS`, metric samples older than 7 days |
| `filters.retention` | 1 h | delete filtered-event stats older than 90 days |

## Migrations

- `alerts/0002_rules_metric_alerts` — schema (new models, Notification fields).
- `alerts/0003_alert_settings_to_rules` — data: each `orgs.AlertSettings` with at least one channel becomes a rule
  *"Nuevos errores y regresiones"* (`first_seen` / `regression` per the toggles, match any, interval 0; one action per
  channel: all members, extra emails, Slack, generic webhook). Both toggles off → the rule is created **disabled** so
  the channels are not lost. Settings without channels (they delivered nothing) produce no rule. Pending legacy
  notifications get the same actions snapshot so the worker still delivers them. Reverse is a no-op.
- `alerts/0004_metric_alert_ai` — `MetricAlert.agent`, AI aggregates.
- `filters/0001_initial`.

`orgs.AlertSettings` belongs to the *access* feature, so the model and table are kept (now unused). Whoever drops it
must depend on `("alerts", "0003_alert_settings_to_rules")`; the data migration already tolerates the model missing.

## Code touched outside the owned apps

- `ingest/processing.py`: removed the old synchronous `new_issue` / `regression` enqueueing (rules replace it).
- `orgs/views.py`, `orgs/services.py`, `warden/api_urls.py`: removed `/alerts` and `/alerts/test`; `create_project`
  creates the default rule instead of `AlertSettings`; included `alerts.urls` and `filters.urls`.
- `warden/settings.py` (`filters` in `INSTALLED_APPS`), `pyproject.toml` (isort first-party).
- Frontend: `features.tsx` (registration), `ProjectSettings.tsx` (alerts section → "Filtros de entrada"), `api.ts`
  and `mock/index.ts` (removed the legacy `Alerts` type and calls).
- Tests updated: `test_worker.py`, `test_grouping.py`, `test_api_permissions.py`, `test_spa_and_settings.py` (rule
  notifications are created by the event-stored hook, i.e. on commit; tests use `django_capture_on_commit_callbacks`).

## UI

- Project nav **Alertas** (`/:org/:project/alerts`): tabs *Reglas de issues* (enable switch, condition / filter
  chips, actions, last fired), *Alertas de métricas* (status, summary, current value) and *Historial* (fires with
  issue links, reasons and delivery status; `?rule=` filter).
- Rule editor (`alerts/rules/new`, `alerts/rules/:id`): "Cuando / Si / Entonces" builder, action interval,
  *Enviar prueba*, delete. Read-only for members.
- Metric alert page (`alerts/metrics/new`, `alerts/metrics/:id`): 24 h chart with threshold lines and shaded
  incidents, incident timeline, editor, *Enviar prueba*.
- Project settings → **Filtros de entrada**: 30-day stats (bar chart + per reason), toggles, legacy browser subset,
  glob / environment / IP lists.

## Limitations

- Frequency windows use the event timestamp (late events with old timestamps count at their own time).
- `event_unique_users` counts distinct `user_key`; events without a user are ignored.
- Metric alerts are evaluated sequentially in the single worker loop; the job time grows linearly with the number of
  enabled alerts.
- Inbound filter config changes apply immediately (no cache), at the cost of one indexed query per incoming event.
- No owner/team routing, snoozing or mute schedules.
- The dev mock (`VITE_MOCK`) does not implement the alerting endpoints.
