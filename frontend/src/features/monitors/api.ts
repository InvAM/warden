// Typed calls for cron and uptime monitors (docs/features/monitors.md).
import { request, type Paginated } from "../../api";

export type CheckInStatus = "in_progress" | "ok" | "error" | "missed" | "timeout";
export type EnvStatus = "pending" | "ok" | "error" | "missed" | "timeout";
export type CronHealth = EnvStatus | "paused";
export type IntervalUnit = "minute" | "hour" | "day" | "week" | "month" | "year";
export type TimelineWindow = "24h" | "7d";
export type SeriesWindow = "24h" | "7d" | "30d";

export type Schedule =
  | { type: "crontab"; value: string }
  | { type: "interval"; value: number; unit: IntervalUnit };

export interface AlertTargets {
  notifyAllMembers: boolean;
  notifyUserIds: number[];
  slackWebhookUrl: string;
  webhookUrl: string;
}

export interface TimelineBucket {
  ok: number;
  error: number;
  missed: number;
  timeout: number;
  inProgress: number;
}

export interface Timeline {
  window: TimelineWindow;
  start: string;
  bucketSeconds: number;
  buckets: TimelineBucket[];
}

export interface CronEnvironment {
  name: string;
  status: EnvStatus;
  lastCheckIn: string | null;
  nextCheckIn: string | null;
  nextCheckInLatest: string | null;
  openIncident: { id: number; startedAt: string } | null;
}

export interface CronMonitor extends AlertTargets {
  id: number;
  slug: string;
  name: string;
  status: "active" | "paused";
  muted: boolean;
  health: CronHealth;
  schedule: Schedule;
  scheduleLabel: string;
  timezone: string;
  checkinMargin: number;
  maxRuntime: number;
  failureIssueThreshold: number;
  recoveryThreshold: number;
  owner: { id: number; email: string; name: string } | null;
  createdAt: string;
  lastCheckIn: string | null;
  nextCheckIn: string | null;
  environments: CronEnvironment[];
  timeline: Timeline;
}

export interface CronMonitorInput extends Partial<AlertTargets> {
  name?: string;
  slug?: string;
  schedule?: Schedule;
  timezone?: string;
  checkinMargin?: number;
  maxRuntime?: number;
  failureIssueThreshold?: number;
  recoveryThreshold?: number;
  ownerId?: number | null;
  status?: "active" | "paused";
  muted?: boolean;
}

