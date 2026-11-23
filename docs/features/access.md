# Access: teams, project access, audit log, SAML SSO and SCIM

Feature branch `feat/access`. Backend app `backend/access/` (audit, SAML, SCIM, team/security/audit views) plus
new models in `backend/orgs/` (owned by this feature) and the shared access helpers in `backend/warden/api.py`.
Frontend in `frontend/src/features/access/`.

## Concepts

| Concept | Behaviour |
| --- | --- |
| **Open membership** (`Organization.open_membership`, default `true`) | `true`: every member sees every project (previous behaviour). `false`: `member`s only see projects assigned to one of their teams. `admin`/`owner` always see everything. |
| **Team** | Group of org members (`TeamMembership.role` = `member` or `admin`) with access to a set of projects. Org admins create/rename/delete teams and assign projects; org admins **and team admins** manage the team's members; anyone may leave a team. |
| **Invisible projects** | Answer **404** everywhere (project, keys, alerts, issues, events…) exactly like a project of another org. Ingestion is not affected. |
| **Audit log** | `AuditLogEntry` per organization: actor (nullable, plus `actor_label` snapshot), action, target type/id/label, `data`, IP, user agent. Admin+ can read it. Retention `AUDIT_LOG_RETENTION_DAYS` (default 365, purged daily by the worker). |
| **SAML SSO** | One SAML 2.0 IdP per organization. Warden is the SP. JIT provisioning with a default role. Optional "require SSO". |
| **SCIM 2.0** | Per-organization bearer token. Users ↔ org members, Groups ↔ teams. |

### Enforcement (shared helpers in `warden/api.py`)

Every endpoint uses `get_membership()` / `get_project()`; new features get the rules for free:

