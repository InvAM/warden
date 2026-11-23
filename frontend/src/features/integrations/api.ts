// Typed calls for the integrations API (docs/features/integrations.md).
import { request, type Frame } from "../../api";

export type ProviderKey = "github" | "jira";

export interface Integration {
  id: number;
  provider: ProviderKey;
  name: string;
  status: "active" | "error";
  lastError: string | null;
  createdAt: string;
  updatedAt: string;
  createdBy: string | null;
  config: { login?: string; auth?: string; siteUrl?: string; email?: string };
  /** Admins only (GitHub). */
  webhookUrl?: string;
  hasWebhookSecret?: boolean;
  /** Only in the response that generated it. */
  webhookSecret?: string;
}

export interface RemoteRepo {
  fullName: string;
  url: string;
  defaultBranch: string;
  private: boolean;
  description: string;
  added: boolean;
}

export interface Repository {
  id: number;
  provider: ProviderKey;
  fullName: string;
  url: string;
  defaultBranch: string;
  private: boolean;
  projects: string[];
  createdAt: string;
}

export interface CodeMapping {
  id: number;
  repository: { id: number; fullName: string };
  stackRoot: string;
  sourceRoot: string;
  branch: string;
  createdAt: string;
}

export interface CodeMappingInput {
  repositoryId: number;
  stackRoot: string;
  sourceRoot: string;
  branch: string;
}

export interface FrameLink {
  url: string;
  provider: ProviderKey;
  repository: string;
  path: string;
  branch: string;
  mappingId: number;
}

export interface ExternalIssue {
  id: number;
  provider: ProviderKey;
  key: string;
  title: string;
  url: string;
  repo: string | null;
  status: string | null;
  closed: boolean;
  statusCheckedAt: string | null;
  createdAt: string;
  createdBy: string | null;
  connected: boolean;
}

export interface ExternalIssueInput {
  provider: ProviderKey;
  action: "create" | "link";
  title?: string;
  body?: string;
  repositoryId?: number;
  labels?: string[];
  assignee?: string;
  projectKey?: string;
  issueTypeId?: string;
  reference?: string;
}

const e = encodeURIComponent;
const orgPath = (org: string) => `/api/orgs/${e(org)}`;
const projPath = (org: string, project: string) => `${orgPath(org)}/projects/${e(project)}`;
const issuePath = (org: string, project: string, id: number) => `${projPath(org, project)}/issues/${id}/external-issues`;

export const integrationsApi = {
  list: (org: string) => request<Integration[]>("GET", `${orgPath(org)}/integrations`),
  connectGitHub: (org: string, token: string) =>
    request<Integration>("POST", `${orgPath(org)}/integrations/github`, { body: { token, auth: "pat" } }),
  connectJira: (org: string, siteUrl: string, email: string, apiToken: string) =>
    request<Integration>("POST", `${orgPath(org)}/integrations/jira`, { body: { siteUrl, email, apiToken } }),
  disconnect: (org: string, id: number) => request<void>("DELETE", `${orgPath(org)}/integrations/${id}`),
  regenerateWebhookSecret: (org: string, id: number) =>
    request<{ webhookUrl: string; webhookSecret: string }>("POST", `${orgPath(org)}/integrations/${id}/webhook-secret`),

  remoteRepos: (org: string, query = "") =>
    request<RemoteRepo[]>("GET", `${orgPath(org)}/integrations/github/repos${query ? `?query=${e(query)}` : ""}`),
  repositories: (org: string) => request<Repository[]>("GET", `${orgPath(org)}/repositories`),
  addRepository: (org: string, fullName: string) =>
    request<Repository>("POST", `${orgPath(org)}/repositories`, { body: { fullName } }),
  removeRepository: (org: string, id: number) => request<void>("DELETE", `${orgPath(org)}/repositories/${id}`),
  repositoryMeta: (org: string, id: number) =>
    request<{ labels: string[]; assignees: string[] }>("GET", `${orgPath(org)}/repositories/${id}/meta`),

  jiraProjects: (org: string) =>
    request<{ id: string; key: string; name: string }[]>("GET", `${orgPath(org)}/integrations/jira/projects`),
  jiraIssueTypes: (org: string, projectKey: string) =>
    request<{ id: string; name: string }[]>("GET", `${orgPath(org)}/integrations/jira/projects/${e(projectKey)}/issue-types`),

  projectRepositories: (org: string, project: string) =>
    request<Repository[]>("GET", `${projPath(org, project)}/repositories`),
  linkProjectRepository: (org: string, project: string, repositoryId: number) =>
    request<Repository>("POST", `${projPath(org, project)}/repositories`, { body: { repositoryId } }),
  unlinkProjectRepository: (org: string, project: string, id: number) =>
    request<void>("DELETE", `${projPath(org, project)}/repositories/${id}`),
  codeMappings: (org: string, project: string) => request<CodeMapping[]>("GET", `${projPath(org, project)}/code-mappings`),
  createCodeMapping: (org: string, project: string, body: CodeMappingInput) =>
    request<CodeMapping>("POST", `${projPath(org, project)}/code-mappings`, { body }),
  updateCodeMapping: (org: string, project: string, id: number, body: CodeMappingInput) =>
    request<CodeMapping>("PUT", `${projPath(org, project)}/code-mappings/${id}`, { body }),
  deleteCodeMapping: (org: string, project: string, id: number) =>
    request<void>("DELETE", `${projPath(org, project)}/code-mappings/${id}`),
  resolveFrames: (org: string, project: string, frames: Pick<Frame, "filename" | "absPath" | "lineno" | "inApp">[]) =>
    request<{ links: (FrameLink | null)[] }>("POST", `${projPath(org, project)}/code-mappings/resolve`, { body: { frames } }),

  externalIssues: (org: string, project: string, issueId: number, refresh = false) =>
    request<ExternalIssue[]>("GET", `${issuePath(org, project, issueId)}${refresh ? "?refresh=1" : ""}`),
  prefill: (org: string, project: string, issueId: number, provider: ProviderKey) =>
    request<{ title: string; body: string }>("GET", `${issuePath(org, project, issueId)}/prefill?provider=${provider}`),
  createExternalIssue: (org: string, project: string, issueId: number, body: ExternalIssueInput) =>
    request<ExternalIssue>("POST", issuePath(org, project, issueId), { body }),
  unlinkExternalIssue: (org: string, project: string, issueId: number, linkId: number) =>
    request<void>("DELETE", `${issuePath(org, project, issueId)}/${linkId}`),
};

