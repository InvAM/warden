# Feature: issue workflow

Assignment, activity log and comments, bookmarks and subscriptions, merge / unmerge, advanced search syntax and
saved searches. Owner of `backend/issues/` models and migrations. Frontend in `frontend/src/features/issues-workflow/`.

## Permissions (Sentry-like)

| Action | member | admin | owner | non-member |
| --- | --- | --- | --- | --- |
| Read activity, hashes, saved searches visible to them | yes | yes | yes | 404 |
| Change status, assign / unassign (to any org member), bookmark, subscribe | yes | yes | yes | 404 |
| Comment; edit **own** comments | yes | yes | yes | 404 |
| Delete own comment | yes | yes | yes | 404 |
| Delete **someone else's** comment | 403 | yes | yes | 404 |
| Merge issues, unmerge hashes | yes | yes | yes | 404 |
| Private saved searches, pinned search, recent searches (own only) | yes | yes | yes | 404 |
| Create / edit / delete **org-wide** saved searches | 403 | yes | yes | 404 |
| Delete an issue (unchanged, core) | 403 | yes | yes | 404 |

Merge / unmerge are open to members as in Sentry (members hold `event:write`/`event:admin` there): both are
reversible (unmerge undoes a merge) and are recorded in the activity log. Nobody can edit another person's comment.
Anonymous requests get 401.

When a membership is deleted (member removed or leaves), the user's assignments in that organization are cleared and
their bookmarks, subscriptions, pinned / recent searches and private saved searches there are deleted
(`issues/signals.py`, `post_delete` on `Membership`). Org-wide saved searches they created stay.

## Data model (migration `issues/0002_workflow`)

- `Issue.assigned_to` → nullable FK to `accounts.User` (`SET_NULL`).
- `Activity(issue, user?, kind, data JSON, created_at, edited_at?)`. Kinds: `first_seen`, `regression`,
  `set_resolved`, `set_unresolved`, `set_ignored`, `assigned`, `unassigned`, `note` (comment, `data.text`),
  `merge`, `unmerge` (on the source issue), `unmerge_from` (on the issue created by an unmerge).
  `user` is null for Warden's own entries (ingestion).
- `IssueBookmark(issue, user)` unique.
- `IssueSubscription(issue, user, active, reason ∈ manual|assigned|commented)` unique. `active=false` remembers an
  explicit unsubscribe so automatic subscriptions (commenting) do not override it; assignment and the explicit
  toggle do re-activate it.
- `GroupHash(project, issue, hash)` unique `(project, hash)`: extra grouping hashes owned by an issue (fingerprints
  of issues merged into it). Invariant: every hash belongs to at most one issue in a project, either as
  `Issue.fingerprint` or as a `GroupHash`.
- `SavedSearch(organization, project? (null = all projects), owner?, visibility ∈ owner|organization, name, query, sort)`.
- `PinnedSearch(user, project, query, sort)` unique `(user, project)`: the user's default view of a project's list.
- `RecentSearch(user, project, query, last_used)`: the 30 most recent kept per user and project.
- `IssueMail(issue?, kind, to[], subject, text, html, status ∈ pending|sent|failed, attempts, last_error, ...)`:
  outbox for workflow emails (see below).

## API

All under `/api/orgs/{org}/projects/{project}`; JSON camelCase, Spanish `{"detail"}` errors as in `docs/SPEC.md`.
`User = {id, email, name, picture}`.

### Issue fields

`IssueSummary` and `IssueDetail` gain:

```
assignedTo: User | null, isBookmarked: bool, isSubscribed: bool, numComments: number
```

(`isBookmarked` / `isSubscribed` are for the current user.)

### Updating issues

- `PATCH /issues/{id}` `{status?, assignedTo?, isBookmarked?, isSubscribed?}` (at least one) → `IssueDetail`.
- `PATCH /issues` `{ids: number[], status?, assignedTo?, isBookmarked?, isSubscribed?}` → `{updated: n}` (bulk).

`assignedTo` is a user id, an email, or `null` to unassign; it must be an org member (else 400
"El usuario no es miembro de la organización."). Assigning records an `assigned` activity, subscribes the assignee
and emails them (unless they assigned themselves). Status changes record `set_*` activities only for issues whose
status actually changes.

### Activity and comments

- `GET /issues/{id}/activity?page=&limit=` (default 100, max 200) → `{results: Activity[], total, page, pages}`, newest first.
  `Activity = {id, kind, user: User|null, data, createdAt, editedAt: string|null}`. `data` by kind:
  `note {text}`, `first_seen|regression {eventId}`, `assigned {assignee: User}`, `unassigned {previous: User|null}`,
  `merge {issues: [{id, shortId, title, fingerprint, count}]}`,
  `unmerge {newIssue: {id, shortId, title}|null, hashes: string[], events}`,
  `unmerge_from {source: {id, shortId, title}, hashes, events}`.
- `POST /issues/{id}/comments {text}` → `201 Activity`. Text is trimmed, `\r\n` normalized, 1–5000 chars. The author is
  auto-subscribed (unless they explicitly unsubscribed); the other active subscribers are emailed.