- `get_membership(request, org, min_role)` – 404 non-member, 403 role, **SSO session scope** and **require SSO** (below).
- `get_project(request, org, project, min_role)` – project must be in `visible_projects(membership)`, else 404.
- `visible_projects(membership)` – queryset of visible projects; `can_see_project(membership, project)`; `sees_all_projects(membership)`.
- `user_memberships(request)` – the memberships a session may use (used by `/api/me` and `GET /api/orgs`).
- `orgs.services.members_with_project_access(project)` – memberships that can see a project (alert emails to "all
  members" now only reach people who can see the project).

### Audit helper for other features

```python
from access import audit
audit.log(request, organization, "monitor.create", target=monitor, data={"schedule": "*/5 * * * *"})
```

`target` may be a model instance (type/id/label derived from it), a `(type, id, label)` tuple or `None`. `request` may be
`None` (background jobs; pass `actor=` if known). Never put secrets in `data`. Add a label for new actions to
`access.audit.ACTIONS` if you want a Spanish label in the UI (unknown actions show their code).

Recorded today: `org.rename`, `org.open_membership`, `member.invite|add|remove|leave|role`, `invitation.cancel`,
`team.create|rename|delete|member_add|member_remove|member_role|project_add|project_remove`,
`project.create|rename|platform|rate_limit|delete`, `key.create|rename|enable|disable|delete` (only the first 8 chars of
the public key), `alerts.update` (only the names of the changed fields, webhook URLs may contain secrets),
`sso.update|delete|login`, `scim.token_rotate|token_revoke`. SCIM and SSO-JIT changes are logged with `actor = null` and
`data.via = "scim" | "sso"`.

## Models and migrations

- `orgs/migrations/0003_teams_open_membership.py`: `Organization.open_membership`, `Team` (org, name, slug unique per
  org, `projects` M2M, `external_id` for SCIM), `TeamMembership` (team, user, role; unique).
  Removing an org membership also removes the person's team memberships in that org (signal).
- `access/migrations/0001_initial.py`: `AuditLogEntry`, `SamlConfig` (1:1 org), `SamlNonce` (pending AuthnRequest ids,
  used assertion ids, login tickets — expired rows purged every 10 min), `ScimConfig` (1:1 org, `token_hash` SHA-256,
  `token_hint`, timestamps), `ScimIdentity` (org, user, `external_id`).

## Web API (session auth, camelCase, Spanish `detail` errors)

### Teams

| Method & path | Role | Body → response |
| --- | --- | --- |
| `GET /api/orgs/{org}/teams` | member | → `TeamSummary[]` |
| `POST /api/orgs/{org}/teams` | admin | `{name}` → `201 TeamDetail` (409 duplicate name) |
| `GET /api/orgs/{org}/teams/{team}` | member | → `TeamDetail` (projects filtered by what the caller can see) |
| `PATCH /api/orgs/{org}/teams/{team}` | admin | `{name}` → `TeamDetail` (slug is immutable) |
| `DELETE /api/orgs/{org}/teams/{team}` | admin | → 204 |
| `POST /api/orgs/{org}/teams/{team}/members` | admin or team admin | `{userId, role?}` → `201 TeamDetail` (400 not an org member, 409 already in team) |
| `PATCH /api/orgs/{org}/teams/{team}/members/{userId}` | admin or team admin | `{role}` → `TeamDetail` |
| `DELETE /api/orgs/{org}/teams/{team}/members/{userId}` | admin, team admin or self | → 204 |
| `POST /api/orgs/{org}/teams/{team}/projects` | admin | `{project: slug}` → `201 TeamDetail` |
| `DELETE /api/orgs/{org}/teams/{team}/projects/{project}` | admin | → 204 |
| `GET /api/orgs/{org}/projects/{project}/teams` | member (visible project) | → `{openMembership, teams: TeamSummary[]}` |

```
TeamSummary = {id, slug, name, externalId|null, memberCount, projectCount, createdAt, myRole: "admin"|"member"|null}
TeamDetail  = TeamSummary + {members: {userId, email, name, picture, role, orgRole, joinedAt}[],
                             projects: {id, slug, name, platform}[]}
```

### Security settings

| Method & path | Role | Body → response |
| --- | --- | --- |
| `GET /api/orgs/{org}/security` | admin | → `Security` |
| `PATCH /api/orgs/{org}/security` | admin | `{openMembership}` → `Security` |
| `PUT /api/orgs/{org}/sso` | **owner** | `SsoInput` → `Security` |
| `DELETE /api/orgs/{org}/sso` | **owner** | → 204 |
| `POST /api/orgs/{org}/scim/token` | **owner** | → `201 ScimStatus + {token}` (token shown once; generating again rotates it) |
| `DELETE /api/orgs/{org}/scim/token` | **owner** | → 204 (revoke) |

```
Security = {openMembership, canManageIdentity (caller is owner),
            sp: {entityId, acsUrl, metadataUrl, loginUrl},
            sso: null | {enabled, configured, idpMetadataUrl, idpEntityId, idpSsoUrl, idpCertificate,
                         certificates: {subject, notAfter, fingerprintSha256}[], attributeEmail, attributeName,
                         defaultRole: "member"|"admin", requireSso, updatedAt},
            scim: {enabled, tokenHint, tokenCreatedAt, lastUsedAt, baseUrl}}
SsoInput = {enabled, idpMetadataUrl?, idpMetadataXml?, idpEntityId?, idpSsoUrl?, idpCertificate?,
            attributeEmail, attributeName, defaultRole, requireSso}
```

`idpMetadataXml` (or, if empty, `idpMetadataUrl`, downloaded once on save) fills entity id / SSO URL (HTTP-Redirect
binding) / signing certificates; explicit fields win. Metadata URLs must be `https://` (http allowed with `DEBUG`),
must resolve to public IPs (SSRF guard, skipped with `DEBUG`), no redirects, max 1 MB, 10 s timeout. Certificates are
validated and stored as PEM; several may be given during IdP key rotation. Enabling requires entity id, SSO URL and a
certificate. SSO and SCIM are owner-only because they can provision accounts.

### Audit log

`GET /api/orgs/{org}/audit-log?action=&actor=&page=&limit=` (admin+) →
`{results: AuditEntry[], total, page, pages, actions: {action, label}[]}` (newest first, 50 per page, max 200).
`action` = exact code (`member.add`) or a group prefix (`member`). `actor` = user id, `none` (system/IdP) or text matched
against the actor email/name.

```
AuditEntry = {id, action, actionLabel, actor: {id, email, name, picture}|null, actorLabel, targetType, targetId,
              targetLabel, data, ip, userAgent, createdAt}
```

### SAML endpoints (plain Django views)

| Path | Notes |
| --- | --- |
| `GET /api/auth/saml/{org}/metadata` | SP metadata XML (entity ID = this URL, ACS HTTP-POST, NameID emailAddress). |
| `GET /api/auth/saml/{org}/login?next=/path` | AuthnRequest via HTTP-Redirect, `RelayState = next` (same-origin relative paths only). |
| `POST /api/auth/saml/{org}/acs` | **CSRF-exempt**. Validates and provisions, then `303` to `complete`. |
| `GET /api/auth/saml/{org}/complete?ticket=…` | One-time signed ticket (2 min) → Django login → redirect to RelayState. |

ACS validation (python3-saml, `strict`): XML signature of the Response or the Assertion with the configured
certificate(s) (unsigned → rejected; deprecated algorithms rejected), Issuer = IdP entity id, Audience = SP entity id,
Destination / Recipient = ACS URL (computed from `WARDEN_PUBLIC_URL`, not the Host header), `NotBefore` /
`NotOnOrAfter` (±300 s drift), bearer subject confirmation, `InResponseTo` must match a pending AuthnRequest of that
org (one-time), assertion id accepted once (replay cache). IdP-initiated responses (no `InResponseTo`) are accepted
(Okta/Google app tiles) and are still replay-protected.

Errors redirect to `/login?org=<slug>&sso_error=<code>` with `code` ∈ `not_configured`, `invalid_response`,
`domain_not_allowed`, `no_email`, `inactive`, `expired`. Details are only logged (logger `warden.sso`, no secrets).

Provisioning: email = attribute `attributeEmail` or the NameID (lower-cased, must pass `ALLOWED_EMAIL_DOMAINS`).
Name = `attributeName`, else `name` / `displayName` / Microsoft `displayname` claim / given name + surname. The user is
created if missing (or the name updated), and if not yet a member gets a membership with the role of **this org's**
pending invitation (accepted) or `defaultRole`. Invitations of other organizations are not accepted by SSO.

Sessions (why the `complete` hop exists: the session cookie is `SameSite=Lax`, so it is not sent on the IdP's
cross-site POST; logging in there would replace an existing Google session):

- A session opened by SAML is **scoped**: it only reaches the organizations it authenticated through SAML (others → 404,
  hidden from `/api/me`). An organization's IdP can therefore never grant access to another organization, even if it
  asserts the email of one of its members.
- If the browser is already logged in as the same user (Google/dev login), SSO adds the org to the session and keeps
  full access. A later Google login lifts the scope (Google proves the email).
- **Require SSO**: non-owner members of the org must have signed in through its IdP *in this session*; otherwise every
  org endpoint answers `403 {"detail": "Esta organización requiere iniciar sesión con SSO.", "code": "sso_required",
  "ssoUrl": "/api/auth/saml/{org}/login"}`. The SPA redirects there automatically (`api.ts`). Owners are exempt as
  break-glass accounts.

### SCIM 2.0 (`/scim/v2/{org}/`)

Auth `Authorization: Bearer <token>` (token `wscim_…`, only its SHA-256 is stored, compared with
`hmac.compare_digest`; unknown org, missing or wrong token → `401` + `WWW-Authenticate: Bearer`). CSRF-exempt, no
session. Responses `application/scim+json`; errors
`{"schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"], "status": "400", "scimType": "…", "detail": "…"}`.

| Endpoint | Supported |
| --- | --- |
| `GET /ServiceProviderConfig`, `GET /Schemas[/{id}]`, `GET /ResourceTypes[/{id}]` | discovery |
| `GET /Users?filter=&startIndex=&count=` | filters `userName eq`, `externalId eq`, `emails[type eq "work"].value eq`, `id eq`; `count` ≤ 200 |
| `POST /Users` | `userName` (email), `name`, `displayName`, `externalId`, `active`. Existing Warden accounts are linked (409 if already in the org). Role: this org's invitation, else the SSO default role, else member. |
| `GET/PUT/PATCH/DELETE /Users/{id}` | `active=false` (also Azure-style `{"op":"Replace","value":{"active":"False"}}`) removes the membership and team memberships; `active=true` restores it. DELETE removes membership + SCIM identity, never the account. `userName` is immutable (400 `mutability`). Owners cannot be deactivated (400 `mutability`). The display name is only changed when the account belongs to no other organization. |
| `GET /Groups` (`displayName eq`, `externalId eq`, `excludedAttributes=members`), `POST /Groups` | Groups = teams |
| `GET/PUT/PATCH/DELETE /Groups/{id}` | PATCH `add`/`remove`/`replace` on `members` (incl. `members[value eq "id"]`), `displayName`, `externalId`, path-less value objects. Members must be users of the org; deactivated users are skipped. |

User resource: `id` (Warden user id), `userName` = email, `name {formatted, givenName, familyName}`, `displayName`,
`emails`, `active`, `groups` (read-only), `externalId`, `meta`.

## UI (Spanish)

- Org settings now have tabs: **General**, **Equipos**, **Seguridad** (admin+), **Auditoría** (admin+).
- `/:org/settings/teams` (list + create), `/:org/settings/teams/:team` (rename, members with team role, projects, delete).
- `/:org/settings/security`: open-membership switch; SAML card with SP values to copy (Entity ID, ACS, metadata, login
  URL), IdP config by metadata URL / pasted XML / manual fields, attributes, default role, enable, require SSO; SCIM
  card with base URL and token generation (shown once), rotation and revocation.
- `/:org/settings/audit`: filters (action / group, person) and pagination.
- Project settings: **Equipos con acceso** card.
- Login: **Entrar con SSO** asks for the organization slug; `/login?org=<slug>` opens it pre-filled and shows SSO errors.

## Dependencies and deployment

`requirements.txt`: `python3-saml==1.16.0`, `xmlsec==1.3.17`, `lxml==6.1.3`, `isodate==0.7.2`, `cryptography==50.0.2`.
Wheels exist for CPython 3.12 `win_amd64` and 3.13 `manylinux_2_28_x86_64` (Debian 13); both `xmlsec` wheels bundle
libxmlsec1/libxml2 statically and link the same libxml2 as the `lxml` wheel of the same platform (2.11.9 on Windows,
2.14.6 on manylinux_2_28), so **no apt package is needed**. Keep `lxml` and `xmlsec` pinned together: if they ever
disagree on libxml2, `import xmlsec` fails with "lxml & xmlsec libxml2 library version mismatch"; the fallback is
building both from source: `apt install libxml2-dev libxmlsec1-dev libxmlsec1-openssl pkg-config` and
`pip install --no-binary lxml,xmlsec lxml==6.1.3 xmlsec==1.3.17`.

nginx needs nothing new (`/scim/` and `/api/` already go to gunicorn). `WARDEN_PUBLIC_URL` must be the exact public
URL: it builds the SP entity id, ACS and SCIM URLs and is what Destination/Recipient are checked against.
New env var: `AUDIT_LOG_RETENTION_DAYS` (default 365).

## IdP setup

Common values (copy them from **Configuración → Seguridad**):

- **ACS URL / Reply URL**: `https://warden.patternqa.com/api/auth/saml/<org>/acs`
- **Entity ID / Audience / Identifier**: `https://warden.patternqa.com/api/auth/saml/<org>/metadata`
- **Name ID**: email address (format `emailAddress`)
- **Sign-on / start URL**: `https://warden.patternqa.com/api/auth/saml/<org>/login`

### Google Workspace

1. Admin console → **Apps → Web and mobile apps → Add app → Add custom SAML app**. Name it "Warden".
2. On *Google Identity Provider details* click **Download metadata** (or copy the SSO URL, Entity ID and certificate).
3. *Service provider details*: ACS URL and Entity ID from above; *Name ID format* `EMAIL`, *Name ID* `Basic Information >
   Primary email`. Leave "Signed response" off (Google signs the assertion; Warden accepts either).
4. *Attribute mapping* (optional): `First name` → `firstName`, `Last name` → `lastName` (Warden combines them), or map
   a full name to `displayName`.
5. Turn the app **ON** for the relevant organizational units / groups.
6. In Warden, owner → Seguridad → SSO → **Pegar XML** (the downloaded metadata) → activate → Guardar.
7. Google Workspace has no SCIM push for custom SAML apps: invite people or rely on JIT.

### Okta

1. Applications → **Create App Integration → SAML 2.0**.
2. *Single sign-on URL* = ACS URL (check "Use this for Recipient URL and Destination URL"); *Audience URI* = Entity ID;
   *Name ID format* `EmailAddress`; *Application username* `Email`.
3. Attribute statements (optional): `displayName` → `user.displayName` (or `firstName`/`lastName`).
4. Assign people/groups. On the *Sign On* tab copy the **Metadata URL** and paste it in Warden (**URL de metadatos**).
5. SCIM: General → enable **SCIM provisioning**; Provisioning → Integration: *SCIM connector base URL* = the SCIM base
   URL from Warden (`https://warden.patternqa.com/scim/v2/<org>`), *Unique identifier field* `userName`, actions
   *Push New Users, Push Profile Updates, Push Groups*, *Authentication Mode* **HTTP Header** with the Warden token.
   Then To App → enable Create / Update / Deactivate users. Push Groups creates teams.

### Microsoft Entra ID (Azure AD)

1. Enterprise applications → **New application → Create your own application** (non-gallery) → Single sign-on → **SAML**.
2. *Basic SAML Configuration*: Identifier (Entity ID) and Reply URL (ACS) from Warden; Sign-on URL = login URL.
3. *Attributes & Claims*: Unique User Identifier (Name ID) = `user.mail` (or `user.userprincipalname` if it equals the
   email), format Email address. The display name claim `http://schemas.microsoft.com/identity/claims/displayname` is
   recognised automatically.
4. Copy the **App Federation Metadata Url** into Warden (**URL de metadatos**), or upload the "Federation Metadata XML".
5. Assign users/groups. Provisioning → **Automatic**: *Tenant URL* = Warden SCIM base URL, *Secret Token* = Warden
   token → Test connection → Save; map `userName` ← `mail`, keep `active` ← `Switch([IsSoftDeleted]…)`; provision groups
   if you want teams.

## Limitations

- One IdP per organization; no SAML Single Logout, no encrypted assertions, AuthnRequests are not signed.
- SSO sessions use Django's normal session lifetime (14 days); the IdP's `SessionNotOnOrAfter` is not enforced.
- Domain ownership is not verified: an org's IdP can assert any allowed-domain email, which is why SSO sessions are
  scoped to that org and owners are exempt from "require SSO".
- SCIM: no bulk, sort, ETags or complex filters (`and`/`or`, `co`, `sw`); SCIM cannot assign org roles (uses the SSO
  default role) nor touch owners. Team admins cannot change a team's projects.
- The metadata-URL SSRF guard checks DNS before the request (not pinned), and is disabled in `DEBUG`.
