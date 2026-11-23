# Performance: transactions, distributed traces and AI / agent monitoring

Backend app `backend/performance/`, frontend module `frontend/src/features/performance/` (project routes
`/:org/:project/performance`, `/:org/:project/performance/summary?transaction=…`; the IA page moved into
Trazabilidad (`/:org/:project/ai` and `/ai/runs/{id}` redirect there, see `traceability.md` §4); org route
`/:org/traces/:traceId`; sidebar entry "Rendimiento"; a "Traza" section with **Ver traza** on error events).

Applications turn on tracing in the official Sentry SDKs (`traces_sample_rate`); Warden stores the `transaction`
envelope items with their span tree, joins them by `trace_id` across the organization's projects, links error events to
their trace/span, and extracts gen_ai spans (LLM calls, agent runs, tool calls) into token counters. **Tokens only, never
money.** Prompt and response content is stored when the project allows it (the default) and shown per step in Trazabilidad: see `traceability.md` §7.

## SDK compatibility

| SDK | What | Verified |
| --- | --- | --- |
| `sentry-sdk` 2.x (Python) | `start_transaction`, `start_span` (nested), `capture_exception` inside a span, `set_tag` | `tests/test_performance_sdk_e2e.py` (2.72.0 against `live_server`) |
| `sentry-sdk` + `AnthropicIntegration` | `gen_ai.chat` spans with model and token usage; `send_default_pii=True, include_prompts=True` | same file, `anthropic==1.15.0` over `httpx2.MockTransport` (no network, no key) |
| any SDK sending `transaction` items | spans in `spans[]` (v1), standalone `span` items (v1 or v2 `{"version": 2, "items": [...]}`) | `tests/test_performance_ingest.py` |

sentry-python ≥ 2.4x moves the **gen_ai spans out of the transaction** into a separate v2 `span` item of the same
envelope (attributes `{key: {value, type}}`, `sentry.segment.id` = the transaction's span id). Warden attaches those spans
to their transaction (or keeps them standalone and adopts them when the transaction arrives later) and rebuilds the
gen_ai rows. Span names checked against `sentry_sdk/consts.py` (`SPANDATA`, `OP`) and `integrations/anthropic.py`:

| Kind | Ops | Data read |
| --- | --- | --- |
| LLM call | `gen_ai.chat`, `gen_ai.text_completion`, `gen_ai.responses`, `gen_ai.embeddings`, legacy `ai.*` | `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens` (includes cached), `gen_ai.usage.input_tokens.cached` (or `cache_read.input_tokens`), `gen_ai.usage.input_tokens.cache_write`, `gen_ai.usage.output_tokens`, `gen_ai.usage.output_tokens.reasoning`, `gen_ai.usage.total_tokens`; legacy `ai.model_id`, `ai.*_tokens.used` |
| Agent | `gen_ai.invoke_agent` (or `gen_ai.operation.name = invoke_agent`) | `gen_ai.agent.name` |
| Tool | `gen_ai.execute_tool` | `gen_ai.tool.name` |

## Ingestion

Item handlers registered in `PerformanceConfig.ready()`: `transaction` and `span`; an event-stored hook indexes error
events by `contexts.trace.trace_id` / `span_id` (`ErrorTraceLink`). Per item:

1. size cap `WARDEN_MAX_TRANSACTION_SIZE` (1 MB) → 413;
2. **rate limit** (below) → 429;
3. **scrubbing**: `ingest.hooks.run_payload_scrubbers(ctx, "transaction" | "span", payload)` — `DropEvent` propagates, the
   core skips the item. Numeric span data (thread ids, token counts, status codes, sizes) is snapshotted before and
   restored after, because scrubbers only need to rewrite strings (a Luhn-valid 15-digit `thread.id` would otherwise
   become `[tarjeta]`); denylisted keys stay `[filtrado]`;
4. normalization (`normalize.py`): timestamps (ISO or epoch; future ones shifted back), ids, status (HTTP codes mapped),
   tags (explicit + implicit), contexts, **span data capped** (64 keys, strings ≤ 1 KB, small structures only, sensitive
   keys `[Filtered]`), and **gen_ai content dropped**: of the `gen_ai.*` / `ai.*` keys only an allowlist of names,
   parameters and `gen_ai.usage.*` counters is kept (no `gen_ai.request.messages`, `gen_ai.response.text`,
   `gen_ai.system_instructions`, `gen_ai.tool.input/output`, `gen_ai.request.available_tools`, `gen_ai.response.tool_calls`,
   …), whatever the project's privacy settings say. v2 segment-level attributes (`sentry.release`, `sentry.segment.*`,
   `sentry.sdk.*`, `process.runtime.*`) are not stored per span;
