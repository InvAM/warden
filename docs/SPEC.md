# Warden — specification (contract between backend and frontend)

Warden is Pattern's self-hosted error monitoring platform. Applications report errors with the **official Sentry SDKs**
(they only change the DSN). Warden ingests them, groups them into issues, shows stack traces and sends alerts.
UI language: **Spanish** (es-PE). Code, comments, identifiers: English.

## Layout

```
warden/
  backend/    Django 6.1 + DRF, Python >= 3.12 (QA server: Debian 13, Python 3.13). Package `warden` (settings, urls).
  frontend/   React 19 + Vite + TypeScript SPA. `npm run build` -> frontend/dist, served by Django (whitenoise + SPA fallback).
  deploy/qa/  systemd + nginx + certbot (QA host)
  docs/       this file
  brand/      icon.svg, tokens
```

Dev: Django `runserver` on `127.0.0.1:8000`; Vite on `5173` proxies `/api` to it. Prod: gunicorn on `127.0.0.1:8791` behind nginx,
same origin for SPA and API (`https://warden.patternqa.com`).

## Configuration (backend env vars)

| Var | Default | Notes |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | dev-only fallback when DEBUG | required when `DEBUG=false` |
| `DEBUG` | `false` | |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | comma list |
| `CSRF_TRUSTED_ORIGINS` | derived from `WARDEN_PUBLIC_URL` | comma list |
| `DATABASE_URL` | `sqlite:///<backend>/db.sqlite3` | prod: `postgres://user:pass@127.0.0.1:5432/warden` |
| `WARDEN_PUBLIC_URL` | `http://localhost:8000` | used to build DSNs and links in alerts |
| `GOOGLE_CLIENT_ID` | empty | **Web application** OAuth client (Google Identity Services) |
| `ALLOWED_EMAIL_DOMAINS` | empty = any | comma list, e.g. `pattern.pe` |
| `WARDEN_DEV_LOGIN` | `false` | enables `POST /api/auth/dev-login`; ignored unless `DEBUG=true` |
| `EVENT_RETENTION_DAYS` | `30` | |
| `WARDEN_DEFAULT_RATE_LIMIT` | `600` | events per minute and project unless the project overrides it; `0` = unlimited |
| `TRUST_PROXY` | `false` | `true` -> `SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO','https')`, secure cookies |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL` | Django defaults / `warden@localhost` | alerts |

## Data model

- **User**: Django user; `email` unique (use email as username), `first_name/last_name` or `name`, `picture` URL (profile model or custom user — custom user `accounts.User` preferred, set before first migration).
- **Organization**: `name`, `slug` (unique, auto from name), `created_at`.
- **Membership**: `organization`, `user`, `role` ∈ `owner | admin | member`, `created_at`. Unique (org, user).
- **Invitation**: `organization`, `email` (lowercase), `role`, `created_at`, `invited_by`. Unique (org, email). On login, pending invitations for the user's email become memberships and are deleted.
- **Project**: `organization`, `name`, `slug` (unique within org), `platform` (see list), `issue_counter` (int, for short ids), `rate_limit_per_minute` (null = default, 0 = unlimited), `created_at`.
- **RateLimitWindow**: `project`, `window_start` (minute), `count`. Shared by all gunicorn workers; windows older than 1 h are deleted by the worker.
- **ProjectKey**: `project`, `label`, `public_key` (32 hex, unique), `active`, `created_at`.
- **Issue**: `project`, `short_id` (int, per project, from `issue_counter`), `fingerprint` (hex hash, unique per project), `title`, `culprit`, `level`, `platform`, `status` ∈ `unresolved | resolved | ignored`, `first_seen`, `last_seen`, `times_seen`, `first_release`, `last_release`, `metadata` JSON (`type`, `value`, `filename`, `function`), `resolved_at`.
- **Event**: `project`, `issue`, `event_id` (UUID hex, unique per project), `timestamp`, `received_at`, `level`, `platform`, `environment`, `release`, `title`, `message`, `user_key` (stable id for "users affected": user.id or email or username or ip), `tags` JSON (list of `[key, value]`), `data` JSON (normalized payload). Indexes: (issue, timestamp), (project, timestamp), (project, environment), (project, release).
- **AlertSettings** (1:1 Project, created with defaults): `notify_new_issue` (true), `notify_regression` (true), `email_all_members` (false), `email_recipients` JSON list, `slack_webhook_url`, `webhook_url` (generic JSON; also works for Teams/Discord-style incoming webhooks that accept `{"text": ...}`).
- **Notification** (outbox): `project`, `issue` (nullable), `kind` ∈ `new_issue | regression | test`, `status` ∈ `pending | sent | failed`, `attempts`, `last_error`, `created_at`, `sent_at`. Processed by the worker.

Platforms: `javascript, react, nextjs, vue, angular, node, express, python, django, flask, fastapi, php, laravel, java, spring, dotnet, go, ruby, react-native, flutter, android, apple, other`.

## Ingestion (Sentry protocol)

DSN: `{scheme}://{public_key}@{host}/{project_id}` built from `WARDEN_PUBLIC_URL` (project_id = numeric `Project.id`).
If `WARDEN_PUBLIC_URL` has a path prefix it goes before the project id, as Sentry does.

