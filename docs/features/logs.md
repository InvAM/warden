# Logs: log storage and search (Loki-compatible ingestion, LogQL subset, Warden agent)

Backend app `backend/logs/`, frontend module `frontend/src/features/logs/` (project routes `/:org/:project/logs` and
`/:org/:project/logs/settings`; sidebar entry "Logs"; a "Logs de esta traza" section on error events that have a trace).

Three ways in, all authenticated with the project's DSN public key, size-capped, rate-limited, quota-limited and passed
through the privacy scrubbers before anything is stored:

1. **Sentry SDK logs** — envelope item `log` (`sentry_sdk.init(enable_logs=True)`, `sentry_sdk.logger.*`, the logging
   integration; JS `enableLogs: true`).
2. **Loki-compatible push API** — `POST /loki/api/v1/push` (JSON, gzip/deflate JSON, protobuf + snappy). It is the
   transport of the **Warden agent** (`agent/`, below), Warden's own shipper for server logs (files + journald); generic
   shippers that speak the Loki push protocol (Fluent Bit, Vector, OpenTelemetry Collector) work too.
3. **OTLP/HTTP logs** — `POST /otlp/v1/logs` (JSON and protobuf), plus the Sentry-style
   `POST /api/<project_id>/integration/otlp/v1/logs`.

Logs are stored and viewed only in Warden: the Logs page and the web API below.

## Compatibility (verified)

| Client | Path | Verified |
| --- | --- | --- |
| `sentry-sdk` 2.72.0 (Python): `enable_logs=True`, `sentry_sdk.logger.info/error(..., attributes=)`, `LoggingIntegration(sentry_logs_level=INFO)` | envelope `log` item | `tests/test_logs_sdk_e2e.py` (real SDK against `live_server`) and manual smoke against `runserver` |
| Warden agent 1.1.0 (`agent/warden_agent.py`: files + journald; its metrics go to `/agent/v1/metrics`, see `docs/features/servers.md`) | gzip JSON + structured metadata, Basic auth | `tests/test_agent_e2e.py` (the real agent process against `live_server`), `tests/test_agent_*.py`, manual smoke against `runserver` |
| Loki JSON push (Fluent Bit `loki` output, Vector `encoding.codec = "json"`), gzip | JSON | `tests/test_logs_ingest.py`, smoke with `urllib` |
| Loki protobuf push (snappy) | protobuf + snappy `logproto.PushRequest` | encoder in `logs/protobuf.py` used by tests |
| OpenTelemetry SDK / Collector (`otlphttp`) | OTLP JSON and protobuf | `tests/test_logs_ingest.py` |

The `@sentry/node` / browser `enableLogs` path sends the same `log` item format and was not run here.

## Authentication of the push endpoints

| Header | Meaning |
| --- | --- |
| `Authorization: Basic base64(<project id>:<public key>)` | what the Warden agent sends; also Loki clients' `basic_auth`, Fluent Bit `http_user`/`http_passwd`, `https://<id>:<key>@host/loki/api/v1/push` URLs |
| `Authorization: Basic base64(<anything>:<public key>)` or `base64(<public key>:)` | key alone |
| `Authorization: Bearer <public key>` / `X-Warden-Key: <public key>` | key alone (OTLP: `OTEL_EXPORTER_OTLP_LOGS_HEADERS=Authorization=Bearer <key>`) |
| `X-Sentry-Auth: Sentry sentry_key=<key>` / `?sentry_key=` | like the Sentry endpoints |

Unknown or inactive key, or a key of another project → `401 {"detail": ...}` with `WWW-Authenticate: Basic`. An
`X-Scope-OrgID` header, when numeric, must equal the key's project id. Client IPs are never stored.

## Ingestion pipeline (`logs/ingestion.py`)

Per request (a push, an OTLP export or one envelope `log` item):

1. body read with `WARDEN_MAX_BODY_SIZE` (20 MB) and decompressed with `WARDEN_MAX_DECOMPRESSED_SIZE` (20 MB) → 413;
   snappy's declared uncompressed length is checked **before** decompressing; at most
   `WARDEN_LOG_MAX_LINES_PER_REQUEST` (20 000) lines → 413. Envelope `log` items are capped at 10 MB.