5. storage in one DB transaction: `Transaction`, `Span` rows (`bulk_create`, max `WARDEN_MAX_SPANS_PER_TRANSACTION` =
   1000, the rest counted in `spansDropped`), `TransactionTag` (explicit tags, max 30), `GenAiSpan`, `AgentRun`,
   `WebVitalSample`, N+1 detection. Duplicate `event_id` per project is ignored.

### Rate limit (decision)

Transactions have **their own quota**, separate from errors: `WARDEN_TRANSACTION_RATE_LIMIT` (default **1000/min** per
project, `0` = unlimited), overridable per project (`transactionRateLimitPerMinute` in the settings endpoint), counted in
`TransactionRateWindow` (same DB-window scheme as `ingest/ratelimit.py::consume`, shared by gunicorn workers). Over the
limit → `429` with `X-Sentry-Rate-Limits: <s>:transaction;span:project:rate_limited`, so SDKs back off **only**
transactions and keep sending errors. Reason: an agent app at `traces_sample_rate=1.0` produces one transaction per
request; sharing the 600/min error quota would let traffic starve error reporting (or vice versa). `span` items attached
to a stored transaction do not count again; standalone span items count as one.

### Agent runs and token accounting (`genai.py`)

- A **run** is a top-level `gen_ai.invoke_agent` span (no agent ancestor in the transaction), or, when gen_ai spans exist
  outside any agent span, the transaction itself (`kind = "transaction"`).
- Run counters: duration, LLM calls, tool calls, input/output/cached/total tokens, models, tools, status, `isFailure`
  (failed agent status or any failed gen_ai span), `errorCount` (error events linked to one of the run's spans; updated
  when the error arrives before or after the transaction).
- No double counting: LLM spans always count; an agent span counts its own usage only if no LLM span below it reports
  usage; tool spans never count. "Tokens of a tool" = tokens of the LLM calls made inside it (nearest
  `execute_tool` ancestor).

## Data model

