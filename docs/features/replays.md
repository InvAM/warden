# Session replays

Backend app `backend/replays/`, frontend module `frontend/src/features/replays/` (routes `/:org/:project/replays`,
`/:org/:project/replays/:replayId`, `/:org/:project/replays/settings`; sidebar entry "Grabaciones"; an event section
"Grabación de sesión" on the issue page).

Warden ingests the browser SDK's session replays (rrweb recordings), lists them per project and plays them back with
a timeline of breadcrumbs, console messages, navigations, network requests and errors.

## Privacy (read this first)

The organization rule is **zero personal data by default**, and a recording shows what the user saw. So:

1. **Off by default.** `ReplaySettings.enabled` ("Aceptar grabaciones de sesión") is `false` for new and existing
   projects (no row = defaults). While off, every `replay_event`, `replay_recording` and `replay_video` item is dropped
   at ingestion: nothing is stored, not even the replay id. Each dropped segment is counted in `ReplayDropStat`
   (`project`, UTC `date`, `reason`, `count`), shown on the settings page.
2. **The page content relies on SDK masking.** rrweb DOM snapshots and mutations are stored as the SDK sent them.
   The browser SDK masks all text (`maskAllText`), all form inputs (`maskAllInputs`) and blocks images, video, canvas
   and iframes (`blockAllMedia`) **by default**: text arrives as `****`. Warden cannot detect personal data in DOM text
   that the SDK sent unmasked. Keep the defaults; unmask only specific safe elements (`sentry-unmask` class / `unmask`
   option) and block extra elements with `sentry-block`.
3. **Unmasked recordings are rejected by default.** Segment 0 carries the SDK's `options` custom event
   (`maskAllText`, `maskAllInputs`, `blockAllMedia`, …). With `ReplaySettings.require_masking` (default `true`,
   "Rechazar grabaciones sin enmascarar") a recording whose SDK disabled any of the three is dropped
   (`unmasked`); its later segments then have no segment 0 and are dropped as `orphan`. Recordings without an
   `options` event (very old SDKs) are accepted. The masking flags are stored on the replay and the player warns
   when a recording was captured without masking.
4. **Server-side scrubbing.**
   - The `replay_event` payload goes through `ingest.hooks.run_payload_scrubbers(ctx, "replay_event", payload)` before
     anything is read from it. With the privacy defaults, `user.email`/`username`/`name` are dropped (only `user.id`
     is kept), emails, cards, phones and IPs inside URLs/tags are replaced. A scrubber failure raises `DropEvent`,
     which propagates to the core; the segment is counted as `scrub_failed` and nothing is stored.
   - Inside the recording, the SDK's own data is scrubbed with kind `"replay_recording"`: breadcrumbs (console
     messages and arguments, click selectors), performance spans (URLs, and request/response bodies and headers when
     `networkDetailAllowUrls` captures them), meta events (page URL) and other custom events. They are passed as
     `{"breadcrumbs": [...], "spans": [...], "custom": [...], "meta": [...]}`, so breadcrumbs and spans get the same
     treatment as an error event's. Same fail-closed rule.
   - Browser and OS are parsed from the User-Agent **before** scrubbing (versions such as `155.0.0.0` look like IPs);
     nothing else is read before the scrubbers run.
5. **Retention.** `Replay` (`started_at`) and `ReplaySegment` (`timestamp`) are registered with
   `warden.retention.register_project_data` as `replays.replays` and `replays.segments`, so the privacy feature's
   per-project retention and purge-by-date cover them. The global job `replays.cleanup` (hourly) deletes replays and
   segments older than `REPLAYS_RETENTION_DAYS` (default and maximum: `EVENT_RETENTION_DAYS`) and drop counters older
   than 90 days. Admins can also delete a single replay.

## Ingestion

The browser SDK sends each segment as one envelope whose header `event_id` is the replay id:

```
{"event_id":"<replay_id>","sent_at":"…","sdk":{…}}
{"type":"replay_event"}
{"type":"replay_event","replay_id":"…","segment_id":N,"replay_type":"session|buffer","replay_start_timestamp":…,
 "timestamp":…,"urls":[…],"error_ids":[…],"trace_ids":[…],"request":{"url","headers":{"User-Agent"}},"user":{…},
 "environment","release","dist","platform","sdk","contexts","tags"}
{"type":"replay_recording","length":L}
{"segment_id":N}\n<JSON array of rrweb events, plain or zlib-compressed>
```

