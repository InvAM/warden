# Releases, sentry-cli and symbolication

Backend apps `backend/apitokens/`, `backend/releases/`, `backend/sentryapi/` and `backend/symbols/`; frontend module
`frontend/src/features/releases/` (routes `/:org/:project/releases`, `/:org/:project/releases/:version`,
`/:org/:project/debug-files`, `/:org/settings/tokens`; sidebar entry "Releases").

What it gives a team:

- **Releases** with new issues, regressions, events, first/last event, commits, authors, deploys per environment and
  artifacts; **suspect commits** on the issue page and **"Resolver en el próximo release"**.
- A **Sentry-compatible `/api/0/`** subset with Bearer tokens, so the official `sentry-cli` (2.x and 3.x) and the bundler
  plugins work against Warden by changing `SENTRY_URL`.
- **Symbolication at ingestion**: JavaScript source maps (debug IDs or release + URL), ProGuard (Java/Android) and native
  (ELF / Mach-O / Breakpad) frames are rewritten before grouping.

## API tokens (`apitokens`)

| Kind | Format | Scopes | Who |
| --- | --- | --- | --- |
| Personal (`UserApiToken`) | `sntryu_` + 64 hex | chosen: `org:read`, `org:write`, `project:read`, `project:write`, `project:releases`, `event:read`, `event:write`, `member:read` (default `org:read project:read project:releases event:read`) | any user, acts as that user in every org where they are a member, limited to the projects they can see (teams / open membership) |
| Organization (`OrgAuthToken`) | `sntrys_<base64 {"iat","url","org","region_url"}>_<base64 32 random bytes>` | `org:ci` (= `org:read project:read project:releases`) | admins; sees every project of its org; sentry-cli reads the URL and org from the token |

- The raw token is returned **once** (creation response `token`); only `sha256(token)` and the last 4 characters are
  stored. `lastUsedAt` is updated at most once a minute. Personal tokens may expire (`expiresInDays`).
- Creating/revoking is audit-logged (`access.audit.log`): `auth_token.create` / `auth_token.revoke` in the token's org,
  `api_token.create` / `api_token.revoke` in every org of the owner. Only name, id and scopes are logged.
- CLI bootstrap: `python manage.py warden_token --org <slug> --name CI` or
  `--user <email> --name cli --scopes org:read,project:releases`.

Web API (session auth):

| Method | Path | Notes |
| --- | --- | --- |
| GET/POST | `/api/me/api-tokens` | `{"name", "scopes"?, "expiresInDays"?}` → `{id, name, scopes, tokenLastChars, createdAt, lastUsedAt, expiresAt, token}`; list → `{tokens: [...], availableScopes}` |
| DELETE | `/api/me/api-tokens/<id>` | own tokens only (404 otherwise) |
| GET/POST | `/api/orgs/<org>/auth-tokens` | admin+; `{"name"}` → `{..., createdBy, token}` |
| DELETE | `/api/orgs/<org>/auth-tokens/<id>` | admin+ |

## Models

`releases` (migrations `0001_initial`, `0002_release_regressions`):

- `Release(organization, version, ref, url, status open|archived, date_created, date_started, date_released, created_by)`,
  unique `(organization, version)`; versions follow Sentry's rules (no `/`, newlines, tabs; not `.`, `..`, `latest`).
- `ReleaseProject(release, project, created_at)`.
- `Deploy(release, environment, name, url, date_started, date_finished)`.
- `Repository(organization, name, url, provider)`, `Commit(organization, repository, key, message, author_*,
  date_added)`, `CommitFileChange(commit, filename, type A|M|D)`, `ReleaseCommit(release, commit, order)` (0 = newest),
  `ReleaseHeadCommit(release, repository, commit, previous_commit)` (`refs`).
- `ResolveInNextRelease(issue 1:1, project, current_release, created_by, created_at, resolved_in, resolved_at)`.
- `ReleaseRegression(project, issue, release, event_id, created_at)`: written by the event-stored hook when an issue
  goes resolved → unresolved with an event of `release`.

`symbols` (migration `0001_initial`): `FileChunk`, `StoredFile` (content-addressed blobs), `ArtifactBundle` +
`ArtifactBundleEntry` (url, type, debug id), `ReleaseFile` (legacy per-release files), `DebugFile` (ELF, Mach-O,
Breakpad, ProGuard; `data.releases` for ProGuard associations).

`apitokens` (migration `0001_initial`): `UserApiToken`, `OrgAuthToken`.

Ingestion integration:

- `register_event_stored`: events with a `release` create the `Release` and link the project (like Sentry), and record
  regressions. Releases created this way have no commits until CI sends them.
