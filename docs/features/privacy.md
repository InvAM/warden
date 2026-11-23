# Privacy: server-side PII scrubbing, per-project retention and purges

Backend app `backend/privacy/`, frontend module `frontend/src/features/privacy/` (route `/:org/:project/privacy`,
sidebar entry "Privacidad").

Warden is the **server-side safety net**: even when an SDK is misconfigured (`send_default_pii=True`, local variables
on, request bodies sent), personal data is replaced before anything is stored. Protections are **on by default** for
new and existing projects: a project without a `PrivacySettings` row uses the defaults, no admin action needed. The
first layer is still the client (see "Recommended SDK configuration").

## How scrubbing works

`PrivacyConfig.ready()` registers `privacy.services.scrub_payload` with `ingest.hooks.register_payload_scrubber`. The core
calls it for every error event after the inbound filters (`ingest/views.py::_apply_filters`), on the raw decoded payload
(before normalization, so every SDK shape is covered); feature item handlers call it for their own payloads
(`run_payload_scrubbers(ctx, item.type, payload)`). It runs **before** the built-in scrubbing of `ingest/normalize.py`
(passwords, tokens, cookies, `Authorization`), which still applies afterwards.

The scrubber walks the whole payload recursively: `message`/`logentry` (including `params`), exception values, frame
`vars`/`context_line`/`pre_context`/`post_context`, threads, breadcrumbs, `extra`, `contexts`, `tags` (dict or list of
pairs), `request` (`url`, `query_string`, `data`, `headers`, `cookies`, `env`), `user`, and for other kinds `spans`
(`description`, `data`, `tags`) and any other key.

**Never modified** (grouping and routing): top-level `event_id`, `timestamp`, `start_timestamp`, `platform`, `sdk`,
`release`, `dist`, `environment`, `fingerprint`, `level`, `type`, `logger`, `modules`, `debug_meta`, `measurements`;
anywhere `trace_id`, `span_id`, `parent_span_id`, `replay_id`, `profile_id`, `segment_id`, `timestamp`,
`start_timestamp`, `version`, `build`, `kernel_version`; exception `type`/`module`/`thread_id`; frame `filename`,
`abs_path`, `module`, `function`, `lineno`, `colno`, `in_app`, `package`, `platform`, `*_addr`, `symbol`; breadcrumb
`type`/`category`/`level`; span `op`/`status`/`origin`. The same exception with and without PII lands in the same
issue (`tests/test_privacy_ingest.py`). Message-only events whose text contains PII now group by the scrubbed text
(e.g. `pago rechazado para [email]`), which merges events that differed only by customer.

Numbers are pattern-checked only inside user-controlled areas (`extra`, `tags`, `user`, `request`, frame `vars`,
breadcrumb/span `data`, `logentry.params`); elsewhere numbers are sizes, counters and measurements and are kept.

Strings that are JSON (`{…}` / `[…]`, up to 200 KB) are parsed so denylisted keys inside them are found, then
re-serialized only if something changed. In text that is not valid JSON (a Python `repr`, truncated JSON) a quoted
denylisted key followed by `:` drops everything after it. Query strings (and the query part of `url`) have denylisted
parameters replaced. Subtrees deeper than 64 levels are replaced with `[filtrado]`.

### Rules and defaults

| Rule (API field) | Default | Matches | Replacement | Counter id |
| --- | --- | --- | --- | --- |
| `scrubEmails` | on | `local@domain.tld`, also URL-encoded `%40` | `[email]` | `email` |
| `scrubCards` | on | 13–19 digits, contiguous or grouped 4-4-4-x / 4-6-5 with spaces or dashes, **Luhn-validated** | `[tarjeta]` | `card` |
| `scrubPhones` | on | Peruvian mobiles `9xx xxx xxx` with optional `+51`/`0051`/`51`, and any `+51` number (landlines) | `[telefono]` | `phone` |
| `scrubRuc` | on | 11 digits starting with 10/15/17/20 | `[ruc]` | `ruc` |
| `scrubDni` | **off** | any 8-digit number (order ids, dates like `20261019`: too many false positives) | `[dni]` | `dni` |
| `scrubIpAddresses` | on | clears `ctx.client_ip`, drops `user.ip_address` (incl. `{{auto}}`) and `request.env.REMOTE_ADDR`; IPv4/IPv6 inside text | `[ip]` | `ip` |
| `scrubUserFields` | on | drops `user.email`, `user.username`, `user.name`, `user.geo` (keeps `user.id`) | (removed) | `user` |
| `scrubDenylist` | on | any dict key (case-insensitive, exact) in `denylist`; the whole value is replaced | `[filtrado]` | `denylist` |
| `customRules` | — | admin-defined regex | its `replacement` (default `[filtrado]`) | `custom:<id>` |

