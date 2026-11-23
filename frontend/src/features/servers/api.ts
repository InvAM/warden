// Typed calls for the servers feature (docs/features/servers.md): metrics sent by warden-agent.
import { request } from "../../api";

export type HostStatus = "ok" | "warning" | "critical" | "silent";
export type Period = "1h" | "6h" | "24h" | "7d" | "30d";
export type Severity = "warning" | "critical";
export type RuleKind = "cpu" | "memory" | "disk" | "unit_down" | "unit_restart" | "silent" | "http_5xx";

export interface ProjectBrief {
  id: number;
  slug: string;
  name: string;
  platform: string;
}

export interface Mount {
  mount: string;
  fstype: string;
  total: number;
  used: number;
  free: number;
  usedPercent: number;
  inodesUsedPercent: number | null;
}

export interface Disk {
  device: string;
  readBps: number | null;
  writeBps: number | null;
  util: number | null;
}

export interface NetIface {
  iface: string;
  rxBps: number | null;
  txBps: number | null;
  errors: number | null;
  drops: number | null;
}

export interface HostCurrent {
  cpu?: { percent: number; user: number; system: number; iowait: number; steal: number } | null;
  cpuCount?: number;
  load?: number[] | null;
  memory?: {
    total: number;
    available: number;
    used: number;
    usedPercent: number;
    swapTotal: number;
    swapUsed: number;
    swapUsedPercent: number;
  } | null;
  mounts?: Mount[];
  disks?: Disk[];
  net?: NetIface[];
  uptime?: number | null;
  processes?: { total: number | null; running: number | null; blocked: number | null };
  fds?: { used: number; max: number; usedPercent: number | null } | null;
}

export interface Host {
  id: number;
  name: string;
  hostname: string;
  os: string;
  kernel: string;
  agentVersion: string;
  cpuCount: number | null;
  memTotal: number | null;
  bootTime: string | null;
  labels: Record<string, string>;
  firstSeen: string;
  lastSeen: string;
  currentAt: string | null;
  status: HostStatus;
  cpu: number | null;
  memory: number | null;
  disk: { mount: string; usedPercent: number; free: number | null } | null;
  load: number[] | null;
  uptime: number | null;
}

export interface HostListItem extends Host {
  sparkline: (number | null)[];
  projects: ProjectBrief[];
  incidents: { critical: number; warning: number };
}

export interface Unit {
  name: string;
  load: string | null;
  active: string | null;
  sub: string | null;
  restarts: number | null;
  startedAt: number | null;
  cpu?: number | null;
  cpuCores?: number | null;
  memory?: number | null;
  memoryPeak?: number | null;
  ioReadBps?: number | null;
  ioWriteBps?: number | null;
  pids?: number | null;
}

export interface FolderUsage {
  path: string;
  bytes: number | null;
  files: number | null;
  partial: boolean;
  error?: string;
  at?: number;
}

export interface Database {
  name: string;
  size: number | null;
  connections: number | null;
  commitsPerSec: number | null;
  rollbacksPerSec: number | null;
  deadlocks: number | null;
}

export interface VhostMinute {
  minute: string;
  requests: number;
  status: Record<string, number>;
  latency?: { p50: number; p95: number; max: number } | null;
}

export interface Usage {
  cpu?: number | null;
  cpuAvg?: number | null;
  memory?: number | null;
  requestsPerMin?: number | null;
  errors5xx?: number | null;
  p95?: number | null;
  diskBytes?: number | null;
}

export interface ProjectOnHost {
  project: ProjectBrief;
  firstSeen: string;
  lastSeen: string;
  units: Unit[];
  paths: FolderUsage[];
  databases: Database[];
  vhosts: Record<string, VhostMinute>;
  usage: Usage;
}

export interface Incident {
  id: number;
  kind: RuleKind;
  title: string;
  severity: Severity;
  host: { id: number; name: string };
  project: ProjectBrief | null;
  target: string;
  startedAt: string;
  resolvedAt: string | null;
  threshold: number | null;
  lastValue: number | null;
  peakValue: number | null;
}

