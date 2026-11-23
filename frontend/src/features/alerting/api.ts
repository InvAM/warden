// Typed client for the alerting feature (docs/features/alerting.md).
import { request, type Level, type IssueStatus, type Paginated } from "../../api";

export type MatchMode = "all" | "any";
export type Interval = "1m" | "5m" | "15m" | "1h" | "1d";

export type Condition =
  | { type: "first_seen" }
  | { type: "regression" }
  | { type: "reappeared" }
  | { type: "event_frequency"; value: number; interval: Interval }
  | { type: "event_unique_users"; value: number; interval: Interval };
export type ConditionType = Condition["type"];

export type TagMatch = "eq" | "ne" | "contains" | "starts_with" | "is_set" | "not_set";
export type RuleFilter =
  | { type: "environment"; value: string }
  | { type: "level"; match: "gte" | "eq" | "lte"; value: string }
  | { type: "tag"; key: string; match: TagMatch; value: string }
  | { type: "release"; value: string }
  | { type: "issue_age"; comparison: "older" | "newer"; value: number; unit: "minute" | "hour" | "day" | "week" }
  | { type: "issue_category"; value: "error" | "message" };
export type FilterType = RuleFilter["type"];

export type EmailTarget = "all_members" | "members" | "emails";
export type Action =
  | { type: "email"; target: EmailTarget; userIds?: number[]; emails?: string[] }
  | { type: "slack" | "webhook" | "discord"; url: string }
  | { type: "teams"; url: string; format: "adaptive" | "messagecard" };
export type ActionType = Action["type"];

export interface UserRef {
  id: number;
  email: string;
  name: string;
}

export interface AlertRule {
  id: number;
  name: string;
  enabled: boolean;
  match: MatchMode;
  filterMatch: MatchMode;
  conditions: Condition[];
  filters: RuleFilter[];
  actions: Action[];
  /** Minutes between notifications of the same issue (0 = every time). */
  frequency: number;
  createdBy: UserRef | null;
  createdAt: string;
  updatedAt: string;
  lastFired: string | null;
}

export type AlertRuleInput = Pick<AlertRule, "name" | "enabled" | "match" | "filterMatch" | "conditions" | "filters" | "actions" | "frequency">;

export interface RuleFire {
  id: number;
  firedAt: string;
  rule: { id: number; name: string };
  issue: { id: number; shortId: string; title: string; culprit: string; level: Level; status: IssueStatus } | null;
  eventId: string | null;
  reasons: ConditionType[];
  notification: { status: "pending" | "sent" | "failed"; attempts: number; lastError: string } | null;
}

export type MetricStatus = "ok" | "warning" | "critical";
export type Aggregate =
  | "count"
  | "count_unique_users"
  | "ai_failed_runs"
  | "ai_failure_rate"
  | "ai_tokens"
  | "ai_p95_duration"
  | "ai_negative_scores";
export type ThresholdType = "above" | "below";

export interface MetricQuery {
  environment: string;
  level: string;
  unresolvedOnly: boolean;
  /** AI metrics only: agent (run name) to watch; empty = every run. */
  agent: string;
}

export interface MetricAlert {
  id: number;
  name: string;
  enabled: boolean;
  aggregate: Aggregate;
  query: MetricQuery;
  /** Minutes: 1, 5, 15, 60 or 1440. */
  timeWindow: number;
  thresholdType: ThresholdType;
  criticalThreshold: number;
  warningThreshold: number | null;
  resolveThreshold: number | null;
  actions: Action[];
  status: MetricStatus;
  lastValue: number | null;
  lastEvaluatedAt: string | null;
  openIncident: { id: number; severity: MetricStatus; startedAt: string } | null;
  createdBy: UserRef | null;
  createdAt: string;
  updatedAt: string;
}

export interface IncidentActivity {
  kind: "warning" | "critical" | "resolved";
  value: number;
  at: string;
}

export interface Incident {
  id: number;
  severity: MetricStatus;
  startedAt: string;
  resolvedAt: string | null;
  peakValue: number;
  activities: IncidentActivity[];
}

export interface MetricAlertDetail extends MetricAlert {
  incidents: Incident[];
  series: { at: string; value: number }[];
}

export type MetricAlertInput = Pick<
  MetricAlert,
  "name" | "enabled" | "aggregate" | "query" | "timeWindow" | "thresholdType" | "criticalThreshold" | "warningThreshold" | "resolveThreshold" | "actions"
