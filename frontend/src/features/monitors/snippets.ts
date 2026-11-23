// Setup snippets for cron monitors (Sentry SDK APIs pointed at Warden).
import type { CronMonitor, Schedule } from "./api";

export interface CronSnippet {
  id: "python" | "node" | "php" | "curl";
  label: string;
  lang: string;
  code: string;
  note?: string;
}

/** `/api/<project_id>/cron/<slug>/<public_key>/` from a DSN (keeps a path prefix, like Sentry). */
export function cronUrl(dsn: string, slug: string): string | null {
  try {
    const url = new URL(dsn);
    const parts = url.pathname.replace(/\/+$/, "").split("/");
    const projectId = parts.pop();
    const prefix = parts.join("/");
    if (!projectId || !url.username) return null;
    return `${url.protocol}//${url.host}${prefix}/api/${projectId}/cron/${slug}/${url.username}/`;
  } catch {
    return null;
  }
}

function pyValue(schedule: Schedule): string {
  return schedule.type === "crontab"
    ? `{"type": "crontab", "value": "${schedule.value}"}`
    : `{"type": "interval", "value": ${schedule.value}, "unit": "${schedule.unit}"}`;
}

function jsValue(schedule: Schedule): string {
  return schedule.type === "crontab"
    ? `{ type: "crontab", value: "${schedule.value}" }`
    : `{ type: "interval", value: ${schedule.value}, unit: "${schedule.unit}" }`;
}

function phpSchedule(schedule: Schedule): string {
  return schedule.type === "crontab"
    ? `\\Sentry\\MonitorSchedule::crontab('${schedule.value}')`
    : `\\Sentry\\MonitorSchedule::interval(${schedule.value}, \\Sentry\\MonitorScheduleUnit::${schedule.unit}())`;
}

/** The monitor fields the snippets use (a saved monitor or a sample for the empty state). */
export type SnippetMonitor = Pick<
  CronMonitor,
  "slug" | "schedule" | "timezone" | "checkinMargin" | "maxRuntime" | "failureIssueThreshold" | "recoveryThreshold"
>;

export function cronSnippets(monitor: SnippetMonitor, dsn: string | null): CronSnippet[] {
  const theDsn = dsn ?? "https://<clave>@warden.example.com/<id>";
  const slug = monitor.slug;
  const python = `import sentry_sdk
from sentry_sdk.crons import monitor

sentry_sdk.init(dsn="${theDsn}")

MONITOR_CONFIG = {
    "schedule": ${pyValue(monitor.schedule)},
    "timezone": "${monitor.timezone}",
    "checkin_margin": ${monitor.checkinMargin},  # minutos
    "max_runtime": ${monitor.maxRuntime},  # minutos
    "failure_issue_threshold": ${monitor.failureIssueThreshold},
    "recovery_threshold": ${monitor.recoveryThreshold},
}


@monitor(monitor_slug="${slug}", monitor_config=MONITOR_CONFIG)
def tarea():
    ...  # tu trabajo programado`;

  const node = `const Sentry = require("@sentry/node");

Sentry.init({ dsn: "${theDsn}" });

await Sentry.withMonitor(
  "${slug}",
  async () => {
    // tu trabajo programado
  },
  {
    schedule: ${jsValue(monitor.schedule)},
    timezone: "${monitor.timezone}",
    checkinMargin: ${monitor.checkinMargin}, // minutos
    maxRuntime: ${monitor.maxRuntime}, // minutos
    failureIssueThreshold: ${monitor.failureIssueThreshold},
    recoveryThreshold: ${monitor.recoveryThreshold},
  },
);`;

  const php = `\\Sentry\\init(['dsn' => '${theDsn}']);

$monitorConfig = new \\Sentry\\MonitorConfig(
    ${phpSchedule(monitor.schedule)},
    checkinMargin: ${monitor.checkinMargin},
    maxRuntime: ${monitor.maxRuntime},
    timezone: '${monitor.timezone}',
    failureIssueThreshold: ${monitor.failureIssueThreshold},
    recoveryThreshold: ${monitor.recoveryThreshold},
);

\\Sentry\\withMonitor(
    slug: '${slug}',
    callback: fn () => tarea(),
    monitorConfig: $monitorConfig,
);`;

  const url = dsn ? cronUrl(dsn, slug) : null;
  const endpoint = url ?? `https://warden.example.com/api/<id>/cron/${slug}/<clave>/`;
  const curl = `# Al empezar (opcional: permite medir la duración y detectar timeouts)
curl -fsS -X POST "${endpoint}?status=in_progress"

# Al terminar bien (cierra el último check-in en curso, o registra un latido)
curl -fsS -X POST "${endpoint}?status=ok"

# Si falló
curl -fsS -X POST "${endpoint}?status=error"

# Con entorno y duración en segundos
curl -fsS "${endpoint}?status=ok&environment=production&duration=42.5"`;

  return [
    { id: "python", label: "Python", lang: "python", code: python, note: "sentry-sdk ≥ 1.44: decorador o context manager with monitor(...)." },
    { id: "node", label: "Node.js", lang: "javascript", code: node, note: "@sentry/node ≥ 7.76. También Sentry.captureCheckIn(...) para check-ins manuales." },
    { id: "php", label: "PHP", lang: "php", code: php, note: "sentry/sentry ≥ 4.3. En Laravel: ->sentryMonitor() en el scheduler." },
    { id: "curl", label: "HTTP (curl)", lang: "bash", code: curl, note: "Sirve desde cualquier crontab o CI. GET y POST son equivalentes." },
  ];
}

/** Sample monitor used by the empty state: a nightly job, so the snippet reads like real code. */
export const SAMPLE_MONITOR: SnippetMonitor = {
  slug: "respaldo-nocturno",
  schedule: { type: "crontab", value: "0 3 * * *" },
  timezone: "UTC",
  checkinMargin: 5,
  maxRuntime: 30,
  failureIssueThreshold: 1,
  recoveryThreshold: 1,
};

/** Snippet language that matches the project's platform (curl when the SDK has no cron helper). */
export function snippetIdForPlatform(platform: string | null | undefined): CronSnippet["id"] {
  switch (platform) {
    case "python":
    case "django":
    case "flask":
    case "fastapi":
      return "python";
    case "node":
    case "express":
    case "nextjs":
      return "node";
    case "php":
    case "laravel":
      return "php";
    default:
      return "curl";
  }
}

/** G1: the one snippet the empty state shows, with the project's real DSN. */
export function quickstartSnippet(platform: string | null | undefined, dsn: string | null): CronSnippet {
  const all = cronSnippets(SAMPLE_MONITOR, dsn);
  const id = snippetIdForPlatform(platform);
  return all.find((s) => s.id === id) ?? all[all.length - 1];
}