export interface CheckIn {
  id: number;
  checkInId: string;
  status: CheckInStatus;
  environment: string;
  duration: number | null;
  expectedTime: string | null;
  traceId: string | null;
  release: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface CronIncident {
  id: number;
  environment: string;
  startedAt: string;
  resolvedAt: string | null;
  durationSeconds: number;
  failureStatus: string;
}

export type UptimeStatus = "pending" | "up" | "down" | "paused";

export interface UptimeCheck {
  id: number;
  status: "up" | "down";
  statusCode: number | null;
  responseTimeMs: number | null;
  error: string | null;
  finalUrl: string | null;
  checkedAt: string;
}

export interface UptimeIncident {
  id: number;
  startedAt: string;
  resolvedAt: string | null;
  downtimeSeconds: number;
  error: string | null;
  statusCode: number | null;
}

export interface UptimeConfig extends AlertTargets {
  name: string;
  url: string;
  method: string;
  headers: Record<string, string>;
  body: string;
  intervalMinutes: number;
  timeoutSeconds: number;
  expectedStatus: string;
  responseContains: string;
  followRedirects: boolean;
  environment: string | null;
  active: boolean;
  failureThreshold: number;
  recoveryThreshold: number;
  sslWarningDays: number;
}

export interface UptimeMonitor extends UptimeConfig {
  id: number;
  status: UptimeStatus;
  lastCheckedAt: string | null;
  nextCheckAt: string | null;
  sslExpiresAt: string | null;
  sslDaysLeft: number | null;
  uptime: Record<SeriesWindow, number | null>;
  avgResponseMs24h: number | null;
  series24h: (number | null)[];
  openIncident: UptimeIncident | null;
  lastCheck: UptimeCheck | null;
  createdAt: string;
}

export interface UptimeTestResult {
  status: "up" | "down";
  statusCode: number | null;
  responseTimeMs: number | null;
  error: string | null;
  finalUrl: string | null;
  sslExpiresAt: string | null;
  sslDaysLeft: number | null;
}

export interface SeriesPoint {
  t: string;
  ms: number | null;
  status?: "up" | "down";
  up?: number;
  down?: number;
}

const e = encodeURIComponent;
const base = (org: string, project: string) => `/api/orgs/${e(org)}/projects/${e(project)}`;
const qs = (params: Record<string, string | number | undefined | null>) => {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  const s = sp.toString();
  return s ? `?${s}` : "";
};

export const monitorsApi = {
  crons: (org: string, project: string, window: TimelineWindow = "24h", environment?: string) =>
    request<CronMonitor[]>("GET", `${base(org, project)}/monitors${qs({ window, environment })}`),
  cron: (org: string, project: string, slug: string, window: TimelineWindow = "24h", environment?: string) =>
    request<CronMonitor>("GET", `${base(org, project)}/monitors/${e(slug)}${qs({ window, environment })}`),
  createCron: (org: string, project: string, body: CronMonitorInput) =>
    request<CronMonitor>("POST", `${base(org, project)}/monitors`, { body }),
  updateCron: (org: string, project: string, slug: string, body: CronMonitorInput) =>
    request<CronMonitor>("PATCH", `${base(org, project)}/monitors/${e(slug)}`, { body }),
  deleteCron: (org: string, project: string, slug: string) =>
    request<void>("DELETE", `${base(org, project)}/monitors/${e(slug)}`),
  checkIns: (org: string, project: string, slug: string, q: { page?: number; environment?: string; status?: string }) =>
    request<Paginated<CheckIn>>("GET", `${base(org, project)}/monitors/${e(slug)}/checkins${qs({ ...q, limit: 25 })}`),
  cronIncidents: (org: string, project: string, slug: string) =>
    request<CronIncident[]>("GET", `${base(org, project)}/monitors/${e(slug)}/incidents`),
  testCronNotification: (org: string, project: string, slug: string) =>
    request<{ queued: boolean }>("POST", `${base(org, project)}/monitors/${e(slug)}/test-notification`),
  schedulePreview: (org: string, project: string, schedule: Schedule, timezone: string) =>
    request<{ nextRuns: string[] }>("POST", `${base(org, project)}/monitors/schedule-preview`, {
      body: { schedule, timezone },
    }),

  uptimes: (org: string, project: string) => request<UptimeMonitor[]>("GET", `${base(org, project)}/uptime`),
  uptime: (org: string, project: string, id: number | string) =>
    request<UptimeMonitor>("GET", `${base(org, project)}/uptime/${e(String(id))}`),
  createUptime: (org: string, project: string, body: Partial<UptimeConfig>) =>
    request<UptimeMonitor>("POST", `${base(org, project)}/uptime`, { body }),
  updateUptime: (org: string, project: string, id: number, body: Partial<UptimeConfig>) =>
    request<UptimeMonitor>("PATCH", `${base(org, project)}/uptime/${id}`, { body }),
  deleteUptime: (org: string, project: string, id: number) =>
    request<void>("DELETE", `${base(org, project)}/uptime/${id}`),
  uptimeChecks: (org: string, project: string, id: number, page = 1, status?: string) =>
    request<Paginated<UptimeCheck>>("GET", `${base(org, project)}/uptime/${id}/checks${qs({ page, status, limit: 25 })}`),
  uptimeIncidents: (org: string, project: string, id: number) =>
    request<UptimeIncident[]>("GET", `${base(org, project)}/uptime/${id}/incidents`),
  uptimeSeries: (org: string, project: string, id: number, window: SeriesWindow) =>
    request<{ window: SeriesWindow; bucketSeconds: number | null; points: SeriesPoint[] }>(
      "GET",
      `${base(org, project)}/uptime/${id}/series${qs({ window })}`,
    ),
  checkNow: (org: string, project: string, id: number) =>
    request<UptimeCheck>("POST", `${base(org, project)}/uptime/${id}/check`),
  testUptime: (org: string, project: string, body: Partial<UptimeConfig>) =>
    request<UptimeTestResult>("POST", `${base(org, project)}/uptime/test`, { body }),
  testUptimeNotification: (org: string, project: string, id: number) =>
    request<{ queued: boolean }>("POST", `${base(org, project)}/uptime/${id}/test-notification`),
};