- `replay_event` handler: if replays are off, returns (the recording handler counts the segment). Otherwise it
  decodes the JSON (≤ 1 MB), reads the client info, runs the payload scrubbers and keeps the scrubbed event on the
  ingest context.
- `replay_recording` handler: parses the `{"segment_id"}` header line and the body — plain JSON (`useCompression:
  false`) or zlib/gzip (the SDK default), capped at `REPLAYS_MAX_SEGMENT_SIZE` decompressed (10 MB) — checks the
  masking options, scrubs the custom events, extracts the timeline and stores the segment and the merged replay
  metadata in one transaction (`select_for_update` on the replay; concurrent first segments are handled).
- Segments are stored **zlib-compressed** in the database (`BinaryField`, `bytea` on PostgreSQL): the SDK's own zlib
  stream is kept as is when nothing was scrubbed; otherwise the (scrubbed) JSON is recompressed at level 6. No extra
  files or object storage: backups and deletes stay with the database (single-server deploy).
- Merging across segments: `started_at = min(replay_start_timestamp)`, `finished_at = max(timestamp)`, first
  non-empty environment/release/dist/platform/type/browser/OS/SDK/user/tags; `urls` (≤ 100), `error_ids` (≤ 100),
  `trace_ids` (≤ 100) are unions; `segment_count`, `size_bytes` (stored) and `raw_size_bytes` (uncompressed) add up.
- **Multi-segment / buffer mode.** Session mode sends segments 0, 1, 2… every few seconds. Buffer mode
  (`replaysOnErrorSampleRate`) keeps the last 60 s in memory and sends them (as segment 0, `replay_type: "buffer"`)
  after an error, then continues as a session. Segment 0 must arrive first (the SDK sends segments sequentially):
  a later segment without a stored replay is dropped as `orphan`. A repeated segment id (SDK retry) is ignored.
  At most `REPLAYS_MAX_SEGMENTS` (1000) segments per replay.
- `replay_video` (mobile session replay) is not supported: dropped and counted (`unsupported`, or `disabled`).
- Replay items never count against the project's event rate limit, and a broken replay item never affects the error
  events of the same envelope.

Drop reasons (`DropReason`): `disabled`, `unmasked`, `scrub_failed`, `invalid` (bad JSON/header, recording without
its `replay_event`), `too_large`, `too_many_segments`, `orphan`, `unsupported`.

### Errors ↔ replays

- Event enricher `add_replay_context`: error events get `contexts.replay = {"type": "replay", "replay_id": …}` from
  the SDK's `replayId` tag (session and buffer mode) or the envelope's `trace.replay_id` (dynamic sampling context),
  as Sentry does. The id is not personal data and is stored even when replays are off.
- `error_ids` of each segment link the errors the SDK saw; the event-stored hook `link_error` also adds errors that
  carry the replay id but arrived after their segment.

## Web API

Session auth. Members read; admin+ change settings and delete (403); non-members 404.

### `GET /api/orgs/{org}/projects/{project}/replays/settings`

```json
{
  "enabled": false, "requireMasking": true, "updatedAt": null, "canEdit": true, "retentionDays": 30,
  "drops": {"days": 30, "total": 4, "byReason": {"disabled": 4},
            "reasons": [{"id": "disabled", "label": "Grabaciones desactivadas"}, "…"]},
  "usage": {"replays": 0, "segments": 0, "storedBytes": 0}
}
```

`PUT`/`PATCH` (admin+) with `{"enabled"?: bool, "requireMasking"?: bool}` → the same shape. Changes are audit-logged
as `replays.update` with the changed fields.

### `GET …/replays?query=&environment=&release=&errors=true&sort=startedAt|oldest|duration|errors&page=&limit=`

`query` matches the first URL (icontains), the replay id or `user.id`. Default sort: newest first.

