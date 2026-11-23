# Profiling: transaction profiles and continuous profiling

Backend app `backend/profiling/`, frontend module `frontend/src/features/profiling/` (routes `/:org/:project/profiling…`,
sidebar entry "Profiling").

Applications send sampled stacks with the official Sentry SDKs (only the DSN changes). Warden stores each profile as a
compressed blob, keeps pre-aggregated per-hour function stats, and shows flame graphs, the slowest functions (filtered by
transaction, environment and release) and the profiles of a transaction or a trace.

Profiling does not depend on the performance feature's models. Profiles are linked to transactions and traces only by
`trace_id`, transaction name and the transaction's `event_id` (`transactionId`), which the performance UI can use to link
here (see "Links from other features").

## SDK compatibility

| SDK | Mode | Envelope item | Verified |
| --- | --- | --- | --- |
| `sentry-sdk` (Python) | transaction profiles: `profiles_sample_rate` | `profile` (sample format v1) | `tests/test_profiling_sdk_e2e.py` (2.72.0 against `live_server`) |
| `sentry-sdk` (Python) | continuous: `profile_session_sample_rate` + `profile_lifecycle="trace"` or `"manual"` (`sentry_sdk.profiler.start_profiler()` / `stop_profiler()`), or `_experiments={"continuous_profiling_auto_start": True}` | `profile_chunk` (v2) | same file, the three modes |
| `@sentry/node` + `@sentry/profiling-node` 11 | continuous only (`profileSessionSampleRate`, `profileLifecycle: "trace" \| "manual"`) | `profile_chunk` (v2) | `scripts/profiling-node-e2e/` (manual, 11.2.0); captured chunk replayed in `tests/test_profiling_ingest.py` |
| other SDKs sending sample format v1/v2 (browser JS, Cocoa, …) | — | `profile` / `profile_chunk` | parsed by the same code, not verified |

Python setup (sentry-sdk ≥ 2.24):

```python
sentry_sdk.init(
    dsn="https://<key>@warden.patternqa.com/<project_id>",
    traces_sample_rate=1.0,
    profile_session_sample_rate=1.0,   # continuous profiling (recommended by the SDK)
    profile_lifecycle="trace",         # profile while a root span is open
    # profiles_sample_rate=1.0,        # transaction profiles (deprecated by the SDK, still supported here)
)
```

Python profiles measure **wall-clock** time: a function waiting on the network (an LLM call, a database query) appears with
that waiting time as self time. That is what an LLM-agent app usually wants to see.

Not supported: the legacy Android format (`sampled_profile` / base64 trace files), symbolication of native frames, and
JavaScript source maps for profile frames (minified browser frames are shown as sent).

## Ingestion

Item handlers registered with `ingest.hooks.register_item_handler` for `profile` and `profile_chunk`. A profile never fails
the envelope: invalid, oversized, duplicate, too old or over-quota profiles are logged and dropped and the SDK still gets 200.

1. Size check (`WARDEN_PROFILE_MAX_SIZE`, decompressed item) and JSON decode.
2. **Privacy scrubbing** (see below). `DropEvent` from a failed scrubber propagates to the core, which skips the item.
3. Normalization (`profiling/normalize.py`): frames are deduplicated and their `in_app` decided with the shared ingestion
   rules (`node_modules`, `@sentry/*` … never in-app; sentry-python leaves the standard library unset → not in-app);
   stacks are stored root → leaf (the wire format is leaf first), truncated to 256 frames (leaf side kept); samples are
   sorted, capped at `WARDEN_PROFILE_MAX_SAMPLES` (the profile is then marked `truncated`); at most 20 000 frames, 50 000
   stacks and 256 threads. Chunks get their start from the first sample timestamp (clamped to now).
4. Dedupe by `(project, profile_id)` (`event_id` of a transaction profile, `chunk_id` of a chunk); profiles older than the
   retention are dropped; then the per-project hourly **quota** (`WARDEN_PROFILE_QUOTA_PER_HOUR`, project override in
   settings, 0 = unlimited).
5. The normalized document is written as a gzip JSON blob; the `Profile` row and the per-hour `TransactionStat` /
   `FunctionStat` rows are written in one transaction (the blob is deleted if that fails).

