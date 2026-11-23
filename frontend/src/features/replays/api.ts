// Typed calls for the session-replay API (docs/features/replays.md).
import { request } from "../../api";

export interface Named {
  name: string;
  version: string | null;
}

export interface ReplaySummary {
  id: string;
  replayType: "session" | "buffer" | null;
  startedAt: string;
  finishedAt: string;
  durationMs: number;
  url: string | null;
  urlCount: number;
  errorCount: number;
  environment: string | null;
  release: string | null;
  browser: Named | null;
  os: Named | null;
  user: Record<string, string> | null;
  segmentCount: number;
  sizeBytes: number;
}

export interface ReplayError {
  eventId: string;
  issueId: number;
  shortId: string;
  title: string;
  level: string;
  timestamp: string;
}

export type TimelineKind =
  | "click"
  | "input"
  | "multiClick"
  | "slowClick"
  | "console"
  | "navigation"
  | "network"
  | "error"
  | "breadcrumb";

export interface TimelineItem {
  timestamp: string;
  offsetMs: number;
  kind: TimelineKind;
  category: string;
  level: string | null;
  message: string;
  data: Record<string, string | number> | null;
}

export interface ReplayDetail extends ReplaySummary {
  urls: string[];
  errorIds: string[];
  traceIds: string[];
  dist: string | null;
  platform: string | null;
  sdk: Named | null;
  tags: [string, string][];
  masking: { maskAllText?: boolean; maskAllInputs?: boolean; blockAllMedia?: boolean } | null;
  rawSizeBytes: number;
  errors: ReplayError[];
  timeline: TimelineItem[];
}

export interface ReplayPage {
  results: ReplaySummary[];
  total: number;
  page: number;
  pages: number;
}

export type ReplaySort = "startedAt" | "oldest" | "duration" | "errors";

export interface ReplayQuery {
  query?: string;
  environment?: string;
  errors?: "true";
  sort?: ReplaySort;
  page?: number;
  limit?: number;
}

export interface ReplaySettings {
  enabled: boolean;
  requireMasking: boolean;
  updatedAt: string | null;
  canEdit: boolean;
  retentionDays: number;
  drops: { days: number; total: number; byReason: Record<string, number>; reasons: { id: string; label: string }[] };
  usage: { replays: number; segments: number; storedBytes: number };
}

/** A rrweb event as stored (type 5 = SDK custom events, kept out of the player). */
export type HeatDevice = "desktop" | "tablet" | "mobile";

export interface HeatPage {
  path: string;
  clicks: number;
  sessions: number;
  /** Rage clicks: three or more clicks on the same spot within a second. */
  rage: number;
  lastSeen: string;
}

export interface Heatmap {
  path: string;
  clicks: number;
  sessions: number;
  viewport: { width: number; height: number };
  pageHeight: number;
  /** [x as a fraction of the viewport width, y in page pixels] */
  points: [number, number][];
  /** Sampled pointer positions (same units as `points`): where attention goes. */
  moves: [number, number][];
  /** Where people clicked repeatedly out of frustration. */
  rage: [number, number][];
  /** Most clicked elements, by the selector the SDK reports. */
  elements: { target: string; clicks: number; sessions: number; pct: number }[];
  /** Sessions behind this map, the most frustrated first. */
  recordings: {
    replayId: string;
    startedAt: string;
    durationMs: number;
    clicks: number;
    rage: number;
    scrollDepth: number;
    errorCount: number;
  }[];
  truncated: boolean;
  /** Share of sessions that reached each depth. */
  scroll: { y: number; pct: number }[];
  scrollSessions: number;
  /** A session to rebuild the page from, at its first click there. */
  sample: { replayId: string; epochMs: number } | null;
}

export interface RecordingEvent {
  type: number;
  timestamp: number;
  data?: unknown;
}

const e = encodeURIComponent;
const base = (org: string, project: string) => `/api/orgs/${e(org)}/projects/${e(project)}/replays`;

function qs(params: object): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export const replaysApi = {
  list: (org: string, project: string, q: ReplayQuery) => request<ReplayPage>("GET", `${base(org, project)}${qs(q)}`),
  detail: (org: string, project: string, id: string) => request<ReplayDetail>("GET", `${base(org, project)}/${e(id)}`),
  recording: (org: string, project: string, id: string) =>
    request<RecordingEvent[]>("GET", `${base(org, project)}/${e(id)}/recording`),
  heatPages: (org: string, project: string, device: HeatDevice, days: number) =>
    request<{ pages: HeatPage[] }>("GET", `${base(org, project)}/heatmap/pages?device=${device}&days=${days}`),
  heatmap: (org: string, project: string, path: string, device: HeatDevice, days: number) =>
    request<Heatmap>("GET", `${base(org, project)}/heatmap?path=${e(path)}&device=${device}&days=${days}`),
  remove: (org: string, project: string, id: string) => request<void>("DELETE", `${base(org, project)}/${e(id)}`),
  settings: (org: string, project: string) => request<ReplaySettings>("GET", `${base(org, project)}/settings`),
  saveSettings: (org: string, project: string, body: Partial<Pick<ReplaySettings, "enabled" | "requireMasking">>) =>
    request<ReplaySettings>("PUT", `${base(org, project)}/settings`, { body }),
};

/** "1:05", "12:40", "1:02:03". */
export function formatDuration(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function named(value: Named | null): string | null {
  if (!value) return null;
  const major = value.version?.split(".")[0];
  return major ? `${value.name} ${major}` : value.name;
}

/** Path and query of a URL, for compact display. */
export function shortUrl(url: string | null): string {
  if (!url) return "—";
  try {
    const u = new URL(url);
    return `${u.pathname}${u.search}${u.hash}` || "/";
  } catch {
    // Scrubbed hosts such as `http://[ip]:8108/…` are not valid URLs.
    return url.replace(/^[a-z][a-z0-9+.-]*:\/\/[^/?#]*/i, "") || "/";
  }
}

/** Just the path of a URL (page titles). */
/** The page of a recording as a label: its path, or "Inicio" for the home page (a lone "/" reads as a glitch). */
export function pageLabel(url: string | null): string {
  const path = shortUrl(url);
  return path === "/" ? "Inicio" : path;
}

export function urlPath(url: string | null): string {
  return shortUrl(url).split(/[?#]/)[0] || "/";
}