```json
{"results": [{
  "id": "a5e2c50201c14b5ca63c3d7fb43ce04f", "replayType": "session",
  "startedAt": "2026-10-16T03:45:52.160Z", "finishedAt": "2026-10-16T03:46:20.576Z", "durationMs": 28415,
  "url": "http://[ip]:8108/tienda/?…", "urlCount": 2, "errorCount": 1,
  "environment": "qa", "release": "tienda@1.4.0",
  "browser": {"name": "Chrome", "version": "155.0.0.0"}, "os": {"name": "Windows", "version": "10.0"},
  "user": {"id": "u-42"}, "segmentCount": 4, "sizeBytes": 4577
}], "total": 1, "page": 1, "pages": 1}
```

### `GET …/replays/{replayId}` (32 hex, dashes accepted) → `ReplaySummary` +

```jsonc
{
  "urls": ["…"], "errorIds": ["b409…"], "traceIds": ["d0c8…"], "dist": null, "platform": "javascript",
  "sdk": {"name": "sentry.javascript.browser", "version": "11.7.0"}, "tags": [["k", "v"]],
  "masking": {"maskAllText": true, "maskAllInputs": true, "blockAllMedia": true}, "rawSizeBytes": 22415,
  "errors": [{"eventId": "b409…", "issueId": 1, "shortId": "TIENDA-1", "title": "TypeError: …", "level": "error",
              "timestamp": "2026-10-16T03:46:13.433Z"}],
  "timeline": [
    // kind: click | input | multiClick | slowClick | console | navigation | network | error | breadcrumb
    {"timestamp": "…Z", "offsetMs": 4319, "kind": "console", "category": "console", "level": "log",
     "message": "added item 1", "data": null},
    {"timestamp": "…Z", "offsetMs": 4320, "kind": "network", "category": "resource.fetch", "level": null,
     "message": "GET /cart.json?add=1", "data": {"method": "GET", "statusCode": 200, "durationMs": 12}},
    {"timestamp": "…Z", "offsetMs": 21273, "kind": "error", "category": "error", "level": "error",
     "message": "TypeError: …", "data": {"eventId": "b409…", "issueId": 1, "shortId": "TIENDA-1"}}
  ]
}
```

The timeline (≤ 1000 items per segment, ≤ 5000 per replay) is extracted at ingestion from the scrubbed custom events
and stored per segment (`ReplaySegment.timeline`); errors come from the stored error events. Left out: noisy
breadcrumbs (`ui.focus`, `ui.blur`, `ui.keyDown`, `replay.mutations`, `sentry.*`), the `navigation` breadcrumb
(duplicated by the `navigation.*` span, which has the full URL), paints, web vitals, memory and static resources.

`DELETE …/replays/{replayId}` (admin+) → 204 (segments cascade; error events are kept).

### `GET …/replays/{replayId}/recording?segment=0`

All rrweb events of the segments `>= segment`, in segment order, as one JSON array (segments are concatenated
without parsing). Gzip-encoded when the client accepts it and the body is > 1 KB; `Cache-Control: private, no-store`.

## Frontend

- **Grabaciones** (`/:org/:project/replays`): search (URL, replay id, user id), environment, sort, "sólo con errores";
  rows with path, id, pages, user id, mode, duration, errors, environment, release, browser · OS and start time. A
  callout explains when replays are off.
- **Detail**: facts (start, duration, errors, environment, release, browser, OS, user id, mode, size), a warning when
  the SDK did not mask, the **rrweb player** (`@sentry/rrweb` 2.44.0 `Replayer`, lazy-loaded in its own ~82 KB chunk,
  scaled to the available width, play/pause, scrubber with error and navigation markers, speed 1–8×, skip
  inactivity), the errors of the session (link to the issue event, "Ver momento") and the visited pages; on the right
  the timeline with filters (Todo / Errores / Consola / Navegación / Clics / Red), synced with playback (active item
  highlighted and scrolled into view); clicking an item seeks the player. SDK custom events (type 5, whose timestamps
  mix seconds and milliseconds) are not given to the player. `?t=<epoch ms>` starts 3 s before that moment.
- **Configuración**: the opt-in and masking toggles (admin+), the privacy explanation, stored usage, dropped segments
  per reason (30 days) and the SDK snippet.
- **Issue page**: event section "Grabación de sesión" when the event has `contexts.replay.replay_id` (or the
  `replayId` tag), with "Ver grabación" (positioned at the error) or why the recording is unavailable.