**Time model** (same as Sentry): a sample stands for the time until the next sample of the same thread (capped at 10× the
thread's median interval); the last one gets the median interval. Self time = samples where the function is the leaf;
total time = samples where it is anywhere in the stack (once per sample, so recursion is not doubled). Functions are
identified by `hash(package + function)`, so different lines of a function merge. Stats use the transaction's active
thread for transaction profiles, and every thread except the SDK's own (`sentry.*`) for chunks. The 300 functions with the
most total time per profile are kept in the stats (in-app functions with self time are always kept).

## Personal data

Every `profile` / `profile_chunk` payload goes through `ingest.hooks.run_payload_scrubbers(ctx, item.type, payload)`
(the privacy feature's scrubber) before anything is parsed or stored. The scrubber sees **the metadata only**:

- set aside and put back afterwards, without scrubbing: `profile.frames`, `profile.stacks`, `profile.samples`, the top-level
  ids (`event_id`, `chunk_id`, `profiler_id`, `timestamp`, `version`) and, in each `transactions[]` item, `id`, `trace_id`,
  `segment_id`, `active_thread_id`, `relative_start_ns`, `relative_end_ns`;
- scrubbed: everything else: transaction names, environment, release, device, os, runtime, sdk, measurements, tags,
  `profile.thread_metadata` (thread names) …

Why not the whole payload (measured with `sentry-sdk`-shaped profiles, default rules, this dev machine):

| samples | payload | full scrub | metadata scrub | parse | stats | blob |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 000 | 1.9 MB | 54 ms | 0.1 ms | 23 ms | 7 ms | 224 kB |
| 12 000 | 2.8 MB | 110 ms | 0.1 ms | 40 ms | 23 ms | 420 kB |
| 100 000 | 11 MB | 680 ms | 0.1 ms | 104 ms | 121 ms | 764 kB |

The full scrub is slow on big profiles (and on the production CPU it approaches the scrubber's 2 s budget, after which the
profile would be dropped), and above all it **corrupts the profile**: sample strings are digit runs, so a Luhn-valid
15-digit Linux thread id became `[tarjeta]` (half of the samples lost their thread) and 9-digit `elapsed_since_start_ns`
offsets became `[telefono]`. Frames carry only code locations (`function`, `module`, `filename`, `abs_path`, `lineno`,
`in_app`), which the scrubber leaves untouched anyway, so skipping them loses nothing. `abs_path` may contain a home
directory (`/home/<user>/…`); configure `project_root` / deploy outside home directories if that matters.

## Storage and retention

- Blobs: `WARDEN_PROFILE_STORAGE_DIR` (default `backend/media/profiles/`, gitignored), keys
  `<project_id>/<YYYY>/<MM>/<DD>/<profile_id>.json.gz`. `storage.py` isolates the backend (save/load/delete/exists) so an
  S3 backend can be added later.
- Size per profile: the real sentry-python profiles from the e2e app (≈ 200 ms, 45–70 samples) take 0.9–2.3 kB; a 30 s
  transaction profile (≈ 3 000 samples per thread) 100–250 kB; a 100 000-sample worst case 764 kB (above, with very diverse
  stacks; real ones repeat more). Plus a ~1 kB row and up to 300 `FunctionStat` rows per hour/transaction/env/release.
- Global retention job `profiling.retention` (`warden.periodic`, hourly): profiles, blobs and stats older than
  `WARDEN_PROFILE_RETENTION_DAYS` (default 14, never longer than `EVENT_RETENTION_DAYS`), quota windows older than 2 days.
- `register_project_data`: `profiling.profiles` (`Profile.timestamp`), `profiling.transaction_stats` and
  `profiling.function_stats` (`bucket`), so the privacy feature's per-project retention and purge-by-date (also by
  environment) cover them. Deleting a `Profile` row (retention, purge, project deletion, admin) deletes its blob after the
  transaction commits (`post_delete` signal).

## Configuration (env vars or Django settings)

| Var | Default | Notes |
| --- | --- | --- |
| `WARDEN_PROFILE_STORAGE_DIR` | `backend/media/profiles` | blob root; must be writable by gunicorn and the worker |
| `WARDEN_PROFILE_RETENTION_DAYS` | `14` | capped by `EVENT_RETENTION_DAYS` |
| `WARDEN_PROFILE_QUOTA_PER_HOUR` | `1000` | profiles + chunks per project and hour; `0` = unlimited |
| `WARDEN_PROFILE_MAX_SIZE` | `10485760` | bytes per decompressed item (the envelope limits of the core still apply) |
| `WARDEN_PROFILE_MAX_SAMPLES` | `100000` | samples kept per profile (minimum 100) |

## Models (migration `profiling/0001_initial`)

- `Profile`: project, `profile_id` (unique per project), `kind` (`transaction` | `chunk`), platform, environment, release,
  `transaction_name`, `transaction_id`, `trace_id`, `profiler_id`, `timestamp`, `duration_ns`, `sample_count`,
  `thread_count`, `active_thread_id`, `truncated`, sdk/runtime/os/arch, `blob_key`, `blob_size`, `received_at`.
  Indexes on (project, timestamp), (project, transaction_name, timestamp), (project, trace_id), (project, transaction_id),
  (project, profiler_id, timestamp).
- `TransactionStat`: per hour × transaction × environment × release: count, duration sum, log histogram.
- `FunctionStat`: per hour × transaction × environment × release × function fingerprint: self/total ns and samples,
  occurrences (profiles), histogram of the function's total time per profile.
- `ProfilingSettings` (1:1 project): `quota_per_hour` override. `ProfileQuotaWindow`: accepted/dropped per project and hour.

## Web API

Session auth, members read, admins change settings; non-members get 404. Base:
`/api/orgs/{org}/projects/{project}/profiling`. Common filters: `period` (`1h`, `24h` default, `7d`, `14d`), `environment`,
`release`, `transaction` (`transaction=` with an empty value = continuous chunks). Durations are in milliseconds.

- `GET …/profiles?transaction=&traceId=&transactionId=&profilerId=&kind=transaction|chunk&sort=timestamp|duration&page=`
  → `{results: ProfileSummary[], total, page, pages}` (25 per page). With an id filter and no explicit `period`, the whole
  retention is searched.
  `ProfileSummary = {profileId, kind, platform, transaction, transactionId, traceId, profilerId, timestamp, durationMs,
  environment, release, sampleCount, threadCount, truncated, sdk: {name, version} | null, runtime, os, deviceArch}`
- `GET …/profiles/{profileId}?thread=<id>|all` → `ProfileSummary + {activeThreadId, threads: [{id, name, samples, active,
  sdk}], thread, flamegraph}`. Default thread: the transaction's active thread, or for chunks `MainThread` / the busiest
  non-SDK thread.
  `flamegraph = {functions: [{function, package, filename, lineno, inApp, fingerprint}], root, totalNs, prunedNodes}`,
  nodes `{f: function index (-1 = root), t: total ns, s: self ns, n: samples, c: children}` sorted by total time.
- `GET …/profiles/{profileId}/raw` → the normalized blob (`Content-Encoding: gzip`, JSON, download).
- `GET …/flamegraph?transaction=…` → call tree merged from the latest 200 profiles of the transaction:
  `{period, start, end, transaction, profilesTotal, profilesUsed, functions, root, totalNs, prunedNodes}` (nodes under
  0.05 % of the total are pruned).
- `GET …/functions?sort=self|total|avg|p75|count|regression&inApp=1&query=&limit=` → slowest functions:
  `{period, start, end, previousStart, totalFunctions, results: [{fingerprint, function, package, inApp, selfMs, totalMs,
  selfSamples, totalSamples, profiles, avgMs, p75Ms, p95Ms, previous: {selfMs, totalMs, profiles, avgMs, p75Ms} | null,
  change, transactions: string[]}]}`. `avgMs`/`p75Ms` are the function's total time per profile; `change` compares
  `avgMs` with the previous period of the same length; `regression` sorts by that change (≥ 3 profiles in both periods).
- `GET …/transactions?query=` → `{period, start, end, results: [{transaction, kind, profiles, lastSeen, avgDurationMs,
  p75DurationMs, p95DurationMs, topFunctions: [{fingerprint, function, package, inApp, selfMs, totalMs}]}]}` (top 100).
- `GET …/filters` → `{environments: string[], releases: string[]}` seen in the period.
- `GET …/settings` → `{quotaPerHour, defaultQuotaPerHour, effectiveQuotaPerHour, retentionDays, maxProfileSizeBytes,
  currentHour: {start, accepted, dropped}, storage: {profiles, bytes}}`; `PUT {quotaPerHour: int | null}` (admin+).

## Links from other features

- SPA: `/:org/:project/profiling?tab=profiles&traceId=<trace_id>` (also `profilerId=`, `transaction=`),
  `/:org/:project/profiling/profiles/<profileId>`, `/:org/:project/profiling/flamegraph?transaction=<name>`.
- Python: `profiling.lookup.profile_for_transaction(project_id, event_id)`, `profiles_for_trace(project_id, trace_id)`,
  `chunks_for_profiler(project_id, profiler_id, start, end)` return `ProfileRef`s with an SPA `path`. A transaction sent
  with continuous profiling carries `contexts.profile.profiler_id`; its chunks are the ones of that profiler overlapping
  the transaction.

## Tests

`tests/test_profiling_ingest.py` (26: fixtures of sentry-python 2.72 and @sentry/node 11.2 payloads, invalid input,
quota, dedupe, scrubbing incl. Luhn thread ids and fail-closed, retention, privacy purge/retention, blob clean-up),
`tests/test_profiling_api.py` (17), `tests/test_profiling_sdk_e2e.py` (4: real sentry-sdk against `live_server`:
transaction profile, continuous `trace`, `manual` and auto start).

## Limitations

- One aggregated flame graph uses at most the 200 most recent profiles of the transaction; continuous chunks are not
  sliced per transaction (they appear as "Perfilado continuo"; link them by `profiler_id` and time).
- The function table is pre-aggregated per hour, so `period=1h` covers up to two hourly buckets.
- Blobs live on the local disk of the host (no S3 backend yet). If the process dies between writing a blob and its row,
  that blob is orphaned (no orphan sweep).
- `@sentry/node` envelopes use chunked transfer encoding, which Django's `runserver` does not de-chunk: use gunicorn
  (production setup) to test Node locally.
- The privacy page shows the profiling data kinds with their registry names (`profiling.profiles`, …): its Spanish
  labels live in the privacy app.
- No profiling alerts and no per-function regression notifications.
