# Trazabilidad, mejoras sugeridas y mapas de calor

Three additions that share one goal: understand a scenario (with or without an error) without jumping between screens.

## 1. Trazabilidad (`/:org/:project/trazabilidad`)

One page for everything that ran: normal operations, AI agents and errors.

- **Left**: the feed (`GET …/performance/activity`): transactions and errors that have no stored transaction, newest
  first, each with a plain status (Correcto / Con error) and kind (Proceso / IA / Error). Search by name, filter by
  status, kind and period; cursor pagination (`before=<iso>`, `next` in the response).
  An operation is "con error" when its transaction failed, an AI run inside it failed, or an error event is linked to
  its trace.
- **Right**: the whole scenario of the selected item, from one request
  (`GET …/performance/activity/operations/{eventId}` or `…/activity/errors/{eventId}`):
  `{focus, traceId, trace, runs[], errors[] (full event detail + suggestions + spanId), logs[] (≤ 300, by trace id),
  replays[] (≤ 5, sessions whose `trace_ids` include the trace)}`.
- Sections of the same page, never another route or a modal: **Resumen** (what happened in sentences, the error and its
  suggested improvements, or the step that failed), **Pasos** (the same tree + replay as the AI run page, for any trace;
  the selected step opens beside the tree), **Errores** (stack trace, improvements, breadcrumbs, tags), **IA** (agent
  runs with opinions and team review), **Logs** (each line links to its step), **Grabación** (the session replay with
  the errors marked).
- State lives in the URL (`sel`, `ver`, `paso`, `error`, filters), so links are shareable and the browser's back button
  walks through what was looked at. On narrow screens list and detail take turns in the same page.
- `features/trace/traceRun.ts` converts any trace into the run shape, so `runTree.ts`, `RunDiagram` and `RunPlayer`
  serve AI and non-AI operations alike.

## 2. Mejoras sugeridas (code quality per error)

`issues/quality.py`: deterministic rules, no AI, no network. Returned as `suggestions` in every event detail (issue
page section "Mejoras sugeridas", and inside Trazabilidad).

| Rule | Seen in | Threshold |
| --- | --- | --- |
| `exception_hint` | exception type / message (null access, missing key, timeouts, bad JSON, recursion, …) | — |
| `long_file` | failing line number of an in-app frame (lower bound, "estimado") | > 500 lines |
| `long_line` | the failing line | > 120 chars |
| `swallowed_error` | `except: pass`, `catch {}` in the visible context lines | — |
| `todo` | TODO / FIXME / HACK next to the failure | — |
| `recursion` / `deep_stack` | same function ≥ 5 times / ≥ 25 in-app frames | — |
| `minified` | compressed JavaScript frame → upload source maps | — |
| `no_release` | event without `release` | — |

With a GitHub repository linked and a code mapping, `GET …/projects/{p}/code-quality?eventId=` reads the real file
(`GitHubClient.get_file`, up to 3 files per event, cached 30 min) and adds measured rules (`source: "repo"`):
exact `long_file`, `long_function` (> 60 lines, Python by indentation, brace languages by braces) and `deep_nesting`
(> 4 levels at the failing line). A measured rule replaces the estimate for the same file. Without a mapping the UI
says how to enable it. Thresholds are constants at the top of `issues/quality.py`.

## 3. Mapas de calor (`/:org/:project/heatmaps`)

Hotjar-style heatmaps built on Warden's own session replays (Hotjar has no API to export heatmaps or recordings, so
nothing is sent to or read from Hotjar).

- At ingestion each recording segment is reduced to points (`replays/heatmap.py`, model `ReplayInteraction`): clicks
  (viewport x, page y = click y + scroll position) and the deepest scroll per replay and page. Coordinates only.
  Pages are URL paths with ids folded (`/pedidos/8123` → `/pedidos/:id`). Extraction can never fail the recording.
- `GET …/replays/heatmap/pages?device=&days=` (pages by clicks) and `GET …/replays/heatmap?path=&device=&days=`
  (`points [[x 0..1, y px]]` ≤ 8000, `scroll [{y, pct}]`, `viewport`, `sample {replayId, epochMs}`). Devices by
  viewport width: mobile < 768, tablet < 1100, desktop.
- The page is rebuilt from the sample session with rrweb (masked like every replay), stretched to full height, and the
  heat is drawn on a canvas above it. Modes: clicks, scroll (share of sessions reaching each depth, fold line).
- Points are deleted with their replay. `manage.py warden_heatmap_backfill` rebuilds them for replays stored earlier.
- **Recording every scenario, error or not**: enable replays in the project and set
  `replaysSessionSampleRate: 1.0` (all sessions) next to `replaysOnErrorSampleRate: 1.0`; for traces,
  `tracesSampleRate: 1.0`. Storage grows accordingly (≈ 10 KB per recorded minute, ≈ 60 bytes per click).

Migrations: `replays/0002_heatmaps`. Tests: `tests/test_explore.py`, `tests/test_replays_heatmap.py`.

## 4. IA inside Trazabilidad (the IA page is gone)

The project menu no longer has an "IA" entry: the same data lives in Trazabilidad.

- `…/trazabilidad?tipo=ai` with nothing selected shows the **Panorama de IA** on the right: the tiles (runs, failed,
  model calls, tools, tokens, positive opinions), tokens over time by model / tool / agent, and the tables of models,
  tools and agents. It is `AiPage` rendered with `embedded` (its "Ejecuciones" tab is the list on the left) for the
  period chosen in the list. Admins keep "Crear alerta de IA" there.
- Each AI item of the list carries `ai: {runId, agents, models, llmCalls, toolCalls, totalTokens, negative}` and shows
  agent, tokens and calls; the chip "Con opinión negativa" sends `feedback=negative`.