| Model | Notes | Indexes |
| --- | --- | --- |
| `Transaction` | name, op, status, `is_failure`, start/end, `duration_ms`, env, release, tags, measurements, breakdown (ms per op category), `data` (contexts, request, user, sdk, breadcrumbs ≤ 50) | (project, ts), (project, name, ts), (project, env, ts), trace_id; unique (project, event_id) |
| `Span` | span_id, parent_span_id, op, category, description (≤ 2000), normalized description + group hash (db/http/cache), status, start, duration, data, `segment_id` (standalone only) | (project, category, start), (project, group_hash, start), partial trace_id / start for standalone |
| `TransactionTag` | explicit tags only, for `tag=key:value` filters | (project, key, value, ts), (project, ts) |
| `GenAiSpan` | kind, op, model, agent/tool, within agent/tool, tokens, `counts_tokens`, status, duration | (project, ts), (project, kind, ts) |
| `AgentRun` | see above; `span_ids` (≤ 2000) for error attribution | (project, ts), trace_id |
| `ErrorTraceLink` | event (1:1, cascade) → trace_id, span_id | trace_id |
| `RunScore` | opinion about an AI run: trace_id, optional span_id, `name` (`usuario` by default, `equipo` for team reviews, or the app's own such as `exactitud`), `value` 0..1 (👎 0, 👍 1), scrubbed `comment` (≤ 1000), `source` (`app` / `team`), `author` (team), environment. Matched to runs by trace when read. Unique in practice per (trace, span, name) for apps and (trace, span, author) for the team (upserts) | (project, trace_id), (project, created_at) |
| `PerformanceSettings`, `TransactionRateWindow`, `WebVitalSample`, `PerformanceIssue(+Sample)` | Apdex threshold and rate limit override; per-minute counter; Web Vitals; N+1 detector | |

Migrations: `performance/0001_initial`, `performance/0002_run_scores`.

**Storage per transaction** (measured on SQLite with the e2e agent workload): ≈ 1 KB per `Transaction` row, ≈ 0.6 KB per
span (data is capped, worst case ~64 KB), ≈ 0.25 KB per gen_ai span, ≈ 0.5 KB per agent run, ≈ 0.1 KB per tag; plus
indexes (~40 %). A typical agent transaction with 8 spans (3 LLM calls, 2 tools) is ≈ 10–12 KB; a plain HTTP
transaction with 5 spans ≈ 4–5 KB.

### Retention

- `warden.retention.register_project_data`: `performance.transactions` (Transaction, `timestamp`; cascades to spans, tags,
  gen_ai spans, runs, N+1 samples), `performance.spans` (Span, `start_timestamp`), `performance.web_vitals`,
  `performance.run_scores` (RunScore, `created_at`). The privacy
  app's per-project retention and purge-by-date cover them.
- Global job `performance.retention` (hourly, `register_periodic`): deletes data older than `EVENT_RETENTION_DAYS`, or the
  shorter `WARDEN_TRANSACTION_RETENTION_DAYS` if set (never longer), in batches; old N+1 issues; rate windows > 1 h.

## API (session auth; members read, admins change settings)

All project endpoints are under `/api/orgs/{org}/projects/{project}/performance` and accept `period=1h|24h|7d|14d`
(default 24h), `environment`, `release` and repeated `tag=key:value` (e.g. `tag=store_id:tienda-42`). Errors follow the
core contract (`{"detail": …}`, 404 for non-members and invisible projects).

| Method & path | Response |
| --- | --- |
| `GET …/transactions?sort=count|tpm|avg|p50|p75|p95|failureRate|apdex|users|lastSeen|name&order=&page=&limit=&query=` | `{period, start, end, bucketSeconds, apdexThreshold, totals: Stats, results: (Stats & {name, op, lastSeen})[], total, page, pages}`; `Stats = {count, tpm, avg, max, p50, p75, p95, p99, failureRate, apdex, users}` |
| `GET …/series?transaction=` | `{…window, points: {t, count, tpm, p95, failureRate}[]}` |
| `GET …/summary?transaction=` | `{…window, name, op, stats, histogram: {bucketMs, buckets[]}, slowest: Sample[], statuses[], breakdown: {op, avgMs, share}[], spanGroups[], tags[], sampleSize}` |
| `GET …/events?transaction=&sort=-duration|duration|-timestamp|timestamp&failures=1` | `{results: Sample[], total, page, pages}`; `Sample = {eventId, traceId, name, op, status, isFailure, durationMs, timestamp, environment, release, user, spanCount, breakdown}` |
| `GET …/events/{eventId}` | one transaction summary |
| `GET …/filters` | `{environments: string[], releases: string[]}` |
| `GET …/tags` / `…/tags?key=store_id` | `{keys: {key, count}[]}` / `{key, values: {value, count}[]}` |
| `GET …/ai/overview` | `{…window, totals: {runs, failedRuns, runsWithErrors, llmCalls, toolCalls, inputTokens, outputTokens, cachedTokens, totalTokens, avgDurationMs, p50DurationMs, p95DurationMs, scores: {count, positive, negative, average, scoredRuns, negativeRuns}}, models: {model, calls, failures, …tokens, avgMs, p95Ms}[], tools: {tool, calls, failures, avgMs, p95Ms, llmCallsInside, …tokens}[], agents: {name, kind, runs, failures, llmCalls, toolCalls, …tokens, avgMs, p95Ms}[]}` |
| `GET …/ai/series?groupBy=model|tool|agent` | `{…window, groupBy, groups: string[] (top 6 + "otros"), points: {t, tokens: {group: n}, inputTokens, outputTokens, calls}[]}` |
| `GET …/ai/runs?sort=recent|slowest|tokens&failed=1&feedback=negative&agent=&page=` | `{…window, results: Run[], total, page, pages}`; `Run = {id, traceId, spanId, kind, name, transaction, transactionEventId, timestamp, durationMs, status, isFailure, errorCount, llmCalls, toolCalls, inputTokens, outputTokens, cachedTokens, totalTokens, models, tools, environment, release, tags: [k, v][], scores: {count, positive, negative, average}}`. `feedback=negative`: runs whose trace got a 👎 |
| `GET …/ai/runs/{id}` | `Run & {calls: {spanId, kind, operation, op, model, agent, tool, withinTool, timestamp, durationMs, status, isFailure, …tokens, countsTokens}[], errors[], steps: Step[], stepsTruncated, rootSpanId, scoreList: Score[]}`. `Step = {spanId, parentSpanId, kind (agent / llm / tool / embedding / request / http / db / …), op, label, offsetMs, durationMs, status, isFailure}` plus, for AI steps, `model, tool, agent, operation, input/output/cached/reasoning/totalTokens, countsTokens, finishReason, ttftMs, streaming, temperature`. Every span of the run (≤ 500, earliest first); a `transaction` run gets a synthetic `request` root. Descriptions of non-AI spans are the scrubbed ones already stored; no prompt / response content exists |
| `POST …/ai/runs/{id}/scores {value, comment?, spanId?}` (member+) | the caller's team review (`value` boolean, "up"/"down" or 0..1); sent again it replaces the previous one → `Score` |
| `DELETE …/ai/runs/{id}/scores/{scoreId}` | removes the caller's own team review (403 for anyone else's or app scores) |
| `POST /api/{projectId}/ai/score/` (DSN public key: `X-Sentry-Auth`, `?sentry_key=` or `Authorization: Bearer`) | opinion sent by the app: `{trace_id, value, name?, span_id?, comment?, environment?}` → `202 {id}`. CORS open. Same (trace, span, name) replaces the previous value. Comment through the privacy scrubbers. 400 on invalid input, 429 above `SCORE_RATE_PER_MINUTE` (600) per project (the key is public) |
| `GET …/vitals`, `…/queries`, `…/queries/{groupHash}` | Web Vitals p75 per page; DB queries grouped by normalized SQL (API only, no UI yet) |
| `GET …/issues?status=`, `GET/PATCH …/issues/{id} {status}` | N+1 performance issues |
| `GET/PUT …/settings {apdexThreshold?, transactionRateLimitPerMinute?}` (PUT admin+) | settings + effective limits and retention |
| `GET /api/orgs/{org}/traces/{traceId}` | `{traceId, startTimestamp, timestamp, durationMs, projects[], transactions[], spans[], errors: {eventId, issueId, shortId, projectSlug, title, culprit, level, timestamp, spanId}[], truncated}` — every project of the org the caller can see; 404 when nothing visible |
| `GET /api/orgs/{org}/traces/{traceId}/meta` | `{traceId, transactionCount, errorCount, durationMs, root}` (the event "Traza" card) |

