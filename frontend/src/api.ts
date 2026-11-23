// Typed client for the Warden web API. Mirrors docs/SPEC.md ("Web API").

/** Organization roles. "member" is shown as Developer; "viewer" is read-only. */
export type Role = "owner" | "admin" | "member" | "viewer";
/** Platform roles (Pattern runs Warden): not an organization membership. */
export type PlatformRole = "admin" | "supervisor" | "manager";
export type IssueStatus = "unresolved" | "resolved" | "ignored";
export type Level = "fatal" | "error" | "warning" | "info" | "debug" | (string & {});
export type Platform =
  | "javascript" | "react" | "nextjs" | "vue" | "angular" | "node" | "express"
  | "python" | "django" | "flask" | "fastapi" | "php" | "laravel" | "java" | "spring"
  | "dotnet" | "go" | "ruby" | "react-native" | "flutter" | "android" | "apple" | "other";

export interface AuthConfig {
  googleClientId: string;
  allowedDomains: string[];
  devLogin: boolean;
  /** Sign-in links by email are enabled. */
  magicLink?: boolean;
  /** Anyone may create organizations (local development); otherwise only Pattern admins. */
  openOrgCreation?: boolean;
}

export interface User {
  id: number;
  email: string;
  name: string;
  picture: string;
  platformRole?: PlatformRole | null;
}

export interface OrgSummary {
  slug: string;
  name: string;
  role: Role;
  /** The caller's platform role in this organization (Pattern), when the access comes from it. */
  platform?: PlatformRole | null;
  managedByPattern?: boolean;
}

export interface Me {
  user: User;
  organizations: OrgSummary[];
}

export interface Member {
  userId: number;
  email: string;
  name: string;
  picture: string;
  role: Role;
  joinedAt: string;
  isExternal?: boolean;
  provider?: string | null;
  expiresAt?: string | null;
  /** A seat managed by Pattern: only a Pattern admin changes it. */
  platformManaged?: boolean;
  expired?: boolean;
  /** Set only on Pattern people added to pickers (see `pickableMembers`): not a member of the org. */
  platformRole?: PlatformRole | null;
}

export interface Invitation {
  email: string;
  role: Role;
  createdAt: string;
  isExternal?: boolean;
  provider?: string | null;
  expiresAt?: string | null;
  platformManaged?: boolean;
}

export interface PlatformPerson {
  userId: number;
  email: string;
  name: string;
  picture: string | null;
  platformRole: PlatformRole;
}

export interface MembersResponse {
  members: Member[];
  invitations: Invitation[];
  /** Pattern people with platform access (read-only; empty when the org is not managed by Pattern). */
  platform?: PlatformPerson[];
  managedByPattern?: boolean;
}

export interface MemberAccess {
  isExternal?: boolean;
  provider?: string | null;
  expiresAt?: string | null;
  platformManaged?: boolean;
}

export type InviteResponse = { member: Member } | { invitation: Invitation };

export interface ProjectSummary {
  id: number;
  slug: string;
  name: string;
  platform: Platform;
  createdAt: string;
  unresolvedCount: number;
  events24h: number;
  series24h: number[];
}

export interface Project extends ProjectSummary {
  dsn: string | null;
  /** Events accepted per minute; null = server default, 0 = unlimited. */
  rateLimitPerMinute: number | null;
  defaultRateLimitPerMinute: number;
}

export interface ProjectUpdate {
  name?: string;
  platform?: Platform;
  rateLimitPerMinute?: number | null;
}

export interface Key {
  id: number;
  label: string;
  publicKey: string;
  dsn: string;
  active: boolean;
  createdAt: string;
}

export interface Release {
  version: string;
  firstSeen: string;
  lastSeen: string;
  eventCount: number;
}

export interface IssueMetadata {
  type?: string;
  value?: string;
  filename?: string;
  function?: string;
}

export interface IssueSummary {
  id: number;
  shortId: string;
  title: string;
  culprit: string;
  level: Level;
  platform: string;
  status: IssueStatus;
  firstSeen: string;
  lastSeen: string;
  count: number;
  userCount: number;
  metadata: IssueMetadata;
  series24h: number[];
}

export interface TagSummary {
  key: string;
  totalValues: number;
  topValues: { value: string; count: number }[];
}

export interface IssueDetail extends IssueSummary {
  firstRelease: string | null;
  lastRelease: string | null;
  environments: { name: string; count: number }[];
  tags: TagSummary[];
  series14d: number[];
  latestEventId: string | null;
  oldestEventId: string | null;
}

export interface Paginated<T> {
  results: T[];
  total: number;
  page: number;
  pages: number;
}

export type IssueSort = "lastSeen" | "firstSeen" | "count" | "users";

export interface IssueQuery {
  status?: IssueStatus | "all";
  query?: string;
  environment?: string;
  release?: string;
  level?: string;
  sort?: IssueSort;
  page?: number;
  limit?: number;
}

export type JsonObject = Record<string, unknown>;

export interface EventSummary {
  eventId: string;
  timestamp: string;
  title: string;
  level: Level;
  environment: string;
  release: string;
  user: JsonObject | null;
}

