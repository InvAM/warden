// Typed calls for profiling (docs/features/profiling.md).
import { request, type Paginated } from "../../api";

export type Period = "1h" | "24h" | "7d" | "14d";
export type ProfileKind = "transaction" | "chunk";
export type FunctionSort = "self" | "total" | "avg" | "p75" | "count" | "regression";

export interface ProfileSummary {
  profileId: string;
  kind: ProfileKind;
  platform: string;
  transaction: string;
  transactionId: string | null;
  traceId: string | null;
  profilerId: string | null;
  timestamp: string;
  durationMs: number;
  environment: string;
  release: string | null;
  sampleCount: number;
  threadCount: number;
  truncated: boolean;
  sdk: { name: string; version: string } | null;
  runtime: string | null;
  os: string | null;
  deviceArch: string | null;
}

export interface FlameFunction {
  function: string;
  package: string;
  filename: string;
  lineno: number | null;
  inApp: boolean;
  fingerprint: string;
}

/** Call-tree node: `f` function index (-1 = root), `t` total ns, `s` self ns, `n` samples, `c` children. */
export interface FlameNode {
  f: number;
  t: number;
  s: number;
  n: number;
  c: FlameNode[];
}

export interface Flamegraph {
  functions: FlameFunction[];
  root: FlameNode;
  totalNs: number;
  prunedNodes: number;
}

export interface ThreadSummary {
  id: string;
  name: string;
  samples: number;
  active: boolean;
  sdk: boolean;
}

export interface ProfileDetail extends ProfileSummary {
  activeThreadId: string | null;
  threads: ThreadSummary[];
  /** Thread shown: a thread id or "all". */
  thread: string;
  flamegraph: Flamegraph;
}

export interface AggregatedFlamegraph extends Flamegraph {
  period: Period;
  start: string;
  end: string;
  transaction: string;
  profilesTotal: number;
  profilesUsed: number;
}

export interface FunctionRef {
  fingerprint: string;
  function: string;
  package: string;
  inApp: boolean;
}

export interface FunctionRow extends FunctionRef {
  selfMs: number;
  totalMs: number;
  selfSamples: number;
  totalSamples: number;
  profiles: number;
  avgMs: number | null;
  p75Ms: number | null;
  p95Ms: number | null;
  previous: { selfMs: number; totalMs: number; profiles: number; avgMs: number | null; p75Ms: number | null } | null;
  /** Relative change of the average vs the previous period (0.25 = +25 %). */
  change: number | null;
  transactions: string[];
}

export interface FunctionsResponse {
  period: Period;
  start: string;
  end: string;
  previousStart: string;
  totalFunctions: number;
  results: FunctionRow[];
}

export interface TransactionRow {
  /** "" = continuous profiling chunks (not tied to a transaction). */
  transaction: string;
  kind: ProfileKind;
  profiles: number;
  lastSeen: string;
  avgDurationMs: number | null;
  p75DurationMs: number | null;
  p95DurationMs: number | null;
  topFunctions: (FunctionRef & { selfMs: number; totalMs: number })[];
}

export interface Filters {
  environments: string[];
  releases: string[];
}

/** Dimension filters shared by the lists. Empty strings are omitted. */
export interface ProfilingFilters {
  period?: Period;
  environment?: string;
  release?: string;
  /** `null`/undefined = any transaction; "" = continuous chunks only. */
  transaction?: string | null;
}

export interface ProfileListQuery extends ProfilingFilters {
  traceId?: string;
  transactionId?: string;
  profilerId?: string;
  kind?: ProfileKind | "";
  sort?: "timestamp" | "duration";
  page?: number;
}

function qs(params: Record<string, string | number | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null) continue;
    if (v === "" && k !== "transaction") continue;
    q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

function dims(f: ProfilingFilters) {
  return {
    period: f.period,
    environment: f.environment || undefined,
    release: f.release || undefined,
    transaction: f.transaction ?? undefined,
  };
}

const base = (org: string, project: string) =>
  `/api/orgs/${encodeURIComponent(org)}/projects/${encodeURIComponent(project)}/profiling`;

export const profilingApi = {
  profiles: (org: string, project: string, q: ProfileListQuery) =>
    request<Paginated<ProfileSummary>>(
      "GET",
      `${base(org, project)}/profiles${qs({
        ...dims(q),
        // Id lookups search the whole retention unless a period is given explicitly.
        period: q.traceId || q.transactionId || q.profilerId ? undefined : q.period,
        traceId: q.traceId,
        transactionId: q.transactionId,
        profilerId: q.profilerId,
        kind: q.kind,
        sort: q.sort,
        page: q.page,
      })}`,
    ),
  profile: (org: string, project: string, profileId: string, thread?: string) =>
    request<ProfileDetail>("GET", `${base(org, project)}/profiles/${profileId}${qs({ thread })}`),
  rawUrl: (org: string, project: string, profileId: string) => `${base(org, project)}/profiles/${profileId}/raw`,
  functions: (org: string, project: string, f: ProfilingFilters & { sort?: FunctionSort; inApp?: boolean; query?: string }) =>
    request<FunctionsResponse>(
      "GET",
      `${base(org, project)}/functions${qs({ ...dims(f), sort: f.sort, inApp: f.inApp ? "1" : undefined, query: f.query })}`,
    ),
  transactions: (org: string, project: string, f: ProfilingFilters & { query?: string }) =>
    request<{ period: Period; start: string; end: string; results: TransactionRow[] }>(
      "GET",
      `${base(org, project)}/transactions${qs({ ...dims({ ...f, transaction: undefined }), query: f.query })}`,
    ),
  flamegraph: (org: string, project: string, f: ProfilingFilters & { transaction: string }) =>
    request<AggregatedFlamegraph>("GET", `${base(org, project)}/flamegraph${qs(dims(f))}`),
  filters: (org: string, project: string, period?: Period) =>
    request<Filters>("GET", `${base(org, project)}/filters${qs({ period })}`),
};