### Token API for AI usage (`/api/0/projects/{org}/{project}/ai/*`, Warden extension)

For external dashboards (e.g. a management view that turns tokens into money). `Authorization: Bearer <personal
token>` with `project:read`; organization auth tokens (CI) get `403` even though `org:ci` implies `project:read`.
Visibility as in the rest of `/api/0/` (non-member / hidden project `404`, missing scope `403`). GET only; code in
`sentryapi/ai.py`, sharing the views of `performance/ai_views.py` (`AiProjectView.resolve` / `extra`).

| Route | Response |
|---|---|
| `GET …/ai/usage?start=YYYY-MM-DD&end=YYYY-MM-DD&environment=` | `{project: {slug, name, platform}, webUrl, start, end, retentionDays, days: {date, runs, failedRuns, runsWithErrors, avgDurationMs, p95DurationMs, llmCalls, toolCalls, failedCalls, models: {model, calls, failures, inputTokens, outputTokens, cachedTokens, cacheWriteTokens, reasoningTokens, totalTokens}[], agents: {name, kind, runs, failures}[]}[]}` |
| `GET …/ai/overview`, `…/ai/runs`, `…/ai/runs/{id}` | Same as the web API above, plus `webUrl` (top level and per run) |

`usage`: inclusive UTC days (default the last 14 ending today, at most 92, `400` otherwise); only days with
activity. `inputTokens` includes `cachedTokens` and `cacheWriteTokens` (sentry-sdk semantics); tokens are summed
over the spans that count them (`counts_tokens`), so `models[]` also carries agent spans without LLM children (their
`calls` is 0). `failedRuns` counts failed runs or runs with linked errors, `failedCalls` failed LLM / embedding / tool
spans. `webUrl` = `{WARDEN_PUBLIC_URL}/{org}/{project}/ai` for the project and
`{WARDEN_PUBLIC_URL}/{org}/traces/{traceId}?span={spanId}` for a run.

## UI