export interface Frame {
  filename: string | null;
  absPath: string | null;
  module: string | null;
  function: string | null;
  lineno: number | null;
  colno: number | null;
  inApp: boolean | null;
  contextLine: string | null;
  preContext: string[];
  postContext: string[];
  vars: JsonObject | null;
}

export interface ExceptionValue {
  type: string | null;
  value: string | null;
  module: string | null;
  mechanism: JsonObject | null;
  stacktrace: { frames: Frame[] } | null;
}

export interface Breadcrumb {
  timestamp: string | number | null;
  type: string | null;
  category: string | null;
  level: string | null;
  message: string | null;
  data: JsonObject | null;
}

export interface EventDetail {
  eventId: string;
  issueId: number;
  timestamp: string;
  receivedAt: string;
  level: Level;
  platform: string;
  environment: string;
  release: string;
  title: string;
  message: string;
  culprit: string;
  tags: [string, string][];
  user: JsonObject | null;
  request: JsonObject | null;
  contexts: Record<string, JsonObject>;
  sdk: JsonObject | null;
  extra: JsonObject;
  fingerprint: string[];
  transaction: string | null;
  serverName: string | null;
  exception: { values: ExceptionValue[] } | null;
  threads: JsonObject | null;
  breadcrumbs: Breadcrumb[];
  previousEventId: string | null;
  nextEventId: string | null;
}

// ---------------------------------------------------------------------------

export class ApiError extends Error {
  readonly status: number;
  readonly body: unknown;
  constructor(status: number, message: string, body: unknown) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

function readCookie(name: string): string | null {
  for (const part of document.cookie.split(";")) {
    const [k, ...rest] = part.trim().split("=");
    if (k === name) return decodeURIComponent(rest.join("="));
  }
  return null;
}

function defaultMessage(status: number): string {
  switch (status) {
    case 400: return "La solicitud no es válida.";
    case 401: return "Tu sesión expiró. Inicia sesión de nuevo.";
    case 403: return "No tienes permisos para esta acción.";
    case 404: return "No encontramos lo que buscas.";
    case 409: return "Hay un conflicto con el estado actual.";
    case 413: return "La solicitud es demasiado grande.";
    default:
      return status >= 500
        ? "El servidor tuvo un problema. Intenta otra vez en unos segundos."
        : `Error inesperado (${status}).`;
  }
}

let redirectingToLogin = false;

function goToLogin() {
  if (redirectingToLogin) return;
  const path = window.location.pathname;
  if (path.startsWith("/login")) return;
  redirectingToLogin = true;
  const next = path + window.location.search;
  window.location.assign(`/login${next && next !== "/" ? `?next=${encodeURIComponent(next)}` : ""}`);
}

/** The organization requires SAML SSO for this member: start the IdP login and come back here. */
function goToSsoIfRequired(data: unknown) {
  if (!data || typeof data !== "object") return;
  const { code, ssoUrl } = data as { code?: unknown; ssoUrl?: unknown };
  if (code !== "sso_required" || typeof ssoUrl !== "string" || !ssoUrl.startsWith("/api/auth/saml/")) return;
  if (redirectingToLogin) return;
  redirectingToLogin = true;
  const next = window.location.pathname + window.location.search;
  window.location.assign(`${ssoUrl}?next=${encodeURIComponent(next)}`);
}

interface RequestOptions {
  body?: unknown;
  /** Do not redirect to /login on 401 (used by bootstrap calls). */
  allow401?: boolean;
  signal?: AbortSignal;
}

export async function request<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (UNSAFE.has(method)) {
    const token = readCookie("csrftoken");
    if (token) headers["X-CSRFToken"] = token;
  }
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      headers,
      credentials: "same-origin",
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts.signal,
    });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ApiError(0, "No se pudo conectar con el servidor. Revisa tu conexión.", null);
  }

  if (res.status === 204) return undefined as T;

  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }

  if (!res.ok) {
    if (res.status === 401 && !opts.allow401) goToLogin();
    if (res.status === 403) goToSsoIfRequired(data);
    const detail =
      data && typeof data === "object" && "detail" in data && typeof (data as { detail: unknown }).detail === "string"
        ? (data as { detail: string }).detail
        : defaultMessage(res.status);
    throw new ApiError(res.status, detail, data);
  }
  return data as T;
}

