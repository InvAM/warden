// Typed calls for performance, traces and the IA page (docs/features/performance.md).
import { request } from "../../api";

export type Period = "1h" | "24h" | "7d" | "14d";

export interface PerfFilters {
  period: Period;
  environment?: string;
  release?: string;
  /** `key:value` transaction tag filters (e.g. `store_id:tienda-42`). */
  tags?: string[];
}

export interface WindowMeta {
  period: Period;
  start: string;
  end: string;
  bucketSeconds: number;
}

export interface Stats {
  count: number;
  tpm: number | null;
  avg: number | null;
  max: number | null;
  p50: number | null;
  p75: number | null;
  p95: number | null;
  p99: number | null;
  failureRate: number | null;
  apdex: number | null;
  users: number;
}

export interface TransactionGroup extends Stats {
  name: string;
  op: string;
  lastSeen: string;
}

export interface TransactionList extends WindowMeta {
  apdexThreshold: number;
  totals: Stats;
  results: TransactionGroup[];
  total: number;
  page: number;
  pages: number;
}

export interface SeriesPoint {
  t: string;
  count: number;
  tpm: number;
  p95: number | null;
  failureRate: number | null;
}

export interface Sample {
  eventId: string;
  traceId: string;
  name: string;
  op: string;
  status: string;
  isFailure: boolean;
  durationMs: number;
  timestamp: string;
  environment: string;
  release: string | null;
  user: string | null;
  spanCount: number;
  breakdown: Record<string, number>;
}

export interface TransactionSummary extends WindowMeta {
  name: string;
  op: string | null;
  apdexThreshold: number;
  stats: Stats;
  histogram: { bucketMs: number; buckets: { start: number; end: number; count: number }[] };
  slowest: Sample[];
  statuses: { status: string; count: number }[];
  breakdown: { op: string; avgMs: number; share: number | null }[];
  spanGroups: {
    groupHash: string;
    op: string;
    description: string;
    count: number;
    transactions: number;
    perTransaction: number | null;
    avgMs: number;
    totalMs: number;
    avgPerTransactionMs: number;
  }[];
  tags: { key: string; total: number; topValues: { value: string; count: number }[] }[];
  sampleSize: number;
}

export interface PerfIssue {
  id: number;
  kind: string;
  title: string;
  transaction: string;
  status: "unresolved" | "resolved" | "ignored";
  firstSeen: string;
  lastSeen: string;
  count: number;
  lastTraceId: string | null;
  lastEventId: string | null;
  op: string | null;
  example: string | null;
  repeats: number | null;
  durationMs: number | null;
}

export interface TraceTransaction {
  eventId: string;
  projectId: number;
  projectSlug: string;
  name: string;
  op: string;
  status: string;
  isFailure: boolean;
  traceId: string;
  spanId: string;
  parentSpanId: string | null;
  startTimestamp: string;
  timestamp: string;
  durationMs: number;
  environment: string;
  release: string | null;
  tags: [string, string][];
  spanCount: number;
  spansDropped: number;
  request: { url?: string; method?: string } | null;
  /** Transaction profile recorded by the profiling feature, if any. */
  profileId?: string | null;
}

export interface TraceSpan {
  spanId: string;
  parentSpanId: string | null;
  transactionEventId: string | null;
  projectSlug: string | null;
  op: string;
  description: string;
  status: string | null;
  startTimestamp: string;
  durationMs: number;
  data: Record<string, unknown>;
}

export interface TraceError {
  eventId: string;
  issueId: number;
  shortId: string;
  projectSlug: string;
  title: string;
  culprit: string;
  level: string;
  timestamp: string;
  spanId: string | null;
}

export interface Trace {
  traceId: string;
  startTimestamp: string;
  timestamp: string;
  durationMs: number;
  projects: { id: number; slug: string; name: string; platform: string }[];
  transactions: TraceTransaction[];
  spans: TraceSpan[];
  errors: TraceError[];
  truncated: boolean;
}

export interface TraceMeta {
  traceId: string;
  transactionCount: number;
  errorCount: number;
  durationMs: number | null;
  root: { name: string; op: string; projectSlug: string; durationMs: number; eventId: string } | null;
}

