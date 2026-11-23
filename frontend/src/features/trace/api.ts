// Trazabilidad: the activity feed and the whole scenario of one item (docs/features/traceability.md).
import { request, type EventDetail } from "../../api";
import type { Period, Trace } from "../performance/api";

export interface Suggestion {
  id: string;
  severity: "info" | "warn";
  title: string;
  detail: string;
  /** "trace": seen in the stack trace; "repo": measured on the real file of the linked repository. */
  source: "trace" | "repo";
  file?: string;
  line?: number;
  function?: string;
  lines?: number;
  limit?: number;
  exact?: boolean;
  url?: string;
  repository?: string;
}

export interface ActivityItem {
  type: "operation" | "error";
  id: string;
  name: string;
  kind: "ai" | "normal" | "error";
  status: "ok" | "error";
  timestamp: string;
  environment: string;
  release: string | null;
  traceId?: string;
  op?: string;
  durationMs?: number;
  errorCount?: number;
  issueId?: number;
  level?: string;
  /** HTTP method of the request (GET, POST…), when there was one. */
  method?: string | null;
  /** AI operations: what their agent runs did. */
  ai?: {
    runId: number;
    agents: string[];
    models: string[];
    llmCalls: number;
    toolCalls: number;
    totalTokens: number;
    negative: boolean;
  } | null;
}

export interface ActivityFilters {
  q: string;
  status: "" | "ok" | "error";
  kind: "" | "ai" | "normal" | "error";
  period: Period;
  /** Only AI operations someone marked with a thumbs-down. */
  negative?: boolean;
  /** HTTP method (GET, POST, DELETE…). */
  method?: string;
}

/** What was said in one AI step. Messages come as the SDK sent them (already through the privacy rules). */
export interface AiContent {
  system?: unknown;
  input?: unknown;
  output?: unknown;
  tools?: unknown;
  toolCalls?: unknown;
  toolInput?: unknown;
  toolOutput?: unknown;
  truncated?: boolean;
}

export type ScenarioError = EventDetail & {
  suggestions: Suggestion[];
  spanId: string | null;
  projectSlug: string;
  shortId: string | null;
  issueStatus: string | null;
};

export interface ScenarioRun {
  id: number;
  projectSlug: string;
  name: string;
  spanId: string;
  isFailure: boolean;
  llmCalls: number;
  toolCalls: number;
  totalTokens: number;
  durationMs: number;
}

export interface ScenarioLog {
  id: number;
  timestamp: string;
  severity: string;
  body: string;
  spanId: string | null;
  projectSlug: string;
}

export interface ScenarioReplay {
  replayId: string;
  projectSlug: string;
  startedAt: string;
  finishedAt: string;
  url: string;
  errorCount: number;
}

export interface Scenario {
  focus: { type: "operation" | "error"; id: string; name: string; spanId?: string };
  traceId: string | null;
  trace: Trace | null;
  runs: ScenarioRun[];
  errors: ScenarioError[];
  logs: ScenarioLog[];
  replays: ScenarioReplay[];
}

export interface RepoQuality {
  available: boolean;
  reason?: "no_mapping" | "no_match";
  files: { path: string; repository: string; lines: number; url: string }[];
  suggestions: Suggestion[];
}

const e = encodeURIComponent;
const base = (org: string, project: string) => `/api/orgs/${e(org)}/projects/${e(project)}`;

export const traceApi = {
  activity: (org: string, project: string, f: ActivityFilters, before?: string) => {
    const sp = new URLSearchParams({ period: f.period, limit: "40" });
    if (f.q) sp.set("q", f.q);
    if (f.status) sp.set("status", f.status);
    if (f.kind) sp.set("kind", f.kind);
    if (f.negative) sp.set("feedback", "negative");
    if (f.method) sp.set("method", f.method);
    if (before) sp.set("before", before);
    return request<{ results: ActivityItem[]; next: string | null }>("GET", `${base(org, project)}/performance/activity?${sp}`);
  },
  scenario: (org: string, project: string, type: "operation" | "error", id: string) =>
    request<Scenario>("GET", `${base(org, project)}/performance/activity/${type === "error" ? "errors" : "operations"}/${e(id)}`),
  aiContent: (org: string, project: string, traceId: string, spanId: string) =>
    request<{ stored: boolean; content: AiContent | null }>(
      "GET",
      `${base(org, project)}/performance/ai/content?trace=${e(traceId)}&span=${e(spanId)}`,
    ),
  aiStorage: (org: string, project: string) =>
    request<{ storeAiContent: boolean }>("GET", `${base(org, project)}/performance/settings`),
  setAiStorage: (org: string, project: string, storeAiContent: boolean) =>
    request<{ storeAiContent: boolean }>("PUT", `${base(org, project)}/performance/settings`, { body: { storeAiContent } }),
  repoQuality: (org: string, project: string, eventId: string) =>
    request<RepoQuality>("GET", `${base(org, project)}/code-quality?eventId=${e(eventId)}`),
};
