// Typed client for the access feature (teams, security, SSO, SCIM, audit log). See docs/features/access.md.
import {
  request,
  type Invitation,
  type InviteResponse,
  type Member,
  type MemberAccess,
  type MembersResponse,
  type Platform,
  type PlatformPerson,
  type PlatformRole,
  type Role,
} from "../../api";

export type TeamRole = "admin" | "member";

export interface TeamSummary {
  id: number;
  slug: string;
  name: string;
  externalId: string | null;
  memberCount: number;
  projectCount: number;
  createdAt: string;
  /** The caller's role in the team, or null when not in it. */
  myRole: TeamRole | null;
}

export interface TeamMember {
  userId: number;
  email: string;
  name: string;
  picture: string | null;
  role: TeamRole;
  orgRole: Role | null;
  joinedAt: string;
}

export interface ProjectRef {
  id: number;
  slug: string;
  name: string;
  platform: Platform;
}

export interface TeamDetail extends TeamSummary {
  members: TeamMember[];
  projects: ProjectRef[];
}

export interface ProjectTeams {
  openMembership: boolean;
  teams: TeamSummary[];
}

export interface CertificateInfo {
  subject: string;
  notAfter: string;
  fingerprintSha256: string;
}

export interface SsoConfig {
  enabled: boolean;
  configured: boolean;
  idpMetadataUrl: string;
  idpEntityId: string;
  idpSsoUrl: string;
  idpCertificate: string;
  certificates: CertificateInfo[];
  attributeEmail: string;
  attributeName: string;
  defaultRole: "viewer" | "member" | "admin";
  requireSso: boolean;
  updatedAt: string;
}

export interface SsoInput {
  enabled: boolean;
  idpMetadataUrl?: string;
  idpMetadataXml?: string;
  idpEntityId?: string;
  idpSsoUrl?: string;
  idpCertificate?: string;
  attributeEmail: string;
  attributeName: string;
  defaultRole: "viewer" | "member" | "admin";
  requireSso: boolean;
}

export interface ScimStatus {
  enabled: boolean;
  tokenHint: string | null;
  tokenCreatedAt: string | null;
  lastUsedAt: string | null;
  baseUrl: string;
}

export interface Security {
  openMembership: boolean;
  /** SSO and SCIM are managed by owners only. */
  canManageIdentity: boolean;
  sp: { entityId: string; acsUrl: string; metadataUrl: string; loginUrl: string };
  sso: SsoConfig | null;
  scim: ScimStatus;
}

export interface AuditActor {
  id: number;
  email: string;
  name: string;
  picture: string | null;
}

export interface AuditEntry {
  id: number;
  action: string;
  actionLabel: string;
  actor: AuditActor | null;
  actorLabel: string | null;
  targetType: string | null;
  targetId: string | null;
  targetLabel: string | null;
  data: Record<string, unknown>;
  ip: string | null;
  userAgent: string | null;
  createdAt: string;
  /** "admin" / "supervisor" when the actor acted as Pattern (platform role). */
  actorPlatform?: PlatformRole | null;
}

export interface AuditPage {
  results: AuditEntry[];
  total: number;
  page: number;
  pages: number;
  actions: { action: string; label: string }[];
}

const e = encodeURIComponent;
const orgPath = (org: string) => `/api/orgs/${e(org)}`;
const teamPath = (org: string, team: string) => `${orgPath(org)}/teams/${e(team)}`;

