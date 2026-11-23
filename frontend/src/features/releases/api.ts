// Typed client for the releases feature (docs/features/releases.md).
import { request, type ExceptionValue, type Frame, type Paginated } from "../../api";

export interface CommitSummary {
  id: string;
  shortId: string;
  message: string;
  authorName: string;
  authorEmail: string;
  timestamp: string | null;
  repository: string;
  files?: { filename: string; type: "A" | "M" | "D" }[];
}

export interface DeployInfo {
  id: number;
  environment: string;
  name: string | null;
  url: string | null;
  dateStarted: string | null;
  dateFinished: string | null;
}

export interface ReleaseSummary {
  version: string;
  status: "open" | "archived";
  ref: string | null;
  url: string | null;
  dateCreated: string;
  dateReleased: string | null;
  projects: { slug: string; name: string; platform: string }[];
  newIssues: number;
  /** Issues that came back (resolved -> unresolved) with an event of this release. */
  regressions: number;
  eventCount: number;
  firstEvent: string | null;
  lastEvent: string | null;
  commitCount: number;
  lastCommit: CommitSummary | null;
  authors: { name: string; email: string }[];
  deployCount: number;
  lastDeploys: DeployInfo[];
  artifactCount: number;
}

export interface ReleaseDetail extends ReleaseSummary {
  dateStarted: string | null;
  createdBy: { id: number; email: string; name: string } | null;
  headCommits: { repository: string; commit: string; previousCommit: string | null }[];
}

export interface BundleInfo {
  id: number;
  bundleId: string | null;
  checksum: string;
  release: string | null;
  dist: string | null;
  size: number;
  artifactCount: number;
  dateUploaded: string;
  projects: string[];
  files?: { url: string; type: string | null; debugId: string | null; size: number }[];
}

export interface ReleaseArtifacts {
  bundles: BundleInfo[];
  releaseFiles: { id: number; name: string; dist: string | null; size: number; sha1: string; dateCreated: string }[];
}

export interface ReleaseIssue {
  id: number;
  shortId: string;
  title: string;
  culprit: string;
  level: string;
  status: string;
  count: number;
  firstSeen: string;
  lastSeen: string;
  firstRelease: string | null;
  /** Only for `kind=regressed`. */
  regressedAt: string | null;
  project: string;
}

export interface SuspectCommit extends CommitSummary {
  release: string | null;
  score: number;
  files: { filename: string; type: "A" | "M" | "D"; functions: string[] }[];
}

export interface ResolveNextState {
  pending: boolean;
  currentRelease: string | null;
  createdAt: string | null;
  createdBy: { id: number; email: string; name: string } | null;
  resolvedIn: string | null;
  resolvedAt: string | null;
}

export interface FrameInfo {
  symbolicated: boolean;
  sourcemap: string | null;
  resolvedWith: string | null;
  image: string | null;
}

export interface Symbolication {
  eventId: string;
  hasRawStacktrace: boolean;
  exceptions: (Omit<ExceptionValue, "stacktrace"> & {
    rawStacktrace: { frames: Frame[] } | null;
    frames: (FrameInfo | null)[];
  })[];
  images: { type: string; debugId: string | null; codeFile: string | null; imageAddr: string | null }[];
  errors: ({ type: string } & Record<string, unknown>)[];
}

export interface DebugFileInfo {
  id: number;
  debugId: string;
  codeId: string | null;
  objectName: string;
  cpuName: string | null;
  kind: string;
  features: string[];
  size: number;
  sha1: string;
  dateCreated: string;
  releases: string[];
}

export interface ApiToken {
  id: number;
  name: string;
  scopes: string[];
  tokenLastChars: string;
  createdAt: string;
  lastUsedAt: string | null;
  expiresAt?: string | null;
  createdBy?: { id: number; email: string; name: string } | null;
  /** Only present in the creation response. */
  token?: string;
}

const e = encodeURIComponent;
const orgPath = (org: string) => `/api/orgs/${e(org)}`;
const projPath = (org: string, project: string) => `${orgPath(org)}/projects/${e(project)}`;
const relPath = (org: string, version: string) => `${orgPath(org)}/releases/${e(version)}`;