// ---------------------------------------------------------------------------------------------
// Small shared caches so every stack frame / issue header does not refetch the same data.

const integrationCache = new Map<string, Promise<Integration[]>>();

/** Connected integrations of an org (cached for the page lifetime; `invalidateIntegrations` after changes). */
export function cachedIntegrations(org: string): Promise<Integration[]> {
  let p = integrationCache.get(org);
  if (!p) {
    p = integrationsApi.list(org).catch((err) => {
      integrationCache.delete(org);
      throw err;
    });
    integrationCache.set(org, p);
  }
  return p;
}

export function invalidateIntegrations(org: string) {
  integrationCache.delete(org);
  frameCache.clear();
}

type FrameReq = { frame: Frame; resolve: (link: FrameLink | null) => void };
const MAX_BATCH = 400; // server accepts up to 500 frames per call
const frameCache = new Map<string, Promise<FrameLink | null>>();
const pending = new Map<string, FrameReq[]>();

/** Resolve a frame to a source link; requests made in the same tick are batched into one POST. */
export function resolveFrameLink(org: string, project: string, frame: Frame): Promise<FrameLink | null> {
  const scope = `${org}/${project}`;
  const key = `${scope}|${frame.filename}|${frame.absPath}|${frame.lineno}|${frame.inApp}`;
  const cached = frameCache.get(key);
  if (cached) return cached;
  const promise = new Promise<FrameLink | null>((resolve) => {
    const queue = pending.get(scope);
    if (queue) {
      queue.push({ frame, resolve });
      return;
    }
    pending.set(scope, [{ frame, resolve }]);
    window.setTimeout(() => {
      const all = pending.get(scope) ?? [];
      pending.delete(scope);
      for (let start = 0; start < all.length; start += MAX_BATCH) {
        const batch = all.slice(start, start + MAX_BATCH);
        integrationsApi
          .resolveFrames(
            org,
            project,
            batch.map((r) => ({ filename: r.frame.filename, absPath: r.frame.absPath, lineno: r.frame.lineno, inApp: r.frame.inApp })),
          )
          .then(
            ({ links }) => batch.forEach((r, i) => r.resolve(links[i] ?? null)),
            () => batch.forEach((r) => r.resolve(null)),
          );
      }
    }, 0);
  });
  frameCache.set(key, promise);
  return promise;
}

// Lets the issue action (create/link) tell the panel to reload.
type Listener = (issueId: number) => void;
const listeners = new Set<Listener>();
export function onExternalIssuesChanged(fn: Listener): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
export function notifyExternalIssuesChanged(issueId: number) {
  listeners.forEach((fn) => fn(issueId));
}