- **Rendimiento**: filters (period, environment, release, one tag such as `store_id`), tiles (count, throughput, p50,
  p95, failure rate, Apdex), transactions per interval, sortable transaction table (p50/p75/p95, throughput, failures,
  Apdex); "Problemas N+1" tab. **Resumen**: stats, series, duration histogram, time per op, tags, slowest span groups,
  example traces.
- **Traza**: waterfall joining every transaction of the trace (child transactions nest under the span that called
  them), collapsible, error markers on their span, token chips on gen_ai spans, detail panel (span data without any
  gen_ai content key; a second client-side filter hides them even if present), **Ver perfil** on transactions that have a
  profile (profiling feature, `profileId` in the trace API), errors without span listed apart.
- **IA**: tiles (runs, failed, LLM/tool calls, input/cached/output/total tokens, run p50/p95, share of positive
  opinions), stacked token chart per model / tool / agent, tables per model, tool and agent, runs (recent, slowest,
  most tokens, failed, with 👎) linking to the run page; **Crear alerta de IA** (admins) opens a metric alert preset.
- **Ejecución** (`/:org/:project/ai/runs/:id`, `RunPage.tsx` + `runTree.ts`), for people who are not developers:
  - *Qué pasó*: the run told in numbered Spanish sentences ("Consultó al modelo X (1,2 s · 7 k tokens) y decidió usar
    una herramienta"), the ending (ok / with problems) and the step that kept it waiting the longest (own time, ≥ 25 %).
    Sentences point at their node in the diagram.
  - *Cómo pasó*: tree diagram (connector lines, one node per step with icon, kind, name, duration, tokens and the stop
    reason in words) with a time lane per step. Consecutive leaf siblings of the same non-AI kind fold into one node
    ("3 consultas a la base de datos"). **Ver cómo pasó** replays the run: run time maps linearly onto 6–18 s on screen
    (≈ 1.5 s per AI step), 0.5× / 1× / 2×, scrub bar, playhead, the running step pulses, pending ones dim, a live line
    says what is happening ("Ahora: consultando al modelo…"), tokens count up, and the story highlights the same step.
    With reduced motion the replay still advances but without pulses or springs.
  - Step detail sheet (`?step=` in the URL): what it is, start / duration, result, model / tool, how it ended, time to
    first token, tokens (in, cached, out, reasoning), temperature, streaming, link to the trace.
  - *Opiniones*: the app's users' 👍 / 👎, ratings and comments, and the team review (👍 / 👎 + note, one per member);
    when no app sent any, a snippet with this project's endpoint and key. **Alerta para este agente** (admins).
- Error events: "Traza" section with **Ver traza** when the trace has stored transactions.

## Configuration

| Var | Default | |
| --- | --- | --- |
| `WARDEN_TRANSACTION_RATE_LIMIT` | 1000 | transactions/min per project, 0 = unlimited |
| `WARDEN_TRANSACTION_RETENTION_DAYS` | = `EVENT_RETENTION_DAYS` | only shorter values apply |
| `WARDEN_MAX_SPANS_PER_TRANSACTION` | 1000 | |
| `WARDEN_MAX_TRANSACTION_SIZE` | 1 MB | per item |
| `WARDEN_N_PLUS_ONE_MIN_REPEATS` / `_MIN_DURATION_MS` | 5 / 0 | N+1 detector |
| `WARDEN_PERFORMANCE_SAMPLE_LIMIT` | 50000 | rows used for percentiles on SQLite (PostgreSQL uses `percentile_cont`) |

No new runtime dependencies. Tests: `anthropic==1.15.0` in `requirements-dev.txt`.

## Limitations

- Span streaming mode (`_experiments={"trace_lifecycle": "stream"}`, segments sent only as `is_segment` spans, no
  `transaction` item) is not turned into transactions: those spans are stored standalone and shown in their trace only.
- Percentiles on SQLite come from the newest 50 000 rows; PostgreSQL is exact.
- Tag filters index only explicit transaction tags (max 30 per transaction); the IA page filters one tag at a time.
- Error ↔ run attribution needs the error's `contexts.trace.span_id` to be one of the run's spans; errors captured
  after the span closed (e.g. by a web-framework integration at the transaction level) count on the trace, not the run.
- Runs nested in another agent's tool are part of the outer run. Concurrent arrival of an error and its transaction can
  miss one count in `errorCount` (the trace view always lists all errors).
- Web Vitals and DB-query views have API endpoints but no UI yet.
