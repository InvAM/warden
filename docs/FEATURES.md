# Building a Warden feature (rules shared by every feature branch)

Several features are built in parallel, each on its own git branch/worktree, and merged into `main` afterwards.
Follow these rules so the merges stay trivial.

## Read first
- `docs/SPEC.md` — the core contract (models, ingestion, API conventions, roles, brand). Keep its conventions:
  camelCase JSON, `{"detail": "<Spanish message>"}` errors, 401/403/404 semantics (non-members get 404), roles
  `member < admin < owner`, ISO 8601 UTC timestamps, Spanish UI (es-PE), English code/comments.
- `backend/ingest/hooks.py` — ingestion extension points (item handlers, inbound filters, enrichers, event-stored hooks).
- `frontend/src/features.tsx` — frontend registry (org/project routes, sidebar entries, issue actions/panels, event sections).

## Ownership (avoid touching what another feature owns)
| Area | Owner |
| --- | --- |
| `backend/issues/` models + migrations | issues-workflow |
| `backend/orgs/` models + migrations | access |
| `backend/alerts/` models + migrations | alerting |
| new apps | the feature that creates them |

If you need a field on a model you do not own, prefer a new model in your own app with a FK/OneToOne to it.
Never edit an existing migration; add new ones only in apps you own.

## Backend conventions
- New Django app per feature (e.g. `backend/monitors/`), registered in `INSTALLED_APPS` (one line) and its URLs included
  from `warden/api_urls.py` (one line). Register ingestion hooks in `AppConfig.ready()`.
- Reuse helpers from `warden/api.py` (`get_membership`, `get_project`, `iso`, `no_content`, pagination, `Conflict`, ...)
  and the role checks; look at `orgs/views.py` and `issues/views.py` for the style.
- Background/periodic work: `warden.periodic.register_periodic(name, fn, every_seconds)` from `AppConfig.ready()`;
  the `warden_worker` loop runs due jobs every 5 s (`--once` runs all). Use it also for your own data retention.
- Personal data: every item handler that stores a JSON payload calls
  `ingest.hooks.run_payload_scrubbers(ctx, item.type, payload)` before saving it (it raises `DropEvent` when a
  scrubber fails; let it propagate, the core skips the item). Never store raw payloads that bypass it.
- Every model holding project data with a timestamp is registered with
  `warden.retention.register_project_data(name, Model, time_field, project_field)` from `AppConfig.ready()`, so
  per-project retention and purge-by-date cover it.
- Notifications: reuse the outbox (`alerts.models.Notification`) and senders where possible.
- Tests with pytest-django in `backend/tests/test_<feature>_*.py`; reuse fixtures from `tests/conftest.py` (do not rename
  existing fixtures; add new ones in your own test modules or a `conftest` section clearly marked with your feature name).
- Full suite must pass: `.venv/Scripts/python -m pytest -q`; lint: `.venv/Scripts/ruff check . && .venv/Scripts/ruff format .`;
  `DEBUG=true .venv/Scripts/python manage.py makemigrations --check`.
- Pin any new dependency exactly in `requirements.txt` (runtime) or `requirements-dev.txt` (tests). Production is
  Debian 13 / Python 3.13 x86_64: dependencies need wheels or pure Python. Mention any system package needed.

## Frontend conventions
- Put everything in `frontend/src/features/<feature>/` (pages, components, `api.ts` with typed calls using
  `request` from `../../api`). Register it in `frontend/src/features.tsx` (one import + one entry in `FEATURES`).
- Only touch shared files (`api.ts`, `App.tsx`, `AppShell.tsx`, `IssueDetail.tsx`, `Issues.tsx`, `ProjectSettings.tsx`,
  `OrgSettings.tsx`, `styles/index.css`) when unavoidable, with small additive edits. Feature CSS goes in
  `frontend/src/features/<feature>/<feature>.css` imported by the feature.
- Reuse existing components (`components/`, `lib/`), brand tokens (CSS variables) and the look of existing pages.
- `npm run typecheck` and `npm run build` must pass. If you add a mock for screenshots, keep it under `src/mock/`
  and behind `VITE_MOCK`.

## Docs
- Document your feature (API endpoints with JSON shapes, models, SDK/CLI compatibility, config, limitations) in
  `docs/features/<feature>.md`. Do not edit `docs/SPEC.md`.
- Add a short Spanish section for users to the root `README.md` only under a heading named after your feature.

## Finish
- Commit your work on your branch (several commits are fine) with messages ending in
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Do not push, do not merge, do not touch other worktrees.
- Report: what was built, endpoints, migrations, new dependencies/system packages, test counts, deviations, limitations.
