# Integrations: GitHub and Jira Cloud

App: `backend/integrations/` · Frontend: `frontend/src/features/integrations/`

Per organization: **admins/owners** connect and configure; **every member** uses the integrations (create or link
external issues, see their status, open stack frames in GitHub).

## Credentials and encryption

Tokens are stored only encrypted (`Integration.secret_encrypted`, `webhook_secret_encrypted`) with
[Fernet](https://cryptography.io/en/latest/fernet/) (AES-128-CBC + HMAC-SHA256, `cryptography==50.0.2`). They are
never returned by the API, shown in the Django admin or logged.

Key material:

| Var | Default | Notes |
| --- | --- | --- |
| `WARDEN_ENCRYPTION_KEY` | empty → key derived from `DJANGO_SECRET_KEY` (SHA-256) | a Fernet key (`Fernet.generate_key()`) or any passphrase |
| `WARDEN_ENCRYPTION_KEY_PREVIOUS` | empty | comma list of old keys/passphrases still accepted for decryption |

Values encrypted with the `DJANGO_SECRET_KEY`-derived key keep decrypting after a dedicated key is configured.

**Rotation:** set the new key in `WARDEN_ENCRYPTION_KEY`, put the old one (or the old `DJANGO_SECRET_KEY`) in
`WARDEN_ENCRYPTION_KEY_PREVIOUS`, restart, run `python manage.py warden_rotate_secrets` (re-encrypts every
credential with the new key; exits non-zero listing the ones it cannot decrypt) and then remove the previous key.
If `DJANGO_SECRET_KEY` changes without either step, connected integrations must be reconnected.

## Outbound HTTP

All calls use `requests` with `timeout=(5, 15)` and no redirects. Upstream failures map to: 400 (provider
validation, invalid reference, 404 "not found or no access"), 502 (network, timeouts, 5xx, 401/403 during use).
401/403/network failures mark the integration `status="error"` with `lastError`, shown in the settings page; the
next successful call clears it. Jira site URLs must be `https://*.atlassian.net` (or `*.jira.com`) — this also
prevents SSRF; set `WARDEN_JIRA_ALLOW_ANY_HOST=true` to allow other HTTPS hosts. GitHub uses `api.github.com`.

## Models

- `Integration`: `organization`, `provider` ∈ `github | jira` (unique per org), `name`, `config` (non-secret:
  GitHub `{login, auth: "pat"|"app", accountType}`, Jira `{siteUrl, email, accountName}`), encrypted secrets,
  `webhook_id` (public UUID for the webhook URL), `status`, `last_error`, `created_by`, timestamps.
- `Repository`: `organization`, `integration`, `full_name` (`owner/name`), `external_id`, `url`, `default_branch`,
  `private`, `projects` (M2M to `orgs.Project` — "repos linked to the project").
- `CodeMapping`: `project`, `repository`, `stack_root`, `source_root`, `branch` (unique per project+repo+stack root).
- `ExternalIssue`: `issue` (Warden), `integration` (nullable, `SET_NULL`: links survive a disconnect), `provider`,
  `key` (`owner/repo#12` / `OPS-12`), `external_id`, `repo`, `title`, `url`, `status`, `closed`,
  `status_checked_at`, `created_by`.

## Web API (session auth, camelCase)

Organization (`/api/orgs/{org}`):

- `GET /integrations` → `Integration[]` = `{id, provider, name, status, lastError, createdAt, updatedAt, createdBy,
  config, webhookUrl?, hasWebhookSecret?}` (webhook fields for admins only).
- `POST /integrations/github {token, auth?: "pat"}` (admin+) → validates with `GET /user`, creates or updates;
  201/200. The first connection also returns `webhookSecret` (once).
- `POST /integrations/jira {siteUrl, email, apiToken}` (admin+) → validates with `GET /rest/api/3/myself`.
- `DELETE /integrations/{id}` (admin+) → 204 (deletes repositories and code mappings; external links stay, marked
  `connected: false`).
- `POST /integrations/{id}/webhook-secret` (admin+, GitHub) → `{webhookUrl, webhookSecret}`.
- `GET /integrations/github/repos?query=` (admin+) → repos the token can see (up to 500) with `added`.
- `GET /repositories` → `Repository[]` = `{id, provider, fullName, url, defaultBranch, private, projects: slug[], createdAt}`;
  `POST /repositories {fullName}` (admin+, validated against GitHub; 409 if already added);
  `DELETE /repositories/{id}` (admin+); `GET /repositories/{id}/meta` → `{labels: string[], assignees: string[]}`.
- `GET /integrations/jira/projects` → `{id, key, name}[]`; `GET /integrations/jira/projects/{key}/issue-types` →
  `{id, name, subtask}[]` (sub-tasks excluded).

Project (`/api/orgs/{org}/projects/{project}`):

- `GET /repositories`; `POST /repositories {repositoryId}` (admin+); `DELETE /repositories/{id}` (admin+, also
  deletes the project's mappings for that repo).
- `GET /code-mappings` → `{id, repository: {id, fullName}, stackRoot, sourceRoot, branch, createdAt}[]`;
  `POST /code-mappings {repositoryId, stackRoot, sourceRoot, branch}` (admin+; empty branch = repo default; links the
  repo to the project); `PUT/DELETE /code-mappings/{id}` (admin+).
- `POST /code-mappings/resolve {frames: [{filename, absPath, lineno, inApp}]}` (member+, ≤ 500 frames) →
  `{links: ({url, provider, repository, path, branch, mappingId} | null)[]}`.

Issue (`.../issues/{id}`):

- `GET /external-issues[?refresh=1]` → `{id, provider, key, title, url, repo, status, closed, statusCheckedAt,
  createdAt, createdBy, connected}[]`. With `refresh=1`, links not checked in the last **5 minutes** are refreshed
  from GitHub/Jira (max 10 per call; failures keep the cached status). The UI shows the cached list, then refreshes.
- `GET /external-issues/prefill?provider=github|jira` → `{title, body}` (Markdown for GitHub; plain text with
  ``` blocks for Jira): link to the Warden issue, type/value, culprit, counts, first/last seen, release,
  environment, up to 10 in-app frames newest first (GitHub: with "ver código" links from code mappings), up to 12 tags.
- `POST /external-issues` (member+):
  - GitHub create `{provider: "github", action: "create", repositoryId, title, body?, labels?, assignee?}`
  - GitHub link `{provider: "github", action: "link", reference: "owner/repo#12" | URL | "#12" (+ repositoryId)}`
    (pull requests are rejected)
  - Jira create `{provider: "jira", action: "create", projectKey, issueTypeId, title, body?, labels?}` — the body
    is converted to **ADF** (paragraphs, hard breaks, code blocks, links)
  - Jira link `{provider: "jira", action: "link", reference: "OPS-12" | ".../browse/OPS-12"}`
  - → 201 `ExternalIssue`; 409 if already linked; 400 if the provider is not connected.
- `DELETE /external-issues/{linkId}` (member+) → 204 (the remote issue is untouched).

## GitHub webhook

`POST /api/integrations/github/webhook/{webhook_id}` (public, CSRF-exempt). Verified with
`X-Hub-Signature-256` (HMAC-SHA256 of the raw body with the integration's secret, constant-time compare) → 401
on mismatch. `ping` → 200; `issues` events update every link with that repo/number (`status`, `closed`, `title`);
other events → 202. Configure it on the repo/org with content type `application/json` and the **Issues** event.

## Code mappings → "Abrir en GitHub"

For each frame (skipped when `in_app` is false) the mappings are tried longest `stack_root` first, against
`filename` then `abs_path` (query strings/fragments stripped, `\` → `/`). The stack root must match on a segment
boundary (`apps` matches `apps/x.py`, not `appstore/x.py`) unless it ends with `/` or `:`; an empty stack root
prefixes every path. Leading `/` and `./` of the remainder are dropped, the result is joined to `source_root` and
normalized; paths escaping the repo (`..`), `<anonymous>`/`[native code]` and absolute URLs left unmapped are
skipped. URL: `https://github.com/{owner/repo}/blob/{branch}/{path}#L{lineno}` (path and branch percent-encoded).
Examples: `webpack:///./src/` → `frontend/src`, `app:///` → `mobile`, `apps/` → `backend/apps`.

Frontend: `features.tsx` gained an additive `frameLinks` hook (`FrameLinkProps = {org, project, frame}`); the
stack-trace component renders those links next to each frame header. The integrations feature resolves frames in
batches (one POST per event view) and caches results.

## UI (Spanish)

- **Organización → Integraciones** (`/:org/settings/integrations`): GitHub card (token form, status, webhook URL +
  secret generation, organization repositories with a picker from the token's repos), Jira card (site, email, API
  token), Slack card (info + links to each project's alert settings).
- **Proyecto → Repositorios** (`/:org/:project/settings/repositories`): linked repositories, code mappings CRUD and a
  path tester.
- Issue header **Issue externo** menu: create in GitHub/Jira (prefilled, editable title/body; GitHub labels and
  assignee; Jira project and issue type) or link an existing issue. Sidebar card **Enlaces externos** with status.

## Limitations / future work

- GitHub Apps: the client already accepts installation tokens (`auth: "app"`), but token minting/refresh from an App
  private key is not implemented; GitHub Enterprise Server is not supported (fixed `api.github.com`).
- One GitHub and one Jira connection per organization. Jira Server/Data Center is not supported.
- Jira status only refreshes on view (no Jira webhook). Closing an external issue does not resolve the Warden issue.
- No GitLab/Bitbucket; code mappings only build GitHub URLs.