- `PATCH /issues/{id}/comments/{commentId} {text}` → `Activity` (author only; sets `editedAt`).
- `DELETE /issues/{id}/comments/{commentId}` → 204 (author or admin+).

Comment format (rendered by the frontend as React elements, never as HTML): line breaks, `` `code` ``,
```` ``` ```` blocks, `[text](https://…)` and bare `http(s)` links.

### Merge / unmerge

- `POST /issues/merge {ids: number[] (2–100), primaryId?}` → `{primaryId, shortId, merged}`.
  Default primary: most events (oldest on ties). Events, aliases, comments (`note` activities), bookmarks and
  subscriptions move to the primary; the others are deleted (with their remaining activity) and their fingerprints
  become `GroupHash` aliases of the primary. The primary keeps its status; it adopts an assignee from the merged
  issues when it had none. `times_seen` = sum, `first_seen`/`last_seen` = min/max, releases from the
  earliest / latest issue. A `merge` activity is recorded. 400 when fewer than two issues, issues of another
  project / missing, or `primaryId` not among them.
- `GET /issues/{id}/hashes` → `{results: [{hash, isPrimary, eventCount, lastSeen, latestEventId, title}]}`: the
  issue's fingerprint first, then its aliases, then any other hash found in its events. Events stored without
  `data["hash"]` count under the fingerprint.
- `POST /issues/{id}/unmerge {hashes: string[]}` → `{newIssueId, shortId, moved}`. Events whose `data["hash"]` is
  in `hashes` move to a new issue (next short id; title / culprit / metadata / level from its latest event; counts,
  first/last seen and releases recomputed on both sides; `times_seen` of the source = `max(old - moved, remaining events)`).
  The busiest selected hash becomes the new fingerprint, the rest its aliases. If the source's own fingerprint is
  split out, its busiest remaining alias is promoted. At least one hash must stay (400). When the selected hashes
  have no stored events left (retention), they are only detached (`newIssueId: null`): future events open a new issue.

### Search

`GET /issues?query=` accepts the syntax below; the explicit params `status`, `environment`, `release`, `level`,
`sort` keep working and are ANDed with the query. Invalid syntax → 400 with a Spanish `detail`.

| Syntax | Meaning |
| --- | --- |
| `is:unresolved` / `resolved` / `ignored` | status — **overrides the `status` param** when present |
| `is:assigned` / `is:unassigned` | has / has no assignee |
| `is:bookmarked` / `is:subscribed` | favorited / followed by the current user |
| `assigned:me` / `assigned:none` / `assigned:ana@pattern.pe` | assignee (email case-insensitive) |
| `level:error`, `level:>=warning` (`>`, `>=`, `<`, `<=`; `warn` = `warning`) | issue level, ordered debug < info < warning < error < fatal |
| `environment:prod`, `release:2.0.*` | some event of the issue has that value |
| `user.email:`, `user.id:`, `user.username:`, `user.ip:` | some event's user field |
| `browser:Chrome`, `tenant:acme`, any other `key:value` | some event has that tag (exact, case-sensitive) |
| `firstSeen:-24h`, `age:-7d`, `lastSeen:-1h` | within the last N `s/m/h/d/w` (sign optional) |
| `firstSeen:+30d`, `lastSeen:+7d` | older than N |
| `firstSeen:2026-01-31`, `lastSeen:>=2026-01-31`, `age:<2026-01-31T10:00Z` | dates (UTC when no offset); `=` only for whole days |
| `timesSeen:>10`, `timesSeen:5`, `timesSeen:<=3` | issue event count |
| `message:"connection reset"` | title or culprit contains (same as free text) |
| `!key:value` | negation of any term |
| `key:"value with spaces"` (`\"` and `\\` escapes) | quoted values |
| `*` in values | wildcard (`release:1.*`, `user.email:*@cliente.pe`, `al*ha` in free text) |
| free text | title or culprit contains (case-insensitive); words are joined into one phrase |
| `BACKEND-1A` | short id; **alone** it bypasses every other filter (old behavior); combined it is one more filter |

Semantics: all terms are ANDed. Positive event-level terms (environment, release, user.*, tags, plus the explicit
`environment` / `release` params) must hold on **the same event**; a negated event-level term means *no event of the
issue matches* (`!browser:Chrome` = never seen on Chrome). A token like `TypeError:` with nothing after the colon is
free text (pasted titles work); a known key with no value is an error. Limits: 1000 characters, 30 terms.
The parser lives in `issues/search.py` (`parse_query`, `issue_filter`); tag matching uses a small SQL expression for
PostgreSQL (`jsonb @>` / `jsonb_array_elements`) and SQLite (`json_each`).

### Saved / pinned / recent searches, autocomplete

- `GET /saved-searches` → `SavedSearch[]` visible to the user (own private + org-wide; this project's + all-projects ones).
  `SavedSearch = {id, name, query, sort, visibility: "owner"|"organization", allProjects, owner: User|null, isOwn, canEdit, createdAt}`.
- `POST /saved-searches {name, query, sort?, visibility?, allProjects?}` → 201 (org-wide: admin+, else 403; query validated).
- `PATCH /saved-searches/{id}` (same fields, partial) / `DELETE` → owner for private ones, admin+ for org-wide ones.
  Private searches of other users answer 404.
- `GET /pinned-search` → `{pinned: {query, sort} | null}`; `PUT {query, sort?}`; `DELETE` → 204. The list page applies
  the pinned search when it opens without a `query` param.
- `GET /recent-searches` → `[{query, lastUsed}]` (10 newest); `POST {query}` → 201 (the UI records searches
  submitted with Enter); `DELETE` clears them.
- `GET /search-tags` → `[{key, count, values: string[] (top 10)}]` from the project's 2000 most recent events
  (autocomplete of tag keys / values).

## Ingestion

- `ingest/processing.py` resolves the grouping hash with `issues.merge.find_issue_for_hash`: the issue whose
  `fingerprint` is the hash, else the issue owning a `GroupHash` alias (row-locked, alias re-checked after the lock,
  up to 3 retries). The creation path re-runs the lookup under the project row lock, which merge / unmerge also take.
- The project row lock is now `SELECT … FOR NO KEY UPDATE` (was `FOR UPDATE`): it still serializes issue creation,
  merges and unmerges, but no longer conflicts with the `FOR KEY SHARE` locks taken by foreign-key checks when another
  transaction inserts an event while holding an issue lock. The old mode could deadlock under concurrent ingestion
  (reproduced with `tests/test_concurrency.py` on PostgreSQL).
- `register_event_stored(workflow.on_event_stored)`: outcome `new` → `first_seen` activity; `regression` →
  `regression` activity and an email to the issue's active subscribers (queued, sent by the worker).

## Emails

Plain text + simple HTML, subject `[Warden] {project} · …`, link to `{WARDEN_PUBLIC_URL}/{org}/{project}/issues/{id}`,
one message per recipient, only to active members of the organization, never to the person who acted:

- Assignment → the assignee: "Te asignaron BACKEND-1A: …".
- New comment → active subscribers: "Nuevo comentario en …".
- Regression → active subscribers: "Regresión de …".

Delivery uses Django mail through the `IssueMail` outbox, created in the same transaction as the action. Web actions
(assignment, comments) try to send right after commit (`transaction.on_commit`); failures are logged
(`warden.issues`) and never fail the request. The periodic job `issues.send_mail` (every 30 s in `warden_worker`)
retries pending mails older than 20 s up to 5 attempts and deletes sent / failed ones after 7 days. Regression emails
are only queued (ingestion never waits on SMTP). The alerting outbox (`alerts.Notification`) is untouched.

## Frontend

`frontend/src/features/issues-workflow/` (registered in `features.tsx`):

- Header actions (via `issueActions`): "Asignado a" picker with member search, favorite (star) and follow (bell) toggles.
- Issue page (`IssueDetail.tsx`, small edit): tabs **Actividad** (comment composer, timeline with comments
  editable / deletable, Ctrl+Enter to send) and **Agrupación** (hashes with event counts and sample title; select and
  "Separar en un issue nuevo").
- Issues list (`Issues.tsx`, small edit): search bar with autocomplete of keys and values (statuses, members, levels,
  relative dates, tag keys / values from `search-tags`), syntax help, recent searches, quick chips (Asignados a mí,
  Sin asignar, Favoritos, Siguiendo), "Búsquedas" menu (saved searches, save current, use as default / pinned, clear
  recent); search is submitted with Enter (no debounce, to avoid invalid half-typed queries); assignee column
  (hidden under 600 px); favorite / comment badges; bulk **Asignar**, **Favorito** and **Fusionar** (dialog to pick
  the primary).

## Tests

`backend/tests/test_issues_search.py` (parser + query semantics), `test_issues_workflow.py` (assignment, comments,
activity, bookmarks, subscriptions, emails, permissions matrix, membership removal), `test_issues_merge.py`,
`test_issues_saved_searches.py`, `test_issues_merge_concurrency.py` (PostgreSQL only: merge / unmerge racing
ingestion, checks every event lives in the issue that owns its hash).

## Limitations

- Tag / user / environment search scans the issue's events (`EXISTS` on `(issue, timestamp)` index); there is no
  GIN index on `Event.tags`. Fine for a self-hosted volume; very large projects may want one (PostgreSQL only).
- Environment terms inside `query` filter issues but do not narrow counts / series the way the `environment` param does.
- No teams (`assigned:#team`), no `has:` / `firstRelease:` keys, no OR / parentheses.
- Merging deletes the secondary issues' non-comment activity; unmerge cannot restore the original issues' ids,
  comments or assignees (it creates a new issue).
- Saved searches are per project or org-wide; there is no per-user ordering / starring of saved searches.
- Workflow emails are not configurable per user beyond subscribing / unsubscribing per issue.