- `register_event_enricher`: `symbols.processing.enrich_event` (see below). It runs after the privacy scrubbers and
  only reads/writes stack frames, `debug_meta` and `processing_errors`. Nothing from an ingested payload is stored
  outside the event itself, so no extra `run_payload_scrubbers` call is needed.
- `register_project_data("releases.regressions", ReleaseRegression, "created_at")` for per-project retention/purges;
  the periodic job `releases.cleanup_regressions` deletes rows older than `EVENT_RETENTION_DAYS`. Releases, commits,
  deploys and artifacts are release metadata and are not subject to event retention.
- Periodic jobs: `symbols.cleanup_chunks` (hourly, chunks older than 24 h), `symbols.cleanup_files` (daily, blobs no
  bundle/release file/debug file references).

## Releases web API (session auth)

All endpoints respect project visibility: a member of an org with `open_membership` off only sees releases linked to
projects of their teams, and stats only count those projects. `?project=<slug>` restricts everything to one project.

| Method | Path | Response |
| --- | --- | --- |
| GET | `/api/orgs/<org>/releases?project=&query=&page=&limit=` | `{results: [ReleaseSummary], total, page, pages}` |
| GET | `/api/orgs/<org>/releases/<version>?project=` | `ReleaseSummary` + `dateStarted`, `createdBy`, `headCommits: [{repository, commit, previousCommit}]` |
| DELETE | `/api/orgs/<org>/releases/<version>` | admin+, 204 |
| GET | `/api/orgs/<org>/releases/<version>/commits?page=` | `{results: [Commit + files: [{filename, type}]], total, page, pages}` |
| GET | `/api/orgs/<org>/releases/<version>/deploys` | `[Deploy]` (newest first, max 200) |
| GET | `/api/orgs/<org>/releases/<version>/artifacts` | `{bundles: [Bundle + files], releaseFiles: [{id, name, dist, size, sha1, dateCreated}]}` |
| GET | `/api/orgs/<org>/releases/<version>/issues?project=&kind=new\|regressed` | `[{id, shortId, title, culprit, level, status, count, firstSeen, lastSeen, firstRelease, regressedAt, project}]` (max 100) |
| GET | `/api/orgs/<org>/projects/<p>/issues/<id>/suspect-commits` | `{releases: [...], commits: [Commit + release, score, files: [{filename, type, functions}]]}` |
| GET/POST/DELETE | `/api/orgs/<org>/projects/<p>/issues/<id>/resolve-in-next-release` | `{pending, currentRelease, createdAt, createdBy, resolvedIn, resolvedAt}` |
| GET | `/api/orgs/<org>/projects/<p>/artifact-bundles[/<id>]` | paginated bundles; DELETE (admin+) |
| GET | `/api/orgs/<org>/projects/<p>/debug-files?query=&kind=&page=` | paginated `{id, debugId, codeId, objectName, cpuName, kind, features, size, sha1, dateCreated, releases}`; DELETE `/<id>` (admin+) |
| GET | `/api/orgs/<org>/projects/<p>/events/<eventId>/symbolication` | raw vs symbolicated frames, per-frame `{symbolicated, sourcemap, resolvedWith, image}`, images, `errors` |

```json
// ReleaseSummary
{
  "version": "agent@1.4.0", "status": "open", "ref": null, "url": null,
  "dateCreated": "2026-10-20T15:00:00Z", "dateReleased": "2026-10-20T15:05:00Z",
  "projects": [{"slug": "agent", "name": "Agent", "platform": "python"}],
  "newIssues": 2, "regressions": 1, "eventCount": 37,
  "firstEvent": "2026-10-20T15:06:10Z", "lastEvent": "2026-10-20T17:40:02Z",
  "commitCount": 5, "lastCommit": {"id": "<sha>", "shortId": "c64b8d1", "message": "...", "authorName": "Ana",
  "authorEmail": "ana@pattern.pe", "timestamp": "...", "repository": "pattern/agent"},
  "authors": [{"name": "Ana", "email": "ana@pattern.pe"}],
  "deployCount": 2, "lastDeploys": [{"id": 3, "environment": "production", "name": null, "url": null,
  "dateStarted": null, "dateFinished": "2026-10-20T15:07:00Z"}],
  "artifactCount": 0
}
```

Definitions: **new issues** = issues of the counted projects whose `first_release` is the version; **regressions** =
distinct issues with a `ReleaseRegression` for the version; **first/last event** and **events** = events with
`release = version` (bounded by event retention).

**Suspect commits**: for the issue's latest event, in-app frame paths are normalized (scheme/host, `webpack://ns/`,
`~/`, `./`, leading `..` removed) and matched by trailing path components (a bare basename only counts when one side has
no directories) against the files changed by the commits of the issue's first release, or, when that release has no
commits, of the 3 newest releases with commits created before the issue was first seen. Up to 5 commits, best score
first, with the functions of the matching frames.