2. labels validated (Loki rules): names `[a-zA-Z_][a-zA-Z0-9_]*` ≤ `WARDEN_LOG_MAX_LABEL_NAME_LENGTH` (128), values ≤
   `WARDEN_LOG_MAX_LABEL_VALUE_LENGTH` (512), ≤ `WARDEN_LOG_MAX_LABELS` (15) labels per stream. Invalid streams are
   rejected (counted as `droppedCardinality`), the rest of the request is accepted.
3. **rate limit**: lines per minute and project (`WARDEN_LOG_RATE_LIMIT`, 60 000; per-project override, 0 = unlimited).
   Over it → `429`, `Retry-After`, `X-Sentry-Rate-Limits: <s>:log_item;log_byte:project:rate_limited` (Sentry SDKs back
   off logs only; Loki agents retry). Counted as `droppedRate`.
4. timestamps: older than the project's retention → dropped (`droppedInvalid`); more than 10 min in the future →
   clamped to the reception time.
5. **daily quota** in bytes (line + attributes) per project and UTC day (`WARDEN_LOG_DAILY_QUOTA_MB`, 1024; override,
   0 = unlimited). The part of the batch that fits is stored, the rest is dropped (`droppedQuota`) and the request still
   gets 204 (so agents do not pile up retries until tomorrow).
6. lines longer than `WARDEN_LOG_MAX_LINE_BYTES` (16 KB) are cut (a 1 KB margin before scrubbing, exact UTF-8 cut after)
   and stored with `truncated: true`. Attributes: ≤ `WARDEN_LOG_MAX_ATTRIBUTES` (64) per line, values ≤ 2048 chars.
7. **privacy**: `ingest.hooks.run_payload_scrubbers(ctx, "log", {"logs": [{body, attributes, labels}, ...]})` in chunks
   of 200 lines (one scrubber pass per chunk, not per line). Emails, cards, phones, RUC, DNI (opt-in), IPs, denylisted
   keys and custom rules of the project apply to the line, the attributes and the label values. A scrubber failure drops
   the chunk (`droppedScrub`, fail closed). Lines that changed count as `scrubbedLines`. Numbers in attributes are not
   rewritten (thread ids, status codes).
8. **streams**: one `LogStream` per distinct label set (sha1 of the canonical JSON); new streams beyond the project's
   `WARDEN_LOG_MAX_STREAMS` (1000; override) are rejected (`droppedCardinality`). Push responses carry
   `X-Warden-Rejected-Lines: <n>` when something was dropped.
9. `bulk_create` of the lines and the streams' first/last seen in one transaction; then the daily counters.

Severity (`trace|debug|info|warn|error|fatal|unknown`) comes from the source (Sentry `level`, OTLP `severityText` /
`severityNumber`), else a `level` / `detected_level` / `severity` / `lvl` label or structured-metadata key, else the
line (`level=error`, `"level":"error"`, or an upper-case `ERROR`/`WARN`/… word in the first 400 chars), else `unknown`.
`trace_id` / `span_id` come from the source, structured metadata (`trace_id`, `traceID`, …) or a `trace_id=<32 hex>`
in the line; `environment` from the source or an `env` / `environment` label.

### Sources → labels

| Source | Stream labels | Attributes |
| --- | --- | --- |
| Sentry `log` item | `source="sentry"`, `environment` (default `production`), `sdk` (`sentry.sdk.name`), `host` (`server.address`) | every attribute (typed values become JSON values) except `sentry.environment`, `sentry.release`, `sentry.severity_*` (→ columns) |
| Loki push | the pushed labels | structured metadata (`values[i][2]` in JSON, `structuredMetadata` in protobuf) |
| OTLP | `source="otlp"` + `service.name`→`service_name`, `service.namespace`, `deployment.environment(.name)`→`environment`, `host.name`→`host`, `container.name`, `k8s.namespace.name`, `k8s.deployment.name` | record attributes, other resource attributes as `resource.<key>`, `otel.scope.name`; `service.version` → `release` |

## Formats

Sentry envelope item (`application/vnd.sentry.items.log+json`):

```json
{"items": [{"timestamp": 1761664979.23, "trace_id": "…32 hex…", "span_id": "…16 hex…", "level": "error",
  "body": "Pago rechazado", "severity_number": 17,
  "attributes": {"sentry.environment": {"value": "qa", "type": "string"}, "order.id": {"value": 55, "type": "integer"}}}]}
```

Loki JSON push:

```json
{"streams": [{"stream": {"app": "api", "env": "qa"},
  "values": [["1761664979000000000", "level=error msg=\"boom\"", {"trace_id": "…"}]]}]}
```

Loki protobuf: `Content-Type: application/x-protobuf`, body = snappy **block** format of `logproto.PushRequest`
(`streams[].labels` is a string like `{app="api", env="qa"}`; `entries[].timestamp`, `line`, `structuredMetadata`). Decoded
by the hand-written reader in `logs/protobuf.py` (no generated code); snappy via `cramjam`. Responses: `204`.

OTLP: `ExportLogsServiceRequest` JSON (`resourceLogs[].scopeLogs[].logRecords[]`, hex `traceId`) or protobuf; response
`200 {}` (JSON, with `partialSuccess.rejectedLogRecords` when lines were dropped) or an empty protobuf body.

## Models (`logs/models.py`)

- **LogStream**: `project`, `labels` JSON, `labels_hash` (unique per project), `first_seen`, `last_seen`. Index
  `(project, last_seen)`.
- **LogEntry**: `project`, `stream`, `timestamp`, `received_at`, `severity`, `severity_number`, `body` (≤ 16 KB),
  `truncated`, `attributes` JSON, `trace_id`, `span_id`, `environment`, `release`, `source` (`sentry|loki|otlp`).
  Indexes `(project, -timestamp, -id)` (searches, cursors), `(stream, timestamp, id)` (context, label filters),
  partial `(project, trace_id) WHERE trace_id <> ''`. The FKs have no separate index (covered by the composite ones).
  PostgreSQL only (migration `0002`): `CREATE EXTENSION IF NOT EXISTS pg_trgm` and a GIN index on
  `UPPER(body) gin_trgm_ops` used by `search=` (Django `icontains`) and LogQL `|=`; if the extension cannot be created
  the migration logs a warning and continues (search still works, scanning the time range).
- **LogSettings** (1:1 project, nulls = defaults): `retention_days`, `daily_quota_mb`, `rate_limit_per_minute`,
  `max_streams`.
- **LogDailyStat** (project, UTC date): `accepted_lines`, `accepted_bytes`, `dropped_quota`, `dropped_rate`,
  `dropped_cardinality`, `dropped_invalid`, `dropped_scrub`, `scrubbed_lines`. Kept 400 days.
- **LogRateWindow** (project, minute): per-minute line counter shared by every gunicorn worker; rows > 1 h deleted.

Migrations: `logs/0001_initial`, `logs/0002_body_trigram_index`.

## Retention

- Periodic job `logs.retention` (every 10 min): per project, deletes lines older than `WARDEN_LOG_RETENTION_DAYS`
  (default **14**, independent from `EVENT_RETENTION_DAYS`) or the project's override (≤
  `WARDEN_LOG_MAX_RETENTION_DAYS`, default 90), in batches of 5000 and at most 20 batches per run (≈ 14 M lines/day of
  deletion capacity); then empty streams past retention, old rate windows and counters.
- `register_project_data("logs.entries", LogEntry, "timestamp")`: the privacy feature's per-project retention (when shorter)
  and **purge by date** (also by environment) cover log lines. Spanish label "Logs" in `privacy/jobs.py`.

## Web API (session auth; members read, admins change settings; non-members 404)

All under `/api/orgs/{org}/projects/{project}/logs`. Errors are `{"detail": "<Spanish>"}` (400 for bad queries, with the
LogQL position in the message).

Common filters: `period` (`5m|15m|1h|6h|24h|7d|14d|30d`, default `1h`) or `start` / `end` (ISO 8601 or epoch s/ms/ns,
≤ 90 days), `query` (LogQL subset, below), `search` (case-insensitive substring), `regex` (unanchored), `severity`
(comma list), `traceId`, `environment`.

- `GET .../logs?…&cursor=&limit=100(≤500)&direction=backward|forward` — newest first:

  ```json
  {"start": "…", "end": "…", "period": "1h", "nextCursor": "1761664979233000-812" , "scanned": 100, "partial": false,
   "results": [{"id": "812", "cursor": "…", "timestamp": "2026-10-28T15:42:59.233Z", "receivedAt": "…",
     "severity": "error", "severityNumber": 17, "body": "…", "truncated": false,
     "labels": {"app": "api"}, "attributes": {"order.id": 55}, "extracted": {"status": 502},
     "traceId": "…" , "spanId": null, "environment": "qa", "release": null, "source": "loki", "streamId": 4}]}
  ```

  `extracted` only with `| json` / `| logfmt`. `partial: true` when Python-side filtering stopped at
  `WARDEN_LOG_SCAN_LIMIT` (20 000) scanned rows before finding `limit` matches (use `nextCursor` to continue).