export interface Tokens {
  inputTokens: number;
  outputTokens: number;
  cachedTokens: number;
  totalTokens: number;
}

export interface AiOverview extends WindowMeta {
  totals: Tokens & {
    runs: number;
    failedRuns: number;
    runsWithErrors: number;
    llmCalls: number;
    toolCalls: number;
    avgDurationMs: number | null;
    p50DurationMs: number | null;
    p95DurationMs: number | null;
    scores: ScoreSummary & { scoredRuns: number; negativeRuns: number };
  };
  models: (Tokens & { model: string | null; calls: number; failures: number; avgMs: number | null; p95Ms: number | null })[];
  tools: (Tokens & {
    tool: string | null;
    calls: number;
    failures: number;
    avgMs: number | null;
    p95Ms: number | null;
    llmCallsInside: number;
  })[];
  agents: (Tokens & {
    name: string;
    kind: "agent" | "transaction";
    runs: number;
    failures: number;
    llmCalls: number;
    toolCalls: number;
    avgMs: number | null;
    p95Ms: number | null;
  })[];
}

export type AiGroupBy = "model" | "tool" | "agent";

export interface AiSeries extends WindowMeta {
  groupBy: AiGroupBy;
  groups: string[];
  points: { t: string; tokens: Record<string, number>; inputTokens: number; outputTokens: number; calls: number }[];
}

export interface AgentRun extends Tokens {
  id: number;
  traceId: string;
  spanId: string;
  kind: "agent" | "transaction";
  name: string;
  transaction: string;
  transactionEventId: string;
  timestamp: string;
  durationMs: number;
  status: string | null;
  isFailure: boolean;
  errorCount: number;
  llmCalls: number;
  toolCalls: number;
  models: string[];
  tools: string[];
  environment: string;
  release: string | null;
  tags: [string, string][];
  scores: ScoreSummary;
}

/** Opinions about runs: 👍 counts values ≥ 0.5, 👎 below. */
export interface ScoreSummary {
  count: number;
  positive: number;
  negative: number;
  average: number | null;
}

export interface RunScore {
  id: number;
  /** "usuario" (default from the app), "equipo" (team review) or the app's own name (e.g. "exactitud"). */
  name: string;
  value: number;
  comment: string;
  source: "app" | "team";
  spanId: string | null;
  environment: string | null;
  author: { name: string; email: string } | null;
  mine: boolean;
  createdAt: string;
  updatedAt: string;
}

export type RunSort = "recent" | "slowest" | "tokens";

/** What a step of a run is: AI kinds come from `gen_ai.*` spans; others are the span category (http, db, cache…). */
export type StepKind = "agent" | "llm" | "tool" | "embedding" | "request" | "http" | "db" | "cache" | (string & {});

/** One span of a run, ready to draw as a node of its tree. Never carries prompt or response content. */
export interface RunStep {
  spanId: string;
  parentSpanId: string | null;
  kind: StepKind;
  op: string;
  label: string;
  /** Start relative to the start of the run. */
  offsetMs: number;
  durationMs: number;
  status: string | null;
  isFailure: boolean;
  model?: string | null;
  tool?: string | null;
  agent?: string | null;
  operation?: string | null;
  inputTokens?: number;
  outputTokens?: number;
  cachedTokens?: number;
  reasoningTokens?: number;
  totalTokens?: number;
  countsTokens?: boolean;
  finishReason?: string | null;
  ttftMs?: number | null;
  streaming?: boolean | null;
  temperature?: number | null;
}

export interface RunError {
  eventId: string;
  issueId: number;
  projectSlug: string;
  title: string;
  level: string;
  timestamp: string;
  spanId: string | null;
}

export interface AgentRunDetail extends AgentRun {
  steps: RunStep[];
  stepsTruncated: boolean;
  rootSpanId: string;
  errors: RunError[];
  scoreList: RunScore[];
}

const e = encodeURIComponent;
const base = (org: string, project: string) => `/api/orgs/${e(org)}/projects/${e(project)}/performance`;