The recorded DOM is untrusted input (anyone with the public DSN can send a recording). rrweb rebuilds it in an iframe
sandboxed without `allow-scripts`/`allow-forms`, the SPA's CSP (`script-src 'self'` + hashes) applies to it, and
pointer events on links, buttons and inputs are disabled inside the replay.

## SDK compatibility

Tested with real envelopes captured from `@sentry/browser` 11.7.0 (`tests/fixtures/replays/`): session mode with
`useCompression: false` (plain) and the default compression (zlib), and buffer mode (`replaysOnErrorSampleRate`).
Envelope format and rrweb events are the same for `@sentry/react`, `@sentry/vue`, `@sentry/angular`, `@sentry/nextjs`
(browser side) and SDK v7+. Mobile session replay (`replay_video`) is not supported.

```js
Sentry.init({
  dsn: "…",
  integrations: [Sentry.replayIntegration({ maskAllText: true, maskAllInputs: true, blockAllMedia: true })],
  replaysSessionSampleRate: 0.1,
  replaysOnErrorSampleRate: 1.0,
});
```

## Storage

Measured with the fixtures (a small shop page, ~28 s sessions, privacy defaults): segments of 22.4 KB of rrweb JSON
are stored as **≈ 4.6 KB** (4.6–4.8 KB for the three fixture sessions), i.e. **≈ 10 KB per minute of replay** (≈ 47 KB/min uncompressed) plus a few hundred bytes
of metadata and timeline per segment. The full snapshot dominates: a real application page (larger DOM, inlined CSS)
typically weighs 20–100 KB compressed for segment 0, and busy pages (animations, frequent mutations, scrolling) add
more per minute. Use `replaysSessionSampleRate` to bound the volume and `REPLAYS_RETENTION_DAYS` to keep less.

## Models and migrations

`replays/migrations/0001_initial.py`: `ReplaySettings` (OneToOne `Project`), `ReplayDropStat` (unique
project/date/reason), `Replay` (unique project/replay_id; indexes project+started_at, project+environment,
started_at), `ReplaySegment` (FK replay + project; unique replay/segment_id; indexes project+timestamp, timestamp).
No changes to other apps' models. Wiring: one line in `INSTALLED_APPS`, one `include` in `warden/api_urls.py`, one
entry in `frontend/src/features.tsx`.

## Configuration

| Setting / env var | Default | Notes |
| --- | --- | --- |
| `REPLAYS_RETENTION_DAYS` | `EVENT_RETENTION_DAYS` | never longer than it; per-project privacy retention still applies |
| `REPLAYS_MAX_SEGMENT_SIZE` | `10485760` | bytes, decompressed |
| `REPLAYS_MAX_SEGMENTS` | `1000` | per replay |

Worker job: `replays.cleanup` (hourly). New frontend dependency: `@sentry/rrweb` 2.44.0 (pinned). No new backend
dependency or system package.

## Limitations

- DOM content is only as private as the SDK masking: Warden scrubs the SDK's data inside the recording (console,
  breadcrumbs, URLs, network details) but not DOM text nodes or attributes (a `mailto:` link's `href`, a `title`
  attribute, text under `sentry-unmask`). Unmasked recordings are rejected by default, but an SDK can still unmask
  individual elements.
- Recordings may reference external resources (stylesheets, fonts, background images in CSS) that the viewer's
  browser loads when playing (allowed by the CSP's `img-src https:`); with `blockAllMedia` images are not recorded.
- Mobile replays (`replay_video`) and canvas recording are not supported.
- No rate limit or per-project quota specific to replays (only the envelope size caps); use SDK sampling.
- Segment 0 must be stored for a replay to exist; out-of-order delivery of later segments before segment 0 drops them.
- The recording endpoint returns the whole replay in one response (fine for typical sessions; very long sessions
  download several MB before playing).
- Per-project retention or a purge that deletes some segments leaves `segmentCount`/`sizeBytes` of the replay
  unchanged until the replay itself is deleted.
- Replays already stored are not re-scrubbed when privacy rules change.
- The timeline offsets are relative to `replay_start_timestamp`; the player's clock starts at the first rrweb event
  (usually a few tens of milliseconds later).