- `GET .../logs/histogram` → `{start, end, period, bucketSeconds, total, partial, buckets: [{t, total, counts: {error: 3, info: 10}}]}`
  (≤ 90 buckets, sizes 1 s … 1 day, aligned; computed in SQL with `EXTRACT(EPOCH …)` / `strftime('%s')`).
- `GET .../logs/labels?top=20` → `{labels: [{name, valueCount, values: [{value, count}]}], severities: [{severity, count}], streamCount}`
  (counts = lines in range).
- `GET .../logs/labels/{name}/values` → `{name, values: string[]}`.
- `GET .../logs/tail?afterId=<lastId>&query=…` → `{results (oldest first), lastId, more}`; without `afterId` returns the
  current `lastId`. The UI polls every 2 s (no websockets); it follows insertion order, so late lines are not missed.
- `GET .../logs/{id}` → one entry; `GET .../logs/{id}/context?before=20&after=20` → `{entry, before, after}` (same stream,
  by timestamp then id).
- `GET .../logs/settings` → `{lokiPushUrl, otlpLogsUrl, projectId, publicKey, retentionDays, dailyQuotaMb,
  rateLimitPerMinute, maxStreams, effective: {…}, defaults: {…, maxRetentionDays}, limits: {maxLabelsPerStream, …}}`;
  `PUT` (admin) with any of `retentionDays`, `dailyQuotaMb`, `rateLimitPerMinute`, `maxStreams` (null = default).
- `GET .../logs/usage?days=14` → `{today, days: [{date, acceptedLines, acceptedBytes, droppedQuota, droppedRate,
  droppedCardinality, droppedInvalid, droppedScrub, scrubbedLines}], quotaBytes, streamCount, maxStreams, retentionDays}`.

Searches run inside `SET LOCAL statement_timeout = WARDEN_LOG_QUERY_TIMEOUT_MS` (15 s) on PostgreSQL; a timeout answers
400 "La búsqueda tardó demasiado…". On SQLite, regexes run through a Python function with a 50 ms per-row timeout.

## LogQL subset (`logs/logql.py`)

```
{app="api", env=~"qa|prod", level!="debug"} |= "error" != "healthcheck" |~ "time(out)?" | json | status >= 500
```

- Stream selector (required when there is anything else; `{}` = all streams): `=`, `!=`, `=~`, `!~`; regexes fully
  anchored; a missing label equals `""`. **`level`, `detected_level`, `severity` match the severity column**, not a label.
- Line filters `|=`, `!=`, `|~`, `!~` (case-sensitive substring; RE2-like regex, `(?i)` works), several values with `or`.
  Run in SQL (`instr` on SQLite; `UPPER LIKE` + `LIKE` on PostgreSQL to use the trigram index; `~` for regex).
- `| json` (nested keys joined with `_`, `__error__="JSONParserErr"` on non-JSON lines) and `| logfmt`.
- Label filters `| name op value` with `= == != =~ !~ > >= < <=`, numbers with units (`1.5s`, `200ms`, `10KB`),
  combined with `and` or `,`. They see stream labels, attributes (structured metadata, dots as `_`), extracted fields
  (`_extracted` suffix on collisions) and `level`/`detected_level`. Evaluated in Python over the SQL candidates.
- Not supported (clear Spanish error): metric queries (`rate`, `count_over_time`, `sum`, …) in the web API, `line_format`,
  `label_format`, `pattern`, `regexp`, `unpack`, `drop`, `keep`, `unwrap`, `or` between label filters, parser
  parameters (`| json a="b"`).

## Warden agent (`agent/`)

Warden's own log shipper for servers: `agent/warden_agent.py`, a single file using only the Python standard library
(≥ 3.11, runs with Debian 13's system `python3`), plus `warden-agent.example.toml`, `warden-agent.service` (systemd,
hardened, runs as `warden-agent` with `SupplementaryGroups=adm systemd-journal www-data`) and `README.md` (Spanish user
guide: install with one-line commands, config reference, delivery semantics, troubleshooting).