Numeric matches are bounded by "not preceded/followed by a letter or digit", so digits inside hashes and ids
(`a987654321b`) are kept. Default denylist: `prompt`, `prompts`, `messages`, `completion`, `gen_ai.request.messages`,
`gen_ai.response.text`, `gen_ai.prompt`, `gen_ai.completion`, `input`, `output` (editable, up to 100 keys of ≤ 100 chars).
Exception: in spans and transactions of a project that stores AI conversations (`storeAiContent`, the default), the
AI content keys skip this denylist so the conversation can be shown; the pattern rules still apply to their text
(`traceability.md` §7). Error events are not affected.

### Custom regex safety

- Validated on save: non-empty, ≤ 500 chars, compiles with the [`regex`](https://pypi.org/project/regex/) package
  (Python syntax), must not match the empty string, ≤ 20 rules, name ≤ 64, replacement ≤ 64 (literal text, no
  back-references), and a ReDoS probe: the pattern is run against adversarial inputs (`"a"*3000+"!"`, …) with a 50 ms
  timeout and rejected as "posible backtracking catastrófico" if it times out.
- At ingestion each custom pattern runs with `timeout=` set to the payload's **remaining time budget**
  (`PRIVACY_SCRUB_BUDGET_MS`, default 2000 ms per payload). On timeout (or any error, or an invalid stored rule) the
  scrubber raises and the hook drops the payload (`DropEvent("scrub_failed")`): **fail closed**, never stored
  unscrubbed, never hangs. Built-in detectors use the stdlib `re`; every unbounded quantifier sits right after a
  fixed-width lookbehind, so they are linear (200 KB adversarial strings take ~40 ms; tested).

### Caching

Compiled rules are cached per process keyed by `(project_id, PrivacySettings.updated_at)`. Each event does one
indexed lookup of the settings row (like the inbound filters); saving bumps `updated_at`, so every gunicorn worker
recompiles on its next event without cross-process invalidation. Projects without a row share the compiled defaults.

### Measured overhead

~20 KB event (19.7 KB JSON: exception with frame vars, 250 log lines in `extra`, breadcrumbs, request, contexts),
Python 3.13 on a Windows laptop, excluding JSON parsing:

| Configuration | Scrub time per payload |
| --- | --- |
| Defaults | **≈ 2.8 ms** |
| Defaults + DNI + 3 custom rules | ≈ 3.9 ms |

Plus the settings lookup and, only when something was replaced, one counter upsert. Using `regex` (instead of `re`)
for the built-ins measured ~11 ms, which is why built-ins use `re`.

### Detection counters

`ScrubStat(project, date, rule, count)`: values replaced per project, UTC day and rule. One multi-row
`INSERT … ON CONFLICT (project_id, date, rule) DO UPDATE SET count = count + excluded.count` per payload (only when
something matched; works on SQLite and PostgreSQL); a failing counter write is logged and never drops the event.
Kept 90 days. The "Probar" endpoint never records counters.

## Per-project retention

`PrivacySettings.retention_days` (null = global `EVENT_RETENTION_DAYS`). It may be shorter than the global value, never
longer (validated; if the global value is later lowered, the global value applies). The periodic job
`privacy.retention` (hourly) deletes, for projects with a shorter retention, rows older than the cutoff in **every
registered `warden.retention` data kind**, in batches of 1000, then the project's issues left without events
(mirrors `alerts/worker.py::cleanup`, scoped to the project).

Data kinds registered from `privacy/apps.py` (the owning apps did not register them):

| Kind | Model | Time field | Project lookup |
| --- | --- | --- | --- |
| `issues.events` | `issues.Event` | `timestamp` | `project` |
| `feedback.user_feedback` | `feedback.UserFeedback` | `created_at` | `project` |
| `monitors.checkins` | `monitors.CheckIn` | `created_at` | `monitor__project` |
| `monitors.uptime_checks` | `monitors.UptimeCheck` | `checked_at` | `monitor__project` |

Other features (performance, replays, profiling, …) register their own kinds; retention and purges cover them
automatically.

## Purge by date range

Admins create a `PurgeJob`: `from`/`to` (inclusive), optional `environment`, optional `kinds` (default all), optional
`userId` ("erase a user"). It is audit-logged (`privacy.purge`), stored as `pending` and processed by the worker job
`privacy.purges` (every 10 s), never in the request: up to 20 non-empty batches of 1000 rows per tick, then
`running` jobs continue on the next tick. For events, each batch recomputes `times_seen`/`first_seen`/`last_seen` of
the touched issues and deletes the ones left empty. On completion the job is `done` with per-kind counts (and
`issues`), and `privacy.purge_done` is audit-logged; on error it is `failed` with `error`.

- `environment` applies to kinds with an `environment` field (events, feedback); other kinds are **skipped** when an
  environment is given, so a purge never deletes more than requested.
- **Erase a user**: events whose `Event.user_key == "id:<userId>"` (the stored `user_key` is `id:<user.id>` when the
  event has a `user.id`). Portable (plain indexed-range + equality filter on SQLite and PostgreSQL; the
  `(project, timestamp)` index bounds the scan to the date range). Only events are covered; the id is masked
  (`st…`) once the job finishes and never written to the audit log.

## Web API

All under `/api/orgs/{org}/projects/{project}/privacy`. Members read, admin+ change (403), non-members 404.

### `GET /privacy` → `PrivacySettings`

```jsonc
{
  "scrubEmails": true, "scrubCards": true, "scrubPhones": true, "scrubRuc": true, "scrubDni": false,
  "scrubIpAddresses": true, "scrubUserFields": true, "scrubDenylist": true,
  "denylist": ["prompt", "prompts", "messages", "…"],
  "customRules": [{"id": "1a2b3c4d", "name": "Pedido", "pattern": "ORD-\\d{6}", "replacement": "[pedido]", "enabled": true}],
  "retentionDays": null,               // null = global maximum
  "effectiveRetentionDays": 30,
  "maxRetentionDays": 30,              // EVENT_RETENTION_DAYS
  "defaultDenylist": ["prompt", "…"],
  "limits": {"maxCustomRules": 20, "maxPatternLength": 500, "maxDenylist": 100, "maxTestText": 10000},
  "dataKinds": [{"id": "issues.events", "label": "Eventos de error", "supportsEnvironment": true, "supportsUser": true}],
  "updatedAt": "2026-10-19T18:00:00.000Z",   // null while the project uses the defaults
  "canEdit": false
}
```

### `PUT` / `PATCH /privacy` (admin+) → `PrivacySettings`

Partial body with any of the toggles, `denylist`, `customRules` (rules without a valid `id` get one) and
`retentionDays` (`1..maxRetentionDays` or `null`; the maximum itself is stored as `null`). Creates the row on first
save. 400 `{"detail": "Regla «x»: El patrón es demasiado costoso (posible backtracking catastrófico)."}` etc. Audit
action `privacy.update` with `{"changed": [field names], "retentionDays"?}`.

### `POST /privacy/test` → test result

Body `{"text": "…" (≤ 10 000 chars), "settings"?: <partial PrivacySettings input>}`. Without `settings` it uses the
saved rules (members allowed); with `settings` (unsaved form state) admin+ only. Nothing is saved or counted.

```json
{"result": "pedido [pedido] de [email]", "total": 2,
 "matches": [{"rule": "custom:1a2b3c4d", "label": "Pedido", "count": 1}, {"rule": "email", "label": "Correos electrónicos", "count": 1}]}
```

### `GET /privacy/stats?days=30` (1–90)

```json
{"days": 30, "total": 8, "byRule": {"email": 7, "custom:1a2b3c4d": 1},
 "series": [{"date": "2026-09-20", "count": 0}, "…"],
 "rules": [{"id": "email", "label": "Correos electrónicos"}, {"id": "custom:deadbeef", "label": "Regla eliminada"}]}
```

### `GET /privacy/purges` → `{"results": PurgeJob[]}` (latest 50) · `GET /privacy/purges/{id}` → `PurgeJob`

### `POST /privacy/purges` (admin+) → `201 PurgeJob`

Body `{"from": ISO, "to": ISO, "environment"?: "staging", "kinds"?: ["issues.events"], "userId"?: "store-2",
"confirm": "<project slug>"}`. 400 when `confirm` ≠ slug, `from ≥ to`, unknown kind, or `userId` with kinds that
exclude `issues.events`.

```jsonc
{
  "id": 3, "status": "pending",        // pending | running | done | failed
  "from": "…Z", "to": "…Z", "environment": null, "kinds": [],   // [] = all
  "eraseUser": false, "userId": null, // masked ("st…") once done
  "counts": {"issues.events": 2, "issues": 1}, "total": 2, "error": null,
  "requestedBy": {"id": 1, "email": "ana@pattern.pe", "name": "Ana"},
  "createdAt": "…", "startedAt": null, "finishedAt": null
}
```

## Models and migrations

`privacy/migrations/0001_initial.py`: `PrivacySettings` (OneToOne `Project`), `ScrubStat` (unique project/date/rule),
`PurgeJob`. No changes to models of other apps. Audit labels added to `access/audit.py::ACTIONS`:
`privacy.update`, `privacy.purge`, `privacy.purge_done`.

## Configuration and dependencies

- `PRIVACY_SCRUB_BUDGET_MS` (Django setting, default 2000): time budget per payload; exceeding it drops the payload.
- New runtime dependency `regex==2026.9.29` (wheels for CPython 3.13 on manylinux x86_64 and Windows; no system
  packages).
- Worker jobs: `privacy.retention` (hourly, includes the 90-day counter cleanup) and `privacy.purges` (every 10 s).

## Recommended SDK configuration

The page "Privacidad" shows a Python and a JavaScript snippet: `send_default_pii=False`,
`include_local_variables=False`, `max_request_body_size="never"`, and `before_send`/`before_breadcrumb` that keep only
an opaque `user.id` and strip sensitive keys. `sentry-sdk` ≥ 2.72 also accepts `data_collection={"user_info": False,
"http_bodies": [], "stack_frame_variables": False, "gen_ai": {"inputs": False, "outputs": False}}` (it deprecates
`send_default_pii`). Server scrubbing is the second layer, not the only one.

## Limitations

- Data stored before this feature (or before a rule was enabled) is **not re-scrubbed**; use a purge to remove it.
- Only payloads that pass through the hook are scrubbed: error events always; user feedback always (every path —
  `feedback`/`user_report` items, crash dialog, API — ends in `feedback.services.store_feedback`, which scrubs
  message, url, name, email and data as kind `feedback`; with the defaults the contact name/email are dropped).
  Monitor check-ins are not scrubbed (scheduling metadata only). Replays, profiles and transactions depend on their
  features calling the hook.
- Free-text personal data without a pattern (a person's name in a message or local variable, addresses) cannot be
  detected; names are only removed from `user.*` fields and denylisted keys. Keep `include_local_variables=False`.
- Numbers outside user-controlled areas are not pattern-checked; frame `filename`/`abs_path` and `fingerprint` are
  never modified, even if they contain PII.
- False positives are possible for 9-digit numbers starting with 9 (phones), 11-digit numbers starting with 10/15/17/20
  (RUC), Luhn-valid 13–19 digit ids (cards) and 4-part version strings outside `version`/`build` keys (IPs).
- `user.id` is scrubbed like any other value: a numeric id that looks like a phone becomes `[telefono]`, which merges
  users and prevents erasing them by id. Use opaque ids.
- Per-IP rate limits use `IngestContext.remote_addr` (never stored), so clearing `ctx.client_ip` does not disable them.
- Erase-a-user covers error events only (other kinds have no user id), and matches `user.id` exactly.
- Purge recomputes issue counters for events; retention (like the global cleanup) does not.
- Compiled-rule cache is per process; a settings change applies on each worker's next event.