Endpoints (csrf-exempt, no session auth, CORS open: `Access-Control-Allow-Origin: *`, allow headers
`x-sentry-auth, content-type, content-encoding, sentry-trace, baggage`, methods `POST, OPTIONS`, expose `x-sentry-rate-limits, retry-after`):

- `POST /api/<project_id>/envelope/` — modern SDKs.
- `POST /api/<project_id>/store/` — legacy JSON event.

Auth: public key from `X-Sentry-Auth: Sentry sentry_key=..., sentry_version=7, ...`, or `?sentry_key=` query param, or the `dsn`
in the envelope header. Key must exist, be active and belong to `<project_id>`; else `401 {"detail": ...}`. Unknown project: 404.

Body: honour `Content-Encoding: gzip | deflate | br` (br optional via `brotli`). Limits: 20 MB compressed body, 20 MB decompressed,
1 MB per event item -> `413`. Malformed -> `400`. Bodies without `Content-Length` (`Transfer-Encoding: chunked`, e.g. `@sentry/node`)
are read from the de-chunked `wsgi.input` with the same cap.

Rate limit: each envelope's event items (or the `/store/` event) count against the project's per-minute window. A batch that does not
fit is rejected whole with `429`, `Retry-After: <s>` and `X-Sentry-Rate-Limits: <s>:error;default;security:project:rate_limited`
(SDKs then stop sending errors until the window ends). Envelopes without events (sessions, client reports…) are not counted.

Envelope format: line 1 = envelope header JSON; then repeated: item header JSON line; payload of `length` bytes if `length` given
(followed by optional `\n`), otherwise up to next `\n`. Item types: `event` -> ingest; `transaction`, `session`, `sessions`,
`attachment`, `client_report`, `check_in`, `profile`, `replay_*`, `statsd`, `span`, unknown -> accept and ignore.
Response `200 {"id": "<event_id>"}` (event_id from envelope header or event, generated if missing).

Normalization (store result in `Event.data`):
- `timestamp`: float epoch or ISO string; default now. Future timestamps clamp to now.
- `level`: default `error`. `platform`: default `other`.
- `exception`: `{"values": [...]}` or a bare list. Each value: `type`, `value`, `module`, `mechanism`, `stacktrace.frames[]`
  (frame keys: `filename, abs_path, module, function, lineno, colno, in_app, context_line, pre_context, post_context, vars`).
  Frames are oldest -> newest (Sentry order). Also accept `threads.values[].stacktrace` when there is no exception stacktrace.
  Frames from `node_modules`, `@sentry/*`, the Sentry CDN, browser extensions or the SDK wrapper `sentryWrapped` are forced to
  `in_app: false` (browser SDKs mark every URL frame as in-app).
- `message`: string, or `logentry: {message, formatted, params}`.
- `breadcrumbs`: `{"values": [...]}` or list.
- `tags`: dict or list of pairs -> list of `[key, value]` (strings). Add implicit tags: `environment`, `release`, `level`,
  `server_name`, `transaction`, `browser`/`os`/`runtime` names from contexts when present.
- `user`, `request`, `contexts`, `sdk`, `extra`, `modules`, `environment` (default `production`), `release`, `server_name`,
  `transaction`, `fingerprint`, `logger`.

Grouping -> `fingerprint` hash (sha1 hex):
1. If event has `fingerprint`, use it, replacing `{{ default }}` / `{{default}}` with the default components.
2. Default with exception: for each exception value: `type` + frames (in-app frames if any are in-app, else all frames), each frame
   as `module or normalized filename` + `function` (no line numbers; strip query strings/hashes; strip
   webpack/cache-busting hashes like `main.3f2a1b.js` -> `main.js`). If no frames: `type` + `value`.
3. Else message: `logentry.message` (template) or `message` or `logentry.formatted`.
4. Else title.

Title: `"{type}: {value}"` (first exception = outermost i.e. last value in list) truncated to 200; or message first line; or `<unlabeled event>`.
Culprit: `transaction` if set, else last in-app frame `"{module or filename} in {function}"`.

Issue upsert (transactional, safe under concurrency): create with next `short_id`, or update `last_seen`, `times_seen += 1`,
`last_release`, `level`. If existing issue was `resolved` -> set `unresolved` (regression). New issue -> Notification `new_issue`
(if enabled); regression -> Notification `regression` (if enabled). Ignored issues keep counting but don't notify.
Duplicate `event_id` for the project -> ignore (still 200).