**Resolve in next release**: queues the issue; the first release linked to the project after the request (a different
version than the one current at that time) resolves it through `issues.workflow.set_status` (activity log included).

## Sentry-compatible API `/api/0/` (Bearer tokens)

`Authorization: Bearer <token>`; JSON like Sentry's (camelCase), errors `{"detail": "<Spanish message>"}`, 401 without
or with an invalid/expired token, 403 missing scope or role, 404 for orgs/projects the token cannot see. Lists paginate
with Sentry's `Link` cursor header (`?cursor=0:<offset>:0`, `per_page` ≤ 100). Unimplemented Sentry endpoints answer
`501`, unknown paths `404`, both with a `detail` naming `/api/0/<path>/`.

| Method | Path | Used by |
| --- | --- | --- |
| GET | `/api/0/` | `sentry-cli info` (user/auth info) |
| GET | `/api/0/organizations/`, `/api/0/organizations/<org>/`, `/api/0/organizations/<org>/projects/` | `organizations list`, `projects list` |
| GET | `/api/0/projects/<org>/<project>/` | project lookups |
| GET | `/api/0/organizations/<org>/repos/` | `repos list`, `set-commits --auto` (always `[]`: no VCS integrations, so the CLI sends local git commits) |
| GET/POST | `/api/0/organizations/<org>/releases/` (also `/api/0/projects/<org>/<project>/releases/`) | `releases list/new` (`{version, projects, ref?, url?, dateReleased?, commits?, refs?}`; 201 new, 208 existing) |
| GET/PUT/DELETE | `/api/0/organizations/<org>/releases/<version>/` (and project variant) | `releases info/finalize/archive/restore/set-commits/delete` (`dateReleased`, `status`, `commits`, `refs`, `projects`) |
| GET | `.../releases/<version>/commits/`, `.../previous-with-commits/` | `set-commits` (commits since the previous release) |
| GET/POST | `.../releases/<version>/deploys/` | `deploys new/list`, `releases deploys <v> new/list` (`{environment, name?, url?, dateStarted?, dateFinished?, projects?}`) |
| GET/POST | `/api/0/organizations/<org>/chunk-upload/` | upload options (`chunkSize` 8 MiB, `maxRequestSize` 16 MiB, `maxFileSize` 2 GiB, `hashAlgorithm` sha1, `compression` gzip, `accept` …) and chunk upload (`file` / `file_gzip`) |
| POST | `/api/0/organizations/<org>/artifactbundle/assemble/` | `sourcemaps upload` (debug-ID bundles, optional release/dist) |
| POST | `.../releases/<version>/assemble/` | legacy release bundles (`sourcemaps upload --release` on servers without artifact bundles) |
| GET/POST/DELETE | `.../releases/<version>/files/[<id>/]` | `releases files upload/list/delete` (2.x) |
| POST | `/api/0/projects/<org>/<project>/files/difs/assemble/` | `debug-files upload`, `upload-proguard` |
| GET/POST/DELETE | `/api/0/projects/<org>/<project>/files/dsyms/[unknown/]` | `debug-files check/upload` (legacy multipart) |
| POST | `/api/0/projects/<org>/<project>/files/proguard-artifact-releases/` | `upload-proguard --app-id/--version` |
| GET/PUT | `/api/0/projects/<org>/<project>/issues/` | `issues list`, `issues resolve/unresolve/mute` (`event:write`) |
| GET | `/api/0/projects/<org>/<project>/events/` | `events list` (`event:read`) |
| GET | `/api/0/projects/<org>/<project>/ai/{usage,overview,runs,runs/<id>}/` | Warden extension: AI usage for dashboards (personal token, `project:read`; see `performance.md`) |

Release writes need `project:releases`; deleting a release with a personal token needs admin (org tokens may).

### Verified with the real sentry-cli

