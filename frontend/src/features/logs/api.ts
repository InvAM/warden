// Typed calls for the logs feature (docs/features/logs.md).
import { request } from "../../api";

export type Severity = "trace" | "debug" | "info" | "warn" | "error" | "fatal" | "unknown";
export const SEVERITIES: Severity[] = ["fatal", "error", "warn", "info", "debug", "trace", "unknown"];

export type Period = "5m" | "15m" | "1h" | "6h" | "24h" | "7d" | "14d" | "30d";

export interface LogFilters {
  /** LogQL subset: `{app="api"} |= "error" | json | status >= 500`. */
  query?: string;
  /** Case-insensitive substring. */
  search?: string;
  severity?: Severity[];
  traceId?: string;
  environment?: string;
  period?: Period;
  /** ISO 8601; when set, overrides `period`. */
  start?: string;
  end?: string;
}

export interface LogEntry {
  id: string;
  cursor: string;
  timestamp: string;
  receivedAt: string;
  severity: Severity;
  severityNumber: number;
  body: string;
  truncated: boolean;
  labels: Record<string, string>;
  attributes: Record<string, unknown>;
  /** Fields extracted by `| json` / `| logfmt` (only when the query has a parser stage). */
  extracted?: Record<string, unknown>;
  traceId: string | null;
  spanId: string | null;
  environment: string | null;
  release: string | null;
  source: "sentry" | "loki" | "otlp";
  streamId: number;
}

export interface RangeMeta {
  start: string;
  end: string;
  period: Period | null;
}

export interface SearchResult extends RangeMeta {
  results: LogEntry[];
  nextCursor: string | null;
  scanned: number;
  partial: boolean;
}

export interface Histogram extends RangeMeta {
  bucketSeconds: number;
  buckets: { t: string; total: number; counts: Partial<Record<Severity, number>> }[];
  total: number;
  partial: boolean;
}

export interface LabelSummary extends RangeMeta {
  labels: { name: string; valueCount: number; values: { value: string; count: number }[] }[];
  severities: { severity: Severity; count: number }[];
  streamCount: number;
}

export interface TailResult {
  results: LogEntry[];
  lastId: string;
  more: boolean;
}

export interface ContextResult {
  entry: LogEntry;
  before: LogEntry[];
  after: LogEntry[];
}

export interface LimitValues {
  retentionDays: number;
  dailyQuotaMb: number;
  rateLimitPerMinute: number;
  maxStreams: number;
}

export interface LogSettings {
  /** Public URL of this Warden (WARDEN_PUBLIC_URL). */
  wardenUrl?: string;
  lokiPushUrl: string;
  otlpLogsUrl: string;
  /** Base URL of the Warden agent files (`warden_agent.py`, `warden-agent.service`, ...). */
  agentUrl?: string;
  agentVersion?: string | null;
  projectId: number;
  publicKey: string | null;
  retentionDays: number | null;
  dailyQuotaMb: number | null;
  rateLimitPerMinute: number | null;
  maxStreams: number | null;
  effective: LimitValues;
  defaults: LimitValues & { maxRetentionDays: number };
  limits: {
    maxLabelsPerStream: number;
    maxLabelNameLength: number;
    maxLabelValueLength: number;
    maxLineBytes: number;
    maxAttributes: number;
    maxLinesPerRequest: number;
  };
}

export type LogSettingsUpdate = Partial<Pick<LogSettings, "retentionDays" | "dailyQuotaMb" | "rateLimitPerMinute" | "maxStreams">>;

export interface DayStat {
  date: string;
  acceptedLines: number;
  acceptedBytes: number;
  droppedQuota: number;
  droppedRate: number;
  droppedCardinality: number;
  droppedInvalid: number;
  droppedScrub: number;
  scrubbedLines: number;
}

export interface LogUsage {
  today: DayStat;
  days: DayStat[];
  quotaBytes: number;
  streamCount: number;
  maxStreams: number;
  retentionDays: number;
}

const e = encodeURIComponent;
const base = (org: string, project: string) => `/api/orgs/${e(org)}/projects/${e(project)}/logs`;

function qs(filters: LogFilters, extra: Record<string, string | number | undefined | null> = {}): string {
  const sp = new URLSearchParams();
  const set = (k: string, v: string | number | undefined | null) => {
    if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  };
  set("query", filters.query?.trim());
  set("search", filters.search?.trim());
  set("severity", filters.severity?.length ? filters.severity.join(",") : undefined);
  set("traceId", filters.traceId);
  set("environment", filters.environment);
  if (filters.start) {
    set("start", filters.start);
    set("end", filters.end);
  } else {
    set("period", filters.period);
  }
  for (const [k, v] of Object.entries(extra)) set(k, v);
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export const logsApi = {
  search: (org: string, project: string, filters: LogFilters, opts: { cursor?: string | null; limit?: number } = {}, signal?: AbortSignal) =>
    request<SearchResult>("GET", `${base(org, project)}${qs(filters, { cursor: opts.cursor, limit: opts.limit })}`, { signal }),
  histogram: (org: string, project: string, filters: LogFilters, signal?: AbortSignal) =>
    request<Histogram>("GET", `${base(org, project)}/histogram${qs(filters)}`, { signal }),
  labels: (org: string, project: string, filters: Pick<LogFilters, "period" | "start" | "end">) =>
    request<LabelSummary>("GET", `${base(org, project)}/labels${qs(filters)}`),
  tail: (org: string, project: string, filters: LogFilters, afterId?: string | null) =>
    request<TailResult>("GET", `${base(org, project)}/tail${qs({ ...filters, period: undefined, start: undefined, end: undefined }, { afterId })}`),
  context: (org: string, project: string, id: string, around = 15) =>
    request<ContextResult>("GET", `${base(org, project)}/${e(id)}/context?before=${around}&after=${around}`),
  settings: (org: string, project: string) => request<LogSettings>("GET", `${base(org, project)}/settings`),
  updateSettings: (org: string, project: string, body: LogSettingsUpdate) =>
    request<LogSettings>("PUT", `${base(org, project)}/settings`, { body }),
  usage: (org: string, project: string, days = 14) => request<LogUsage>("GET", `${base(org, project)}/usage?days=${days}`),
};
