import { Link, Navigate, useParams } from "react-router-dom";
import type { EventSectionProps, Feature } from "../../features";
import { Section } from "../../components/event/EventSections";
import { useAsync } from "../../lib/hooks";
import { perfApi } from "./api";
import { formatMs } from "./shared";
import { PerformancePage } from "./PerformancePage";
import { SummaryPage } from "./SummaryPage";
import { TracePage } from "./TracePage";
import { useOrg, useProject } from "../../session";
import { ErrorState, LoadingBlock } from "../../components/ui";
import { buttonVariants } from "../../components/ui/button";

function traceIdOf(contexts: Record<string, unknown> | undefined): string | null {
  const trace = contexts?.trace as { trace_id?: unknown } | undefined;
  const id = typeof trace?.trace_id === "string" ? trace.trace_id.replace(/-/g, "").toLowerCase() : "";
  return /^[0-9a-f]{32}$/.test(id) ? id : null;
}

/** "Traza" card on an error event: shown when the event's trace has stored transactions. */
function TraceSection({ org, event }: EventSectionProps) {
  const traceId = traceIdOf(event.contexts);
  const meta = useAsync(
    () => (traceId ? perfApi.traceMeta(org.slug, traceId) : Promise.resolve(null)),
    [org.slug, traceId],
  );
  const m = meta.data;
  if (!traceId || !m || m.transactionCount === 0) return null;
  const spanId = (event.contexts?.trace as { span_id?: string } | undefined)?.span_id;
  return (
    <Section
      id="perf-trace"
      title="Traza"
      icon="layers"
      actions={
        <Link className={buttonVariants({ variant: "outline", size: "sm" })} to={`/${org.slug}/traces/${traceId}${spanId ? `?span=${spanId}` : ""}`}>
          Ver traza
        </Link>
      }
    >
      <p className="small">
        {m.root ? (
          <>
            <code>{m.root.name}</code> ({m.root.projectSlug}) · {formatMs(m.durationMs)} · {m.transactionCount} transacci
            {m.transactionCount === 1 ? "ón" : "ones"} · {m.errorCount} error{m.errorCount === 1 ? "" : "es"}
          </>
        ) : (
          `${m.transactionCount} transacciones`
        )}
      </p>
    </Section>
  );
}

/** The IA page moved into Trazabilidad: old links land on the same data there. */
function AiRedirect() {
  const { org } = useOrg();
  const { project } = useProject();
  return <Navigate replace to={`/${org.slug}/${project.slug}/trazabilidad?tipo=ai&periodo=7d`} />;
}

function AiRunRedirect() {
  const { org } = useOrg();
  const { project } = useProject();
  const { runId } = useParams();
  const run = useAsync(() => perfApi.aiRun(org.slug, project.slug, Number(runId)), [org.slug, project.slug, runId]);
  if (run.error) return <ErrorState message={run.error} onRetry={run.reload} />;
  if (!run.data) return <LoadingBlock rows={6} />;
  return (
    <Navigate
      replace
      to={`/${org.slug}/${project.slug}/trazabilidad?tipo=ai&periodo=14d&sel=op:${run.data.transactionEventId}&ver=ia`}
    />
  );
}

/** Performance monitoring and distributed traces. AI runs are shown in Trazabilidad (features/trace). */
export const performanceFeature: Feature = {
  name: "performance",
  orgRoutes: [{ path: "traces/:traceId", element: <TracePage /> }],
  projectRoutes: [
    { path: "performance", element: <PerformancePage /> },
    { path: "performance/summary", element: <SummaryPage /> },
    { path: "ai", element: <AiRedirect /> },
    { path: "ai/runs/:runId", element: <AiRunRedirect /> },
  ],
  projectNav: [
    { path: "performance", label: "Rendimiento", order: 200, group: "monitor", icon: "gauge", description: "Qué tan rápido responde tu app y qué partes son lentas." },
  ],
  eventSections: [(props) => <TraceSection {...props} />],
};