- **Sources**: `file` (glob paths, tail -F: appends, rename+create and copytruncate rotation, new files, saved
  positions by inode + offset + 64-byte fingerprint; optional multiline joining — indentation / Python tracebacks or a
  `start` regex —, `max_line_bytes`, parsers `nginx_combined` / `nginx_error` / `json` / `logfmt`) and `journald`
  (`journalctl --output=json [--follow] --unit=… --after-cursor=<saved cursor>`; PRIORITY → level, but priority 6 —
  stdout of services — lets the line decide; `_SYSTEMD_UNIT` → `unit` label). Per-source labels, client-side `redact`
  regexes, level detection fallback; the configured public keys are always redacted from lines.
- **Delivery**: per project, batches of ≤ 1000 lines / 1 MB / 2 s, gzip JSON to `/loki/api/v1/push` with
  `Authorization: Basic base64(<project id>:<public key>)`. Level, file name and parser fields travel as structured
  metadata (attributes), so streams stay few (labels: global `host`/`env` + project + source + `unit`). 429/5xx/network
  errors retry with exponential backoff + jitter honouring `Retry-After`; other 4xx drop the batch (logged, counted).
  Bounded in-memory queue (16 MB) that overflows to a bounded disk spool (100 MB, drop-oldest with a counter).
- **State**: `state.json` (atomic writes) with file positions and journald cursors, advanced only after the batch that
  carries them was accepted or spooled, in batch order → at-least-once, no loss across restarts.
- **Ops**: `--config`, `--once`, `--check` (config, empty push to test each project's key, file readability, journald
  access; Spanish OK/AVISO/ERROR lines), `--version`; periodic stats to journald; SIGTERM flushes for
  `shutdown_timeout` then spools the rest; a lock prevents two agents on the same state dir.
- **Extensibility**: `Source` subclasses registered in `SOURCE_TYPES`; records go to a sink (`LokiSink` = batcher +
  shipper). A future `metrics` source would add its own subclass and sink; not implemented.

Served by Warden so servers need no access to the private repo (public, no auth; it is code):

| Path | Content |
| --- | --- |
| `GET /agent/warden_agent.py` | the agent (`text/plain`); headers `X-Warden-Agent-Version`, `X-Warden-Agent-Sha256` |
| `GET /agent/warden-agent.example.toml`, `/agent/warden-agent.service`, `/agent/README.md` | example config, systemd unit, guide |
| `GET /agent/version` | `{"version": "1.1.0", "sha256": "…"}` |

Files are read from `WARDEN_AGENT_DIR` (default `<repo>/agent`, i.e. `BASE_DIR.parent / "agent"`); 404 when missing.
`GET .../logs/settings` also returns `wardenUrl`, `agentUrl` (`<WARDEN_PUBLIC_URL>/agent/`) and `agentVersion`. The org
slugs `agent`, `loki` and `otlp` are reserved so these root routes never shadow an organization.

Tests: `tests/test_agent_files.py` (tailing, rotations, globs, multiline, long lines, resume), `test_agent_processing.py`
(config, parsers, levels, redaction, journald with a fake `journalctl`), `test_agent_delivery.py` (batching, 429 /
5xx / 400, spool, state across restarts, shutdown flush, against a fake HTTP server), `test_agent_e2e.py` (the real
agent `--once` / `--check` against `live_server`, rows in `LogEntry` with the right labels; `/agent/` files). The
rename-rotation tests need POSIX (skipped on Windows; they pass on Linux).

## Frontend

- **Logs** page: LogQL input, period (or absolute range after clicking a histogram bar), "Live tail" toggle, text search,
  label picker (`=` / `≠` from the top values), severity chips with counts, active-filter chips (removable), stacked
  histogram by severity (hover tooltip, click = zoom), result list (timestamp, severity badge, body in monospace with the
  `|=` / search terms highlighted, stream label chips — click one to add it as a matcher), expandable rows (full body,
  copy line / JSON, details, labels, attributes, extracted fields, **Ver traza** when there is a trace id, **Ver
  contexto** = 15 lines before/after in the same stream), "Cargar más antiguas" (cursor pagination, up to 2000 rows; rows
  use `content-visibility: auto`). Live tail polls every 2 s and pauses while the list is scrolled (shows the pending
  count). Filters live in the URL.