`backend/scripts/check_sentry_cli.sh` runs the real binaries — `@sentry/cli` **2.58.6** and **3.8.0**, pinned exactly in
`backend/scripts/sentry-cli/package.json` + `package-lock.json` (dev only, never shipped; installed with
`npm ci --ignore-scripts`, the binary comes from the npm optional platform package, so nothing is downloaded from
Sentry's CDN; `SENTRY_DISABLE_UPDATE_CHECK=true`) — against `manage.py runserver 127.0.0.1:8012` with a throw-away
SQLite database, and checks the results server-side. Last run: **87/87 PASS**.

```bash
cd backend && bash scripts/check_sentry_cli.sh          # both versions; CLI_VERSIONS="3.8.0" for one
```

Covered: `info`, `organizations list`, `projects list`, `repos list`, `releases new` (also `-p`), `releases list`,
`releases info`, `releases propose-version`, `releases set-commits --local | --auto | --commit repo@HEAD` (commits with
file changes stored), `releases finalize`, `deploys new/list`, `releases deploys <v> new/list`, `releases
archive/restore/delete`, `sourcemaps inject`, `sourcemaps upload` (debug IDs; `--release --url-prefix`; `--dist`),
`releases files upload / upload-sourcemaps / list` (2.x), `debug-files upload` (ELF + Mach-O), `upload-proguard`,
`issues list`, `issues resolve --all`, `events list`, with org and personal tokens. Events are then POSTed to the live
envelope endpoint: a minified JS event comes back symbolicated, and a Python SDK event is counted as a new issue of
its release.

## Symbolication (`symbols.processing`)

- **JavaScript** (`platform` javascript/node or frames with `.js`/`.mjs`/`.cjs` URLs): the source map is found by
  **debug ID** (`debug_meta.images[type=sourcemap]`, uploaded by `sourcemaps upload` after `sourcemaps inject`), else by
  **release + dist + URL** (`~/path` matching, artifact bundles then legacy release files), else a `sourceMappingURL`
  in the uploaded minified file (also inline `data:` maps). Index maps and `sourcesContent` are supported (pure Python
  VLQ decoder). Frames get the original `filename`/`abs_path`/`lineno`/`colno`/`function` and 5 lines of context; the
  originals stay in `exception.values[].raw_stacktrace`; each frame has `data.symbolicated`, `data.sourcemap`,
  `data.resolved_with` (`debug-id` | `release`). Problems go to `event.data.processing_errors`
  (`js_missing_source_map`, `js_invalid_source_map`, `js_invalid_source_mapping`, `js_no_source`,
`proguard_missing_mapping`, `native_missing_dsym`) and never fail ingestion. Warden never fetches source maps from the
  internet.
- **ProGuard**: mapping files uploaded by `upload-proguard` (debug ID = UUID) and referenced by
  `debug_meta.images[type=proguard]`; class/method deobfuscation with line ranges.
- **Native**: ELF (`.symtab`/DWARF line tables via `pyelftools`), Mach-O and Breakpad `.sym` files matched by debug ID /
  code ID; function names and file/line where available. Kept as-is, not expanded.
- Parsed maps/tables are cached in-process (small LRU caches); grouping uses the symbolicated frames, so minified and
  original builds group together.

## Files storage

Blobs (chunks, bundles, release files, debug files) are content-addressed (sha1) per organization in a Django storage:
`FileSystemStorage` under `WARDEN_FILES_DIR` (default `backend/media/warden-files`), or the `"warden-files"` alias of
`settings.STORAGES` if defined (e.g. S3 via django-storages). On the QA host make sure the directory is writable by the
service user and backed up with the database.

## Frontend

- **Releases** list (search, new issues, regressions, events, last deploy per environment, commits, artifacts) and
  detail (summary with first/last event and deploys; tabs Commits, Issues nuevos, Regresiones, Deploys, Artefactos;
  `RELEASE_SECTIONS` lets other features add sections, e.g. release health).
- **Archivos de depuración** per project (debug files and artifact bundles).
- **Tokens de API** (`/:org/settings/tokens`): personal and organization tokens, shown once with copy button.
- Issue page: "Resolver en el próximo release" action and "Commits sospechosos" panel; event page: symbolication
  section (raw vs symbolicated frames, which map/debug file was used, processing errors).

## Dependencies

- Runtime: `pyelftools==0.33` (pure Python, ELF/DWARF). No system packages.
- Dev only: `@sentry/cli` 2.58.6 / 3.8.0 in `backend/scripts/sentry-cli` (not part of the frontend build); Node is only
  needed to run the check script and to regenerate `tests/fixtures/sourcemaps` (`generate.mjs`).

## Limitations

- No VCS integrations: `repos` is always empty and `set-commits --auto` relies on the CLI's local git fallback (needs
  the git history in the CI checkout, e.g. `fetch-depth: 0`). Commits are not fetched from GitHub.
- No release health (sessions, crash-free rates, adoption): `/releases/<v>/health|sessions` answer `501`.
- Regressions are recorded from this feature on; regressions that happened before are not backfilled.
- Answer `501`: org `monitors`, `code-mappings`, `events`, `integrations`, `preprodartifacts` (`build upload`),
  project `user-feedback`. Other unknown `/api/0/` paths answer `404`. Not covered by symbolication: .NET PDB/PPDB,
  WASM, Windows PE/PDB, inline frames, `il2cpp` line mappings, Dart symbol maps. Native support is limited to what the
  fixtures cover (ELF, Mach-O, Breakpad); it is kept as-is and not being expanded.
- Symbolication runs synchronously in the ingest request; very large source maps (tens of MB) slow that request.
- Personal tokens are not bound to SSO sessions (`require_sso` applies to the web session, as in Sentry).