function qs(params: Record<string, string | number | boolean | string[] | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (Array.isArray(v)) v.forEach((x) => sp.append(k, x));
    else if (v !== undefined && v !== null && v !== "" && v !== false) sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

const filterParams = (f: PerfFilters) => ({ period: f.period, environment: f.environment, release: f.release, tag: f.tags });

export const perfApi = {
  transactions: (org: string, project: string, f: PerfFilters, extra: { sort?: string; order?: string; page?: number; query?: string } = {}) =>
    request<TransactionList>("GET", `${base(org, project)}/transactions${qs({ ...filterParams(f), ...extra })}`),
  series: (org: string, project: string, f: PerfFilters, transaction?: string) =>
    request<WindowMeta & { points: SeriesPoint[] }>("GET", `${base(org, project)}/series${qs({ ...filterParams(f), transaction })}`),
  summary: (org: string, project: string, f: PerfFilters, transaction: string) =>
    request<TransactionSummary>("GET", `${base(org, project)}/summary${qs({ ...filterParams(f), transaction })}`),
  samples: (org: string, project: string, f: PerfFilters, transaction: string, sort = "-duration", page = 1) =>
    request<{ results: Sample[]; total: number; page: number; pages: number }>(
      "GET",
      `${base(org, project)}/events${qs({ ...filterParams(f), transaction, sort, page })}`,
    ),
  filters: (org: string, project: string) =>
    request<{ environments: string[]; releases: string[] }>("GET", `${base(org, project)}/filters`),
  tagKeys: (org: string, project: string, period: Period) =>
    request<{ keys: { key: string; count: number }[] }>("GET", `${base(org, project)}/tags${qs({ period })}`),
  tagValues: (org: string, project: string, period: Period, key: string) =>
    request<{ key: string; values: { value: string; count: number }[] }>("GET", `${base(org, project)}/tags${qs({ period, key })}`),
  issues: (org: string, project: string, status = "unresolved") =>
    request<{ results: PerfIssue[]; total: number; page: number; pages: number; counts: Record<string, number> }>(
      "GET",
      `${base(org, project)}/issues${qs({ status })}`,
    ),
  updateIssue: (org: string, project: string, id: number, status: PerfIssue["status"]) =>
    request<PerfIssue>("PATCH", `${base(org, project)}/issues/${id}`, { body: { status } }),
  trace: (org: string, traceId: string) => request<Trace>("GET", `/api/orgs/${e(org)}/traces/${e(traceId)}`),
  traceMeta: (org: string, traceId: string) => request<TraceMeta>("GET", `/api/orgs/${e(org)}/traces/${e(traceId)}/meta`),
  aiOverview: (org: string, project: string, f: PerfFilters) =>
    request<AiOverview>("GET", `${base(org, project)}/ai/overview${qs(filterParams(f))}`),
  aiSeries: (org: string, project: string, f: PerfFilters, groupBy: AiGroupBy) =>
    request<AiSeries>("GET", `${base(org, project)}/ai/series${qs({ ...filterParams(f), groupBy })}`),
  aiRuns: (org: string, project: string, f: PerfFilters, opts: { sort: RunSort; failed?: boolean; negative?: boolean; page?: number }) =>
    request<WindowMeta & { results: AgentRun[]; total: number; page: number; pages: number }>(
      "GET",
      `${base(org, project)}/ai/runs${qs({ ...filterParams(f), sort: opts.sort, failed: opts.failed ? "1" : undefined, feedback: opts.negative ? "negative" : undefined, page: opts.page })}`,
    ),
  aiRun: (org: string, project: string, id: number | string) =>
    request<AgentRunDetail>("GET", `${base(org, project)}/ai/runs/${e(String(id))}`),
  reviewRun: (org: string, project: string, id: number, body: { value: number; comment?: string }) =>
    request<RunScore>("POST", `${base(org, project)}/ai/runs/${id}/scores`, { body }),
  deleteReview: (org: string, project: string, id: number, scoreId: number) =>
    request<void>("DELETE", `${base(org, project)}/ai/runs/${id}/scores/${scoreId}`),
};
