import type { MembersResponse } from "../../api";
import { pickableMembers } from "../access/people";
// Typed calls for the issue workflow API (docs/features/issues-workflow.md).
import { request, type IssueDetail, type IssueSort, type IssueStatus, type IssueSummary, type Member, type Paginated, type User } from "../../api";

export type WorkflowUser = Pick<User, "id" | "email" | "name" | "picture">;

/** Extra fields the backend adds to every IssueSummary / IssueDetail. */
export interface WorkflowFields {
  assignedTo: WorkflowUser | null;
  isBookmarked: boolean;
  isSubscribed: boolean;
  numComments: number;
}

export type WorkflowIssue = IssueSummary & Partial<WorkflowFields>;
export type WorkflowIssueDetail = IssueDetail & Partial<WorkflowFields>;

export type ActivityKind =
  | "first_seen"
  | "regression"
  | "set_resolved"
  | "set_unresolved"
  | "set_ignored"
  | "assigned"
  | "unassigned"
  | "note"
  | "merge"
  | "unmerge"
  | "unmerge_from";

export interface IssueBrief {
  id: number;
  shortId: string;
  title: string;
}

export interface Activity {
  id: number;
  kind: ActivityKind | (string & {});
  user: WorkflowUser | null;
  data: {
    text?: string;
    eventId?: string;
    assignee?: WorkflowUser | null;
    previous?: WorkflowUser | null;
    issues?: (IssueBrief & { fingerprint: string; count: number })[];
    newIssue?: IssueBrief | null;
    source?: IssueBrief;
    hashes?: string[];
    events?: number;
  };
  createdAt: string;
  editedAt: string | null;
}

export interface IssueHash {
  hash: string;
  isPrimary: boolean;
  eventCount: number;
  lastSeen: string | null;
  latestEventId: string | null;
  title: string | null;
}

export type SearchVisibility = "owner" | "organization";

export interface SavedSearch {
  id: number;
  name: string;
  query: string;
  sort: IssueSort;
  visibility: SearchVisibility;
  allProjects: boolean;
  owner: WorkflowUser | null;
  isOwn: boolean;
  canEdit: boolean;
  createdAt: string;
}

export interface SavedSearchInput {
  name: string;
  query: string;
  sort?: IssueSort;
  visibility?: SearchVisibility;
  allProjects?: boolean;
}

export interface PinnedSearch {
  query: string;
  sort: IssueSort;
}

export interface RecentSearch {
  query: string;
  lastUsed: string;
}

export interface SearchTag {
  key: string;
  count: number;
  values: string[];
}

export interface IssueUpdate {
  status?: IssueStatus;
  /** User id or email; null unassigns. */
  assignedTo?: number | string | null;
  isBookmarked?: boolean;
  isSubscribed?: boolean;
}

const e = encodeURIComponent;
const projPath = (org: string, project: string) => `/api/orgs/${e(org)}/projects/${e(project)}`;
const issuePath = (org: string, project: string, id: number | string) => `${projPath(org, project)}/issues/${e(String(id))}`;

export const wfApi = {
  updateIssue: (org: string, project: string, id: number | string, body: IssueUpdate) =>
    request<WorkflowIssueDetail>("PATCH", issuePath(org, project, id), { body }),
  bulkUpdate: (org: string, project: string, ids: number[], body: IssueUpdate) =>
    request<{ updated: number }>("PATCH", `${projPath(org, project)}/issues`, { body: { ids, ...body } }),

  activity: (org: string, project: string, id: number | string, page = 1) =>
    request<Paginated<Activity>>("GET", `${issuePath(org, project, id)}/activity?page=${page}&limit=100`),
  addComment: (org: string, project: string, id: number | string, text: string) =>
    request<Activity>("POST", `${issuePath(org, project, id)}/comments`, { body: { text } }),
  editComment: (org: string, project: string, id: number | string, commentId: number, text: string) =>
    request<Activity>("PATCH", `${issuePath(org, project, id)}/comments/${commentId}`, { body: { text } }),
  deleteComment: (org: string, project: string, id: number | string, commentId: number) =>
    request<void>("DELETE", `${issuePath(org, project, id)}/comments/${commentId}`),

  merge: (org: string, project: string, ids: number[], primaryId?: number) =>
    request<{ primaryId: number; shortId: string; merged: number }>("POST", `${projPath(org, project)}/issues/merge`, {
      body: { ids, primaryId },
    }),
  hashes: (org: string, project: string, id: number | string) =>
    request<{ results: IssueHash[] }>("GET", `${issuePath(org, project, id)}/hashes`),
  unmerge: (org: string, project: string, id: number | string, hashes: string[]) =>
    request<{ newIssueId: number | null; shortId: string | null; moved: number }>(
      "POST",
      `${issuePath(org, project, id)}/unmerge`,
      { body: { hashes } },
    ),

  savedSearches: (org: string, project: string) => request<SavedSearch[]>("GET", `${projPath(org, project)}/saved-searches`),
  createSavedSearch: (org: string, project: string, body: SavedSearchInput) =>
    request<SavedSearch>("POST", `${projPath(org, project)}/saved-searches`, { body }),
  updateSavedSearch: (org: string, project: string, id: number, body: Partial<SavedSearchInput>) =>
    request<SavedSearch>("PATCH", `${projPath(org, project)}/saved-searches/${id}`, { body }),
  deleteSavedSearch: (org: string, project: string, id: number) =>
    request<void>("DELETE", `${projPath(org, project)}/saved-searches/${id}`),
  pinned: (org: string, project: string) =>
    request<{ pinned: PinnedSearch | null }>("GET", `${projPath(org, project)}/pinned-search`),
  pin: (org: string, project: string, body: PinnedSearch) =>
    request<{ pinned: PinnedSearch }>("PUT", `${projPath(org, project)}/pinned-search`, { body }),
  unpin: (org: string, project: string) => request<void>("DELETE", `${projPath(org, project)}/pinned-search`),
  recent: (org: string, project: string) => request<RecentSearch[]>("GET", `${projPath(org, project)}/recent-searches`),
  addRecent: (org: string, project: string, query: string) =>
    request<{ query: string }>("POST", `${projPath(org, project)}/recent-searches`, { body: { query } }),
  clearRecent: (org: string, project: string) => request<void>("DELETE", `${projPath(org, project)}/recent-searches`),
  searchTags: (org: string, project: string) => request<SearchTag[]>("GET", `${projPath(org, project)}/search-tags`),
};

// ---------------------------------------------------------------- org members (cached per org)

const membersCache = new Map<string, Promise<Member[]>>();

export function loadMembers(org: string, refresh = false): Promise<Member[]> {
  let p = membersCache.get(org);
  if (!p || refresh) {
    p = request<MembersResponse>("GET", `/api/orgs/${e(org)}/members`).then((r) => pickableMembers(r, ["admin"]));
    p.catch(() => membersCache.delete(org));
    membersCache.set(org, p);
  }
  return p;
}

export const displayName = (u: Pick<WorkflowUser, "name" | "email"> | null | undefined) =>
  u ? u.name || u.email.split("@")[0] : "Warden";