- **Enviar logs y uso** (`/logs/settings`): endpoints, project id and key, snippets for Python (Sentry), Node (Sentry)
  and OpenTelemetry, a one-line note for other Loki/OTLP-compatible tools; **Agente de servidor: logs y métricas**:
  one-line install commands (download from `/agent/`, create the user, write the config, `--check`, install and start
  the unit) and a config generator pre-filled with the Warden URL, project id and key (nginx access/error logs of a
  vhost, journald units, an app log folder with Python multiline and parser, or "add to an existing agent config");
  today's usage (accepted lines/bytes vs quota, dropped by reason, lines with personal data hidden, streams, retention),
  14-day chart, and the limits form (admins).
- Error events with a `contexts.trace.trace_id` show **Logs de esta traza** (up to 5 lines within ±24 h, link to the
  filtered Logs page).

## Configuration

| Var | Default | |
| --- | --- | --- |
| `WARDEN_LOG_RETENTION_DAYS` | 14 | days kept (per-project override in the UI) |
| `WARDEN_LOG_MAX_RETENTION_DAYS` | 90 | maximum override |
| `WARDEN_LOG_DAILY_QUOTA_MB` | 1024 | per project and UTC day, 0 = unlimited |
| `WARDEN_LOG_RATE_LIMIT` | 60000 | lines per minute and project, 0 = unlimited |
| `WARDEN_LOG_MAX_STREAMS` | 1000 | label sets per project |
| `WARDEN_LOG_MAX_LABELS` / `_LABEL_NAME_LENGTH` / `_LABEL_VALUE_LENGTH` | 15 / 128 / 512 | |
| `WARDEN_LOG_MAX_LINE_BYTES` | 16384 | longer lines are truncated |
| `WARDEN_LOG_MAX_ATTRIBUTES` / `_ATTRIBUTE_VALUE_LENGTH` | 64 / 2048 | |
| `WARDEN_LOG_MAX_LINES_PER_REQUEST` | 20000 | → 413 |
| `WARDEN_LOG_SCAN_LIMIT` | 20000 | rows scanned per request for `| json` / label filters |
| `WARDEN_LOG_QUERY_TIMEOUT_MS` | 15000 | PostgreSQL `statement_timeout` for searches |

New dependency: `cramjam==2.13.0` (snappy; wheels for cp313 `manylinux_2_28_x86_64` and `win_amd64`, no system package).

## Deployment notes (QA)

- **nginx**: nothing to change. `location /` already proxies `/loki/…`, `/otlp/…` and `/agent/…`, and
  `client_max_body_size 20m` covers agent batches (the Warden agent sends ≤ 1 MB). Keep `proxy_read_timeout 60`.
  `deploy/qa/nginx-warden.conf` gives the vhost its own `warden.access.log` / `warden.error.log` for the agent.
- **PostgreSQL 17**: migration `0002` runs `CREATE EXTENSION IF NOT EXISTS pg_trgm` — fine when the app's DB user owns the
  database (trusted extension since PG 13). If it is not allowed, run it once as a superuser
  (`CREATE EXTENSION pg_trgm;` in the warden DB) and re-create the index manually, or live without it.
- Env vars above are optional; defaults suit QA.
- The worker (`warden_worker`) must be running for retention.

## Scaling notes and limitations

- Storage is one row per line in PostgreSQL (≈ 300–600 bytes per typical line with indexes; the trigram index adds
  roughly the body size again). That is fine for QA-scale volumes: up to a few million lines (≈ 1–3 GB) per day and
  14 days of retention on a modest server; searches by time range + stream + severity stay fast thanks to the
  `(project, timestamp)` index, substring search uses the trigram index, regex and `| json` scan the time range.
- Move Warden's log storage to a columnar / compressed store (e.g. ClickHouse, or chunks in object storage, ~10×
  compression) when ingest is sustained above ~50–100 lines/s per project (~5–10 M lines/day), retention needs to be
  months, or many users run wide regex/`| json` queries over days. The ingestion endpoints (and so the agent) would not
  change.
- The LogQL subset has no metric queries in the web API.
- Python-side stages (`| json`, `| logfmt`, label filters) scan at most 20 000 rows per request (`partial: true`).
- Live tail is polling (2 s), not websockets.
- Retention deletes rows (no partitioning); at much higher volumes, monthly/daily partitions would make retention cheaper.