## Web API (session auth)

JSON, camelCase keys, timestamps ISO 8601 UTC. Session cookie + CSRF: `GET /api/auth/config` sets the `csrftoken` cookie; the SPA
sends `X-CSRFToken` on POST/PUT/PATCH/DELETE. Errors: `{"detail": "message in Spanish"}` with proper status (400/401/403/404/409).
Not logged in -> 401. Not a member -> 404. Insufficient role -> 403.

Roles: `member` reads everything in the org and changes issue status. `admin` also manages projects, keys, alerts, members
(except owners). `owner` everything, including owners and deleting the org. The last owner cannot leave/be demoted.

### Auth
- `GET /api/auth/config` -> `{googleClientId, allowedDomains: string[], devLogin: bool}`
- `POST /api/auth/google {credential}` -> `{user}`. `credential` = Google ID token from Google Identity Services; verify with
  `google.oauth2.id_token.verify_oauth2_token` (audience `GOOGLE_CLIENT_ID`), require `email_verified`, domain in `ALLOWED_EMAIL_DOMAINS`
  (403 otherwise). Create/update user (name, picture), accept invitations, `login()`.
- `POST /api/auth/dev-login {email, name?}` -> `{user}` (404 when disabled). Same domain rule.
- `POST /api/auth/logout` -> 204
- `GET /api/me` -> `{user: User, organizations: OrgSummary[]}`

`User = {id, email, name, picture}`; `OrgSummary = {slug, name, role}`.

### Organizations
- `POST /api/orgs {name}` -> `OrgSummary` (creator = owner)
- `GET /api/orgs/{org}` -> `OrgSummary`; `PATCH {name}` (admin+); `DELETE` (owner) -> 204
- `GET /api/orgs/{org}/members` -> `{members: Member[], invitations: Invitation[]}`
  `Member = {userId, email, name, picture, role, joinedAt}`; `Invitation = {email, role, createdAt}`
- `POST /api/orgs/{org}/invitations {email, role}` (admin+; only owner may invite owners). If a user with that email exists ->
  membership created immediately, returns `201 {member}`; else `201 {invitation}`. Domain rule applies (400).
- `DELETE /api/orgs/{org}/invitations/{email}` (admin+) -> 204
- `PATCH /api/orgs/{org}/members/{userId} {role}` (admin+; owner role changes only by owner) -> `Member`
- `DELETE /api/orgs/{org}/members/{userId}` (admin+, or self = leave) -> 204

### Projects
- `GET /api/orgs/{org}/projects` -> `ProjectSummary[]`
  `ProjectSummary = {id, slug, name, platform, createdAt, unresolvedCount, events24h, series24h: number[24]}` (hourly counts, oldest first, last bucket = current hour)
- `POST /api/orgs/{org}/projects {name, platform}` (admin+) -> `Project` (also creates one key labelled "Default" and AlertSettings)
- `GET /api/orgs/{org}/projects/{project}` -> `Project = ProjectSummary + {dsn, rateLimitPerMinute, defaultRateLimitPerMinute}`
  (dsn of first active key, or null; `rateLimitPerMinute` null = server default, 0 = unlimited)
- `PATCH {name?, platform?, rateLimitPerMinute?}` (admin+) -> `Project`; `DELETE` (admin+) -> 204
- `GET .../projects/{project}/keys` -> `Key[]`; `Key = {id, label, publicKey, dsn, active, createdAt}`
- `POST .../keys {label}` (admin+) -> `Key`; `PATCH .../keys/{id} {label?, active?}`; `DELETE .../keys/{id}` -> 204
- `GET .../alerts` -> `Alerts = {notifyNewIssue, notifyRegression, emailAllMembers, emailRecipients: string[], slackWebhookUrl, webhookUrl}`;
  `PUT .../alerts Alerts` (admin+) -> `Alerts`; `POST .../alerts/test` (admin+) -> `202 {queued: true}`
- `GET .../environments` -> `string[]` (distinct, from events, sorted)
- `GET .../releases` -> `{version, firstSeen, lastSeen, eventCount}[]` (most recent first, max 100)

### Issues
- `GET .../projects/{project}/issues?status=unresolved|resolved|ignored|all&query=&environment=&release=&level=&sort=lastSeen|firstSeen|count|users&page=1&limit=25`
  -> `{results: IssueSummary[], total, page, pages}`. Default `status=unresolved`, `sort=lastSeen`. `query` matches title/culprit
  (icontains) or exact short id like `BACKEND-12`. `environment`/`release` keep issues that have at least one event with that value
  (and `count`/`userCount`/series are computed over those events when filtering by environment).
  `IssueSummary = {id, shortId, title, culprit, level, platform, status, firstSeen, lastSeen, count, userCount, metadata: {type, value, filename, function}, series24h: number[24]}`
  `shortId = "{PROJECT_SLUG_UPPER}-{short_id base36 upper}"`