>;

export type FilterReason =
  | "browser_extensions"
  | "localhost"
  | "web_crawlers"
  | "legacy_browsers"
  | "error_messages"
  | "releases"
  | "environments"
  | "ip_addresses";

export interface InboundFilters {
  browserExtensions: boolean;
  localhost: boolean;
  webCrawlers: boolean;
  legacyBrowsers: boolean;
  legacyBrowserList: string[];
  errorMessages: string[];
  releases: string[];
  environments: string[];
  blockedIps: string[];
  updatedAt: string | null;
  legacyBrowserChoices: { id: string; label: string }[];
}

export type InboundFiltersInput = Omit<InboundFilters, "updatedAt" | "legacyBrowserChoices">;

export interface FilterStats {
  days: number;
  total: number;
  byReason: Record<FilterReason, number>;
  series: { date: string; count: number }[];
  reasons: { id: FilterReason; label: string }[];
}

const e = encodeURIComponent;
const projPath = (org: string, project: string) => `/api/orgs/${e(org)}/projects/${e(project)}`;

export const alertingApi = {
  rules: (org: string, project: string) => request<AlertRule[]>("GET", `${projPath(org, project)}/alert-rules`),
  rule: (org: string, project: string, id: number | string) =>
    request<AlertRule>("GET", `${projPath(org, project)}/alert-rules/${e(String(id))}`),
  createRule: (org: string, project: string, body: AlertRuleInput) =>
    request<AlertRule>("POST", `${projPath(org, project)}/alert-rules`, { body }),
  saveRule: (org: string, project: string, id: number, body: AlertRuleInput) =>
    request<AlertRule>("PUT", `${projPath(org, project)}/alert-rules/${id}`, { body }),
  patchRule: (org: string, project: string, id: number, body: Partial<AlertRuleInput>) =>
    request<AlertRule>("PATCH", `${projPath(org, project)}/alert-rules/${id}`, { body }),
  deleteRule: (org: string, project: string, id: number) =>
    request<void>("DELETE", `${projPath(org, project)}/alert-rules/${id}`),
  testRule: (org: string, project: string, id: number) =>
    request<{ queued: boolean }>("POST", `${projPath(org, project)}/alert-rules/${id}/test`),
  history: (org: string, project: string, page = 1, rule?: number) =>
    request<Paginated<RuleFire>>(
      "GET",
      `${projPath(org, project)}/alert-history?page=${page}&limit=25${rule ? `&rule=${rule}` : ""}`,
    ),

  metricAlerts: (org: string, project: string) => request<MetricAlert[]>("GET", `${projPath(org, project)}/metric-alerts`),
  metricAlert: (org: string, project: string, id: number | string) =>
    request<MetricAlertDetail>("GET", `${projPath(org, project)}/metric-alerts/${e(String(id))}`),
  createMetricAlert: (org: string, project: string, body: MetricAlertInput) =>
    request<MetricAlert>("POST", `${projPath(org, project)}/metric-alerts`, { body }),
  saveMetricAlert: (org: string, project: string, id: number, body: MetricAlertInput) =>
    request<MetricAlert>("PUT", `${projPath(org, project)}/metric-alerts/${id}`, { body }),
  patchMetricAlert: (org: string, project: string, id: number, body: Partial<MetricAlertInput>) =>
    request<MetricAlert>("PATCH", `${projPath(org, project)}/metric-alerts/${id}`, { body }),
  deleteMetricAlert: (org: string, project: string, id: number) =>
    request<void>("DELETE", `${projPath(org, project)}/metric-alerts/${id}`),
  testMetricAlert: (org: string, project: string, id: number) =>
    request<{ queued: boolean }>("POST", `${projPath(org, project)}/metric-alerts/${id}/test`),

  inboundFilters: (org: string, project: string) =>
    request<InboundFilters>("GET", `${projPath(org, project)}/inbound-filters`),
  saveInboundFilters: (org: string, project: string, body: InboundFiltersInput) =>
    request<InboundFilters>("PUT", `${projPath(org, project)}/inbound-filters`, { body }),
  filterStats: (org: string, project: string, days = 30) =>
    request<FilterStats>("GET", `${projPath(org, project)}/inbound-filters/stats?days=${days}`),
};