function qs(params: Record<string, string | number | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") sp.set(k, String(v));
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export const accessApi = {
  teams: (org: string) => request<TeamSummary[]>("GET", `${orgPath(org)}/teams`),
  createTeam: (org: string, name: string) => request<TeamDetail>("POST", `${orgPath(org)}/teams`, { body: { name } }),
  team: (org: string, team: string) => request<TeamDetail>("GET", teamPath(org, team)),
  renameTeam: (org: string, team: string, name: string) =>
    request<TeamDetail>("PATCH", teamPath(org, team), { body: { name } }),
  deleteTeam: (org: string, team: string) => request<void>("DELETE", teamPath(org, team)),
  addTeamMember: (org: string, team: string, userId: number, role: TeamRole) =>
    request<TeamDetail>("POST", `${teamPath(org, team)}/members`, { body: { userId, role } }),
  setTeamMemberRole: (org: string, team: string, userId: number, role: TeamRole) =>
    request<TeamDetail>("PATCH", `${teamPath(org, team)}/members/${userId}`, { body: { role } }),
  removeTeamMember: (org: string, team: string, userId: number) =>
    request<void>("DELETE", `${teamPath(org, team)}/members/${userId}`),
  addTeamProject: (org: string, team: string, project: string) =>
    request<TeamDetail>("POST", `${teamPath(org, team)}/projects`, { body: { project } }),
  removeTeamProject: (org: string, team: string, project: string) =>
    request<void>("DELETE", `${teamPath(org, team)}/projects/${e(project)}`),
  projectTeams: (org: string, project: string) =>
    request<ProjectTeams>("GET", `${orgPath(org)}/projects/${e(project)}/teams`),

  security: (org: string) => request<Security>("GET", `${orgPath(org)}/security`),
  setOpenMembership: (org: string, openMembership: boolean) =>
    request<Security>("PATCH", `${orgPath(org)}/security`, { body: { openMembership } }),
  saveSso: (org: string, body: SsoInput) => request<Security>("PUT", `${orgPath(org)}/sso`, { body }),
  deleteSso: (org: string) => request<void>("DELETE", `${orgPath(org)}/sso`),
  rotateScimToken: (org: string) => request<ScimStatus & { token: string }>("POST", `${orgPath(org)}/scim/token`),
  revokeScimToken: (org: string) => request<void>("DELETE", `${orgPath(org)}/scim/token`),

  auditLog: (org: string, q: { action?: string; actor?: string; page?: number }) =>
    request<AuditPage>("GET", `${orgPath(org)}/audit-log${qs(q)}`),
};

/** URL that starts the SAML login of an organization (full-page navigation, not fetch). */
export function ssoLoginUrl(org: string, next?: string): string {
  return `/api/auth/saml/${e(org)}/login${next ? `?next=${e(next)}` : ""}`;
}

// --- platform console and project transfer (Pattern admins; supervisors read) -----------------

export interface PlatformOrg {
  id: number;
  slug: string;
  name: string;
  createdAt: string;
  managedByPattern: boolean;
  minRetentionDays: number | null;
  allowedDomains: string[];
  domainDefaultRole: "viewer" | "member";
  owners: { email: string; name: string }[];
  memberCount: number;
  projectCount: number;
  invitationCount: number;
  lastActivity: string | null;
}

export interface TransferItem {
  key: string;
  label: string;
  count: number;
  detail?: string;
}

export interface TransferReport {
  project: { id: number; name: string; slug: string };
  from: { slug: string; name: string };
  to: { slug: string; name: string };
  moves: TransferItem[];
  changes: TransferItem[];
  warnings: string[];
}

const platformOrg = (org: string) => `/api/platform/organizations/${e(org)}`;

/** A project as the administration panel sees it: no DSN, no keys, no data. */
export interface AdminProject {
  id: number;
  slug: string;
  name: string;
  platform: Platform;
  createdAt: string;
}

export interface AdminPolicy {
  allowedDomains: string[];
  domainDefaultRole: "viewer" | "member";
  managedByPattern: boolean;
  minRetentionDays: number | null;
}

export interface AdminAuditEntry extends AuditEntry {
  organization: { slug: string; name: string } | null;
}

/**
 * The platform administration panel (`/api/platform/...`): Pattern admins and data-blind platform managers act,
 * supervisors read. Never calls the organizations' data endpoints.
 */
export const adminApi = {
  organizations: () => request<PlatformOrg[]>("GET", "/api/platform/organizations"),
  createOrganization: (name: string, ownerEmail?: string) =>
    request<PlatformOrg>("POST", "/api/platform/organizations", { body: { name, ownerEmail: ownerEmail || "" } }),
  organization: (org: string) => request<PlatformOrg>("GET", platformOrg(org)),
  renameOrganization: (org: string, name: string) => request<PlatformOrg>("PATCH", platformOrg(org), { body: { name } }),
  members: (org: string) => request<MembersResponse>("GET", `${platformOrg(org)}/members`),
  invite: (org: string, email: string, role: Role, access: MemberAccess = {}) =>
    request<InviteResponse>("POST", `${platformOrg(org)}/invitations`, { body: { email, role, ...access } }),
  resendInvitation: (org: string, email: string) =>
    request<Invitation>("POST", `${platformOrg(org)}/invitations/${e(email)}`),
  cancelInvitation: (org: string, email: string) => request<void>("DELETE", `${platformOrg(org)}/invitations/${e(email)}`),
  updateMember: (org: string, userId: number, body: { role?: Role } & MemberAccess) =>
    request<Member>("PATCH", `${platformOrg(org)}/members/${userId}`, { body }),
  removeMember: (org: string, userId: number) => request<void>("DELETE", `${platformOrg(org)}/members/${userId}`),
  projects: (org: string) => request<AdminProject[]>("GET", `${platformOrg(org)}/projects`),
  createProject: (org: string, name: string, platform: Platform) =>
    request<AdminProject>("POST", `${platformOrg(org)}/projects`, { body: { name, platform } }),
  policy: (org: string) => request<AdminPolicy>("GET", `${platformOrg(org)}/policy`),
  updatePolicy: (org: string, body: Partial<AdminPolicy>) =>
    request<AdminPolicy>("PUT", `${platformOrg(org)}/policy`, { body }),
  transferPreview: (org: string, project: string, targetOrg: string, slug?: string) =>
    request<TransferReport>(
      "GET",
      `${platformOrg(org)}/projects/${e(project)}/transfer/preview${qs({ targetOrg, slug: slug || undefined })}`,
    ),
  transfer: (org: string, project: string, body: { targetOrg: string; confirm: string; slug?: string }) =>
    request<TransferReport>("POST", `${platformOrg(org)}/projects/${e(project)}/transfer`, { body }),
  people: () => request<{ people: PlatformPerson[]; grantCommand: string }>("GET", "/api/platform/people"),
  audit: (page = 1) =>
    request<{ results: AdminAuditEntry[]; total: number; page: number; pages: number }>(
      "GET",
      `/api/platform/audit${qs({ page })}`,
    ),
};
