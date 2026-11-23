// Typed calls for the user-feedback API (docs/features/feedback.md).
import { request } from "../../api";

export type FeedbackStatus = "unresolved" | "resolved" | "archived";
export type FeedbackSource = "widget" | "user_report" | "crash_report" | "api";

export interface Feedback {
  id: number;
  feedbackId: string;
  eventId: string | null;
  issue: { id: number; shortId: string; title: string; status: string } | null;
  source: FeedbackSource;
  status: FeedbackStatus;
  name: string;
  email: string;
  message: string;
  url: string | null;
  environment: string | null;
  release: string | null;
  userAgent: string | null;
  replayId: string | null;
  user: Record<string, string> | null;
  tags: [string, string][];
  sdk: { name: string; version: string } | null;
  createdAt: string;
  receivedAt: string;
}

export interface FeedbackPage {
  results: Feedback[];
  total: number;
  page: number;
  pages: number;
  counts: Record<FeedbackStatus, number>;
}

export interface FeedbackQuery {
  status?: FeedbackStatus | "all";
  query?: string;
  environment?: string;
  source?: string;
  issue?: number;
  linked?: "true" | "false";
  page?: number;
  limit?: number;
}

const e = encodeURIComponent;
const base = (org: string, project: string) => `/api/orgs/${e(org)}/projects/${e(project)}/feedback`;

function qs(params: object): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export const feedbackApi = {
  list: (org: string, project: string, q: FeedbackQuery, signal?: AbortSignal) =>
    request<FeedbackPage>("GET", `${base(org, project)}${qs(q)}`, { signal }),
  setStatus: (org: string, project: string, id: number, status: FeedbackStatus) =>
    request<Feedback>("PATCH", `${base(org, project)}/${id}`, { body: { status } }),
  bulkStatus: (org: string, project: string, ids: number[], status: FeedbackStatus) =>
    request<{ updated: number }>("PATCH", base(org, project), { body: { ids, status } }),
  remove: (org: string, project: string, id: number) => request<void>("DELETE", `${base(org, project)}/${id}`),
};

export const SOURCE_LABEL: Record<FeedbackSource, string> = {
  widget: "Widget",
  user_report: "User report (SDK)",
  crash_report: "Diálogo de error",
  api: "API",
};

/** "Chrome 120 · Windows" style summary of a user agent (best effort). */
export function shortUserAgent(ua: string | null): string | null {
  if (!ua) return null;
  const match = (re: RegExp) => re.exec(ua)?.[1];
  const edge = match(/Edg\/(\d+)/);
  const firefox = match(/Firefox\/(\d+)/);
  const chrome = match(/Chrome\/(\d+)/);
  const safari = /Safari/.test(ua) ? match(/Version\/(\d+)/) : undefined;
  const browser = edge
    ? `Edge ${edge}`
    : firefox
      ? `Firefox ${firefox}`
      : chrome
        ? `Chrome ${chrome}`
        : safari
          ? `Safari ${safari}`
          : null;
  const OS: [RegExp, string][] = [
    [/Windows/, "Windows"],
    [/Android/, "Android"],
    [/iPhone|iPad/, "iOS"],
    [/Mac OS X/, "macOS"],
    [/Linux/, "Linux"],
  ];
  const os = OS.find(([re]) => re.test(ua))?.[1] ?? null;
  const parts = [browser, os].filter(Boolean);
  return parts.length ? parts.join(" · ") : ua.slice(0, 60);
}