function qs(params: Record<string, string | number | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

const e = encodeURIComponent;
const orgPath = (org: string) => `/api/orgs/${e(org)}`;
const projPath = (org: string, project: string) => `${orgPath(org)}/projects/${e(project)}`;

export const api = {
  // Auth
  config: () => request<AuthConfig>("GET", "/api/auth/config", { allow401: true }),
  loginGoogle: (credential: string) =>
    request<{ user: User }>("POST", "/api/auth/google", { body: { credential }, allow401: true }),
  devLogin: (email: string, name?: string) =>
    request<{ user: User }>("POST", "/api/auth/dev-login", { body: { email, name: name || undefined }, allow401: true }),
  logout: () => request<void>("POST", "/api/auth/logout", { allow401: true }),
  me: (allow401 = false) => request<Me>("GET", "/api/me", { allow401 }),

  // Organizations
  createOrg: (name: string, ownerEmail?: string) =>
    request<OrgSummary>("POST", "/api/orgs", { body: { name, ownerEmail: ownerEmail || undefined } }),
  org: (org: string) => request<OrgSummary>("GET", orgPath(org)),
  updateOrg: (org: string, name: string) => request<OrgSummary>("PATCH", orgPath(org), { body: { name } }),
  deleteOrg: (org: string) => request<void>("DELETE", orgPath(org)),
  members: (org: string) => request<MembersResponse>("GET", `${orgPath(org)}/members`),
  invite: (org: string, email: string, role: Role, access: MemberAccess = {}) =>
    request<InviteResponse>("POST", `${orgPath(org)}/invitations`, { body: { email, role, ...access } }),
  deleteInvitation: (org: string, email: string) =>
    request<void>("DELETE", `${orgPath(org)}/invitations/${e(email)}`),
  updateMember: (org: string, userId: number, role: Role) =>
    request<Member>("PATCH", `${orgPath(org)}/members/${userId}`, { body: { role } }),
  updateMemberAccess: (org: string, userId: number, access: MemberAccess) =>
    request<Member>("PATCH", `${orgPath(org)}/members/${userId}`, { body: access }),
  removeMember: (org: string, userId: number) => request<void>("DELETE", `${orgPath(org)}/members/${userId}`),
  transferOwnership: (org: string, userId: number) =>
    request<Member>("POST", `${orgPath(org)}/transfer-ownership`, { body: { userId } }),

  // Projects
  projects: (org: string) => request<ProjectSummary[]>("GET", `${orgPath(org)}/projects`),
  createProject: (org: string, name: string, platform: Platform) =>
    request<Project>("POST", `${orgPath(org)}/projects`, { body: { name, platform } }),
  project: (org: string, project: string) => request<Project>("GET", projPath(org, project)),
  updateProject: (org: string, project: string, body: ProjectUpdate) =>
    request<Project>("PATCH", projPath(org, project), { body }),
  deleteProject: (org: string, project: string) => request<void>("DELETE", projPath(org, project)),
  keys: (org: string, project: string) => request<Key[]>("GET", `${projPath(org, project)}/keys`),
  createKey: (org: string, project: string, label: string) =>
    request<Key>("POST", `${projPath(org, project)}/keys`, { body: { label } }),
  updateKey: (org: string, project: string, id: number, body: { label?: string; active?: boolean }) =>
    request<Key>("PATCH", `${projPath(org, project)}/keys/${id}`, { body }),
  deleteKey: (org: string, project: string, id: number) =>
    request<void>("DELETE", `${projPath(org, project)}/keys/${id}`),
  environments: (org: string, project: string) => request<string[]>("GET", `${projPath(org, project)}/environments`),
  releases: (org: string, project: string) => request<Release[]>("GET", `${projPath(org, project)}/releases`),

  // Issues
  issues: (org: string, project: string, q: IssueQuery, signal?: AbortSignal) =>
    request<Paginated<IssueSummary>>(
      "GET",
      `${projPath(org, project)}/issues${qs({ ...q })}`,
      { signal },
    ),
  bulkUpdateIssues: (org: string, project: string, ids: number[], status: IssueStatus) =>
    request<{ updated: number }>("PATCH", `${projPath(org, project)}/issues`, { body: { ids, status } }),
  issue: (org: string, project: string, id: number | string) =>
    request<IssueDetail>("GET", `${projPath(org, project)}/issues/${e(String(id))}`),
  updateIssue: (org: string, project: string, id: number | string, status: IssueStatus) =>
    request<IssueDetail>("PATCH", `${projPath(org, project)}/issues/${e(String(id))}`, { body: { status } }),
  deleteIssue: (org: string, project: string, id: number | string) =>
    request<void>("DELETE", `${projPath(org, project)}/issues/${e(String(id))}`),
  issueEvents: (org: string, project: string, id: number | string, page = 1, limit = 25) =>
    request<Paginated<EventSummary>>(
      "GET",
      `${projPath(org, project)}/issues/${e(String(id))}/events${qs({ page, limit })}`,
    ),
  event: (org: string, project: string, id: number | string, eventId: string) =>
    request<EventDetail>("GET", `${projPath(org, project)}/issues/${e(String(id))}/events/${e(eventId)}`),
};

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error) return err.message;
  return "Ocurrió un error inesperado.";
}

export const ROLE_RANK: Record<Role, number> = { viewer: -1, member: 0, admin: 1, owner: 2 };
export const isAdmin = (role: Role | undefined) => !!role && ROLE_RANK[role] >= ROLE_RANK.admin;
export const isOwner = (role: Role | undefined) => role === "owner";
/** Read-only in this organization: a viewer, or a Pattern supervisor. */
export const isReadOnly = (role: Role | undefined) => role === "viewer";
/** Admin pages (security, audit) are readable by admins and by Pattern (platform roles). */
export const canSeeAdminPages = (role: Role | undefined, platform?: PlatformRole | null) => isAdmin(role) || !!platform;