- `PATCH .../issues {ids: number[], status}` -> `{updated: n}` (member+)
- `GET .../issues/{id}` -> `IssueDetail = IssueSummary + {firstRelease, lastRelease, environments: {name, count}[], tags: {key, totalValues, topValues: {value, count}[]}[] (top 5 values for up to 15 keys), series14d: number[14] (daily, oldest first), latestEventId, oldestEventId}`
- `PATCH .../issues/{id} {status}` -> `IssueDetail`; `DELETE .../issues/{id}` (admin+) -> 204 (deletes its events)
- `GET .../issues/{id}/events?page=&limit=` -> `{results: EventSummary[], total, page, pages}` newest first;
  `EventSummary = {eventId, timestamp, title, level, environment, release, user: object|null}`
- `GET .../issues/{id}/events/{eventId | "latest" | "oldest"}` -> `EventDetail`

```
EventDetail = {
  eventId, issueId, timestamp, receivedAt, level, platform, environment, release, title, message, culprit,
  tags: [key, value][], user: object|null, request: object|null, contexts: object, sdk: object|null, extra: object,
  fingerprint: string[], transaction: string|null, serverName: string|null,
  exception: {values: [{type, value, module, mechanism, stacktrace: {frames: Frame[]}|null}]} | null,   // frames oldest -> newest
  threads: object|null,
  breadcrumbs: {timestamp, type, category, level, message, data}[],
  previousEventId: string|null, nextEventId: string|null    // older / newer event of the same issue
}
Frame = {filename, absPath, module, function, lineno, colno, inApp, contextLine, preContext: string[], postContext: string[], vars: object|null}
```

## Notifications / worker

`python manage.py warden_worker` (long-running; systemd service): every 5 s sends pending notifications (max 5 attempts, backoff),
and once a day (and at startup) deletes events older than `EVENT_RETENTION_DAYS` and issues with no remaining events.
`python manage.py warden_worker --once` processes the queue and cleanup once and exits (tests, cron).

- Email: subject `[Warden] {project} · Nuevo error: {title}` / `Regresión: {title}`; recipients = `email_recipients` ∪ (all org members if
  `email_all_members`). Plain text + simple HTML, link to `{WARDEN_PUBLIC_URL}/{org}/{project}/issues/{id}`.
- Slack: incoming webhook, `{"text": ..., "blocks": [...]}` with title, culprit, environment, link.
- Generic webhook: `POST` JSON `{"text": "...", "event": kind, "project": {...}, "issue": {...}, "url": "..."}`.

## Frontend

Routes:
- `/login` — Google Sign-In button (Google Identity Services script `https://accounts.google.com/gsi/client`); dev-login form when `devLogin`.
- `/` — redirect to first org, or "create organization" screen.
- `/:org` — projects grid (name, platform, unresolved count, 24h sparkline) + "Nuevo proyecto".
- `/:org/settings` — org name, members (roles), invitations.
- `/:org/projects/new` — choose platform + name -> created -> setup instructions (DSN + install/init snippet for the platform).
- `/:org/:project` — issues list: status tabs (Sin resolver / Resueltos / Ignorados / Todos), search, environment & release filters,
  sort, bulk select + resolve/ignore, each row: level color, title, culprit, shortId, count, users, sparkline, first/last seen (relative).
- `/:org/:project/issues/:id` — header (title, culprit, shortId, level, status actions, counts, first/last seen, releases), charts
  (24h / 14d), tags distribution, event navigator (oldest / older / newer / latest), exception + stack trace (most recent call first,
  in-app toggle, expandable context lines with line numbers, vars), breadcrumbs table, request, user, contexts cards, raw JSON view.
- `/:org/:project/settings` — general (name, platform, delete), Client keys / DSN (copy, add, disable) + setup snippets, Alerts form + "Enviar prueba".

Brand (Pattern design system, from pattern.pe):
- Accent green `#00C26F` (hover `#00A35D`, fg `#007A45`, soft `#E6FBF1`, 900 `#003B22`), ink `#111111`, black `#0A0A0A`,
  graphite `#1F1F1F`, paper `#FAFAFA`, slate 100 `#F2F2F2` 200 `#E5E5E5` 300 `#D1D1D1` 400 `#A3A3A3` 500 `#737373` 700 `#4A4A4A` 900 `#2A2A2A`.
- Fonts: Space Grotesk (headings), Inter (UI text), JetBrains Mono (code/stack traces) from Google Fonts.
- Light and dark themes (dark: bg `#0A0A0A`, elevated `#1F1F1F`). Level colors: fatal/error red, warning amber, info blue, debug gray.
- Logo: `brand/icon.svg` (watchtower with green searchlight). Product name "Warden", tagline "by Pattern".