function qs(params: Record<string, string | number | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export const releasesApi = {
  list: (org: string, project: string, query: string, page: number) =>
    request<Paginated<ReleaseSummary>>("GET", `${orgPath(org)}/releases${qs({ project, query, page, limit: 25 })}`),
  detail: (org: string, version: string, project: string) =>
    request<ReleaseDetail>("GET", `${relPath(org, version)}${qs({ project })}`),
  remove: (org: string, version: string) => request<void>("DELETE", relPath(org, version)),
  commits: (org: string, version: string, page: number) =>
    request<Paginated<CommitSummary>>("GET", `${relPath(org, version)}/commits${qs({ page })}`),
  deploys: (org: string, version: string) => request<DeployInfo[]>("GET", `${relPath(org, version)}/deploys`),
  artifacts: (org: string, version: string) => request<ReleaseArtifacts>("GET", `${relPath(org, version)}/artifacts`),
  issues: (org: string, version: string, project: string, kind: "new" | "regressed" = "new") =>
    request<ReleaseIssue[]>("GET", `${relPath(org, version)}/issues${qs({ project, kind })}`),

  suspectCommits: (org: string, project: string, issueId: number) =>
    request<{ releases: string[]; commits: SuspectCommit[] }>(
      "GET",
      `${projPath(org, project)}/issues/${issueId}/suspect-commits`,
    ),
  resolveNext: (org: string, project: string, issueId: number) =>
    request<ResolveNextState>("GET", `${projPath(org, project)}/issues/${issueId}/resolve-in-next-release`),
  setResolveNext: (org: string, project: string, issueId: number) =>
    request<ResolveNextState>("POST", `${projPath(org, project)}/issues/${issueId}/resolve-in-next-release`),
  cancelResolveNext: (org: string, project: string, issueId: number) =>
    request<void>("DELETE", `${projPath(org, project)}/issues/${issueId}/resolve-in-next-release`),

  symbolication: (org: string, project: string, eventId: string) =>
    request<Symbolication>("GET", `${projPath(org, project)}/events/${e(eventId)}/symbolication`),
  debugFiles: (org: string, project: string, query: string, kind: string, page: number) =>
    request<Paginated<DebugFileInfo>>("GET", `${projPath(org, project)}/debug-files${qs({ query, kind, page })}`),
  deleteDebugFile: (org: string, project: string, id: number) =>
    request<void>("DELETE", `${projPath(org, project)}/debug-files/${id}`),
  bundles: (org: string, project: string, page: number) =>
    request<Paginated<BundleInfo>>("GET", `${projPath(org, project)}/artifact-bundles${qs({ page })}`),
  deleteBundle: (org: string, project: string, id: number) =>
    request<void>("DELETE", `${projPath(org, project)}/artifact-bundles/${id}`),

  userTokens: () => request<{ tokens: ApiToken[]; availableScopes: string[] }>("GET", "/api/me/api-tokens"),
  createUserToken: (name: string, scopes: string[], expiresInDays: number | null) =>
    request<ApiToken>("POST", "/api/me/api-tokens", { body: { name, scopes, expiresInDays } }),
  deleteUserToken: (id: number) => request<void>("DELETE", `/api/me/api-tokens/${id}`),
  orgTokens: (org: string) => request<ApiToken[]>("GET", `${orgPath(org)}/auth-tokens`),
  createOrgToken: (org: string, name: string) =>
    request<ApiToken>("POST", `${orgPath(org)}/auth-tokens`, { body: { name } }),
  deleteOrgToken: (org: string, id: number) => request<void>("DELETE", `${orgPath(org)}/auth-tokens/${id}`),
};

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export const SCOPE_LABEL: Record<string, string> = {
  "org:read": "Leer la organización",
  "org:write": "Modificar la organización",
  "project:read": "Leer proyectos",
  "project:write": "Modificar proyectos",
  "project:releases": "Releases, source maps y símbolos",
  "event:read": "Leer issues y eventos",
  "event:write": "Cambiar el estado de issues",
  "member:read": "Leer miembros",
  "org:ci": "CI: releases, source maps y símbolos",
};