export interface HostDetail {
  host: Host & { current: HostCurrent };
  projects: ProjectOnHost[];
  incidents: Incident[];
  canManage: boolean;
}

export interface SeriesData {
  metric: string;
  label: string;
  unit: string;
  agg: "gauge" | "sum";
  perMinute: boolean;
  target: string;
  project: string | null;
  /** [epoch seconds, value, max] */
  points: [number, number | null, number | null][];
}

export interface SeriesResponse {
  period: Period;
  step: number;
  start: string;
  end: string;
  series: SeriesData[];
}

export interface AlertAction {
  type: "email" | "slack" | "webhook" | "teams" | "discord";
  target?: "admins" | "all_members" | "members" | "emails";
  emails?: string[];
  userIds?: number[];
  url?: string;
  format?: string;
}

export interface AlertRule {
  kind: RuleKind;
  label: string;
  description: string;
  enabled: boolean;
  threshold: number;
  warningThreshold: number | null;
  minutes: number;
  minRequests: number;
  actions: AlertAction[];
  updatedAt: string;
}

export interface ServerSettings {
  minuteRetentionDays: number | null;
  hourRetentionDays: number | null;
  defaults: { minuteRetentionDays: number; hourRetentionDays: number };
  maxRetentionDays: number;
  canManage: boolean;
}

export interface ProjectServers {
  hosts: (ProjectOnHost & { host: Host })[];
  incidents: Incident[];
}

const base = (org: string) => `/api/orgs/${encodeURIComponent(org)}/servers`;
const projectBase = (org: string, project: string) =>
  `/api/orgs/${encodeURIComponent(org)}/projects/${encodeURIComponent(project)}/servers`;

export const serversApi = {
  list: (org: string) =>
    request<{ hosts: HostListItem[]; silentMinutes: number; canManage: boolean }>("GET", base(org)),
  host: (org: string, id: number | string) => request<HostDetail>("GET", `${base(org)}/${id}`),
  deleteHost: (org: string, id: number) => request<void>("DELETE", `${base(org)}/${id}`),
  series: (org: string, id: number | string, metrics: string[], period: Period, opts: { project?: string; target?: string } = {}) => {
    const q = new URLSearchParams({ metrics: metrics.join(","), period });
    if (opts.project) q.set("project", opts.project);
    if (opts.target !== undefined) q.set("target", opts.target);
    return request<SeriesResponse>("GET", `${base(org)}/${id}/series?${q}`);
  },
  alerts: (org: string) => request<{ rules: AlertRule[]; canManage: boolean }>("GET", `${base(org)}/alerts`),
  saveAlerts: (org: string, rules: Partial<AlertRule>[]) =>
    request<{ rules: AlertRule[]; canManage: boolean }>("PUT", `${base(org)}/alerts`, { body: { rules } }),
  testAlert: (org: string, actions?: AlertAction[]) =>
    request<{ id: number; status: string }>("POST", `${base(org)}/alerts/test`, { body: actions ? { actions } : {} }),
  incidents: (org: string, status: "open" | "all" = "open", host?: number) => {
    const q = new URLSearchParams({ status });
    if (host) q.set("host", String(host));
    return request<{ results: Incident[] }>("GET", `${base(org)}/incidents?${q}`);
  },
  settings: (org: string) => request<ServerSettings>("GET", `${base(org)}/settings`),
  saveSettings: (org: string, body: { minuteRetentionDays: number | null; hourRetentionDays: number | null }) =>
    request<ServerSettings>("PUT", `${base(org)}/settings`, { body }),
  project: (org: string, project: string) => request<ProjectServers>("GET", projectBase(org, project)),
  projectSeries: (org: string, project: string, host: number, metrics: string[], period: Period) => {
    const q = new URLSearchParams({ host: String(host), metrics: metrics.join(","), period });
    return request<SeriesResponse>("GET", `${projectBase(org, project)}/series?${q}`);
  },
};