- The "IA" section of a scenario shows, per agent run, everything the old run page did: status, models, calls, tools,
  input / cached / output tokens, environment, release, tags, every model call (duration, tokens, time to first token,
  how it ended) with a jump to its step, and the opinions (app scores and team review).
- Old links keep working: `/:org/:project/ai` redirects to `trazabilidad?tipo=ai`, `/:org/:project/ai/runs/{id}` to the
  operation of that run with the IA section open. The `…/performance/ai/*` API is unchanged.

The story ("Qué pasó") now names things for non-AI steps too: the service called (host of the URL), the table read or
written (from the SQL verb), the function executed, the task queued, the file read. Cache reads are left out unless
they fail (`features/performance/runTree.ts`).

## 5. Heatmaps: what was added to cover the essentials of a heatmap product

Hotjar has no API to export heatmaps or recordings, so its essentials are implemented on Warden's own replays:

| What | How |
|------|-----|
| Click map | as before |
| Move map ("Movimiento") | rrweb `source` 1 (mouse move) and 6 (touch move), one position kept every 200 ms, at most 400 per segment → `kind="move"` |
| Scroll map | as before |
| Rage clicks | ≥ 3 clicks within 1 s and 30 px of the first, same page → one `kind="rage"` point; red rings on the click map, counts per page and per session |
| Most clicked elements | each click takes the selector of the SDK's `ui.click` / `ui.tap` breadcrumb closest in time (≤ 600 ms) → `ReplayInteraction.target`; `elements: {target, clicks, sessions, pct}[]` (top 12) |
| Sessions to watch | `recordings: {replayId, startedAt, durationMs, clicks, rage, scrollDepth, errorCount}[]` (top 20, most frustrated first), each a link to its replay |
| Device split | as before (viewport width) |

`GET …/replays/heatmap` adds `moves`, `rage`, `elements`, `recordings`; `…/heatmap/pages` adds `rage` per page.
Migration `replays/0003_heat_targets` (`target`). Replays stored earlier: `manage.py warden_heatmap_backfill`.
Not covered: surveys / feedback widgets (Warden has user feedback), funnels, and "dead click" detection beyond what
the SDK already reports in the replay timeline (`ui.slowClickDetected`).

## 6. Demo data: `manage.py warden_demo_procesos`

Local only (DEBUG). Needs the demo projects of `warden_demo_full`. Sends through the real envelope endpoint:

- nine named processes (`consultar_stock`, `POST /api/checkout`, `generar_factura`, `sincronizar_inventario`,
  `importar_catalogo`, `enviar_recordatorios_carrito`, `conciliar_pagos`, `GET /api/pedidos/:id`,
  `POST /api/asistente/mensaje` with an agent inside), each with a believable tree of steps, run many times, some
  failing at a specific step with its error (stack trace tied to the span), log lines per step and breadcrumbs;
- `/pedidos/:id` page loads in `web` that call the API in `tienda` (one trace, two projects);
- shop visits as session replays of a small synthetic site (`/`, `/producto/:id`, `/carrito`, `/checkout`) on desktop,
  tablet and phone, with pointer movement, clicks (with their selectors), scroll and rage clicks; the ones that end in
  a checkout carry its trace id, so the operation shows its "Grabación".

`--quick` (a handful, used by the tests), `--days N`, `--sessions-only` (only the recorded visits, for the checkouts
already stored). Running it again adds more.

## 7. AI conversations (prompts, answers, tool arguments and results)

Stored by default since 2026-11-11 (`PerformanceSettings.store_ai_content`, migration `performance/0003`); before
that every content key was dropped. A project turns it off with `PUT …/performance/settings {storeAiContent: false}`
(admins: the "Guardar conversaciones" checkbox in Trazabilidad › IA).

- What arrives: only what the SDK sends. sentry-python sends prompts and answers when `send_default_pii=True`.
- Keys read (`normalize.AI_CONTENT_KEYS`): `gen_ai.request.messages` / `gen_ai.input.messages` / `gen_ai.prompt` →
  `input`; `gen_ai.response.text` / `gen_ai.output.messages` → `output`; `gen_ai.system_instructions` → `system`;
  `gen_ai.response.tool_calls` → `toolCalls`; `gen_ai.request.available_tools` → `tools`; `gen_ai.tool.input` /
  `gen_ai.tool.output` → `toolInput` / `toolOutput`. JSON strings are decoded.
- Where: `Span.data["_ai"]`, so it follows the span (retention, deletion with its transaction). Caps: 8 000
  characters per text, 60 items per list, 64 KB per span; over that the oldest messages go first and
  `truncated: true` is set.
- Privacy: the payload goes through the project's scrubbers before storage. The key denylist's defaults name the
  prompt keys (from when nothing was stored), so for a project that stores conversations those keys skip the
  denylist (`ingestion._shield_ai_content`); the pattern rules (e-mails, cards, phones, custom rules) and the
  denylist for any other key inside still apply.
- Reading: `GET …/performance/ai/content?trace=&span=` → `{stored, content}`. The trace response never carries
  `_ai`; the page fetches one step at a time (`features/trace/Conversation.tsx`, in the step panel of "Pasos").

## 8. Filter by HTTP method

- Trazabilidad: `GET …/performance/activity?method=POST`. Operations match by their `http.method` tag (set from the
  request or the trace data) or by a name that starts with the method ("POST /api/checkout"); errors without a
  transaction by `request.method`. Items carry `method`. UI: the "Método" select in the filter bar (`?metodo=`).
- Issues: search term `http.method:POST` (alias `method:`; negation `!http.method:GET`), matched on the event's
  `request.method`. UI: "Método HTTP" in the filters popover, which edits that term of the query so it can be saved
  with the search.

