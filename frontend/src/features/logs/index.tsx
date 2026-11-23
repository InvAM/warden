import { Link } from "react-router-dom";
import type { EventSectionProps, Feature } from "../../features";
import { Section } from "../../components/event/EventSections";
import { useAsync } from "../../lib/hooks";
import { logsApi } from "./api";
import { logTime } from "./LogRow";
import { SeverityBadge } from "./shared";
import { LogsPage } from "./LogsPage";
import { LogsSettingsPage } from "./LogsSettingsPage";
import { buttonVariants } from "../../components/ui/button";

const DAY = 86_400_000;

function traceIdOf(contexts: Record<string, unknown> | undefined): string | null {
  const trace = contexts?.trace as { trace_id?: unknown } | undefined;
  const id = typeof trace?.trace_id === "string" ? trace.trace_id.replace(/-/g, "").toLowerCase() : "";
  return /^[0-9a-f]{32}$/.test(id) ? id : null;
}

/** "Logs de esta traza" on an error event: shown when the project has log lines with the event's trace id. */
function TraceLogsSection({ org, project, event }: EventSectionProps) {
  const traceId = traceIdOf(event.contexts);
  const at = new Date(event.timestamp).getTime();
  const start = new Date(at - DAY).toISOString();
  const end = new Date(at + DAY).toISOString();
  const logs = useAsync(
    () => (traceId ? logsApi.search(org.slug, project.slug, { traceId, start, end }, { limit: 5 }) : Promise.resolve(null)),
    [org.slug, project.slug, traceId, start, end],
  );
  const rows = logs.data?.results ?? [];
  if (!traceId || rows.length === 0) return null;
  const href = `/${org.slug}/${project.slug}/logs?traceId=${traceId}&start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`;
  return (
    <Section
      id="logs-trace"
      title="Logs de esta traza"
      icon="terminal"
      actions={
        <Link className={buttonVariants({ variant: "outline", size: "sm" })} to={href}>
          Ver logs
        </Link>
      }
    >
      <ol className="logs-event-lines">
        {[...rows].reverse().map((r) => (
          <li key={r.id}>
            <span className="logs-context-time">{logTime(r.timestamp).time}</span>
            <SeverityBadge severity={r.severity} />
            <code>{r.body.length > 300 ? `${r.body.slice(0, 300)}…` : r.body}</code>
          </li>
        ))}
      </ol>
      {logs.data?.nextCursor && <p className="muted small">Hay más líneas: ábrelas en Logs.</p>}
    </Section>
  );
}

/** Log storage and search (docs/features/logs.md). */
export const logsFeature: Feature = {
  name: "logs",
  projectRoutes: [
    { path: "logs", element: <LogsPage /> },
    { path: "logs/settings", element: <LogsSettingsPage /> },
  ],
  projectNav: [{ path: "logs", label: "Logs", order: 205, group: "monitor", icon: "logs", description: "Todo lo que tu app y tus servidores escriben, en un solo lugar y con búsqueda." }],
  eventSections: [(props) => <TraceLogsSection {...props} />],
};
