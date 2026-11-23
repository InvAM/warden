import { SectionTabs, type SectionTab } from "../../components/SectionTabs";
import { Term } from "../../components/Term";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useOrg, useProject } from "../../session";
import { isAdmin } from "../../api";
import { PageHeader } from "../../layout/AppShell";
import { ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { LoadSwap } from "../../components/motion";
import { Tabs } from "../../components/Tabs";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { perfApi, type AiGroupBy, type AiOverview, type AgentRun, type Period, type RunSort } from "./api";
import { StackedBars, bucketFormatter } from "./charts";
import { FilterBar, PeriodEmpty, StatTile, formatMs, formatPct, formatTokens, hasNarrowingFilters, usePerfFilters, usePerfOptions } from "./shared";
import { SdkGuide } from "./SdkGuide";
import { traceApi } from "../trace/api";
import { aiSnippet } from "./snippets";
import "./performance.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Icon } from "../../components/Icon";
import { AiTable, TechList } from "./AiTable";
import { DataCard, DataCardList } from "../../components/DataCard";

type RunTab = RunSort | "failed" | "negative";

const isEmpty = (o: AiOverview | null | undefined) => !!o && o.totals.runs === 0 && o.totals.llmCalls === 0;

/** The AI numbers of a project. `embedded`: as a panel inside Trazabilidad (its list replaces "Ejecuciones"), for
 * the `period` chosen there. */
export function AiPage({ embedded = false, period }: { embedded?: boolean; period?: Period } = {}) {
  const { org, role } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`${embedded ? "Trazabilidad" : "IA"} · ${project.name}`);
  const [urlFilters, setFilters] = usePerfFilters();
  const filters = useMemo(() => (embedded ? { period: period ?? "24h" } : urlFilters), [embedded, period, urlFilters]);
  const [groupBy, setGroupBy] = useState<AiGroupBy>("model");
  const [tab, setTab] = useState<RunTab>("recent");
  const [page, setPage] = useState(1);
  const overview = useAsync(() => perfApi.aiOverview(org.slug, project.slug, filters), [org.slug, project.slug, filters]);
  const series = useAsync(() => perfApi.aiSeries(org.slug, project.slug, filters, groupBy), [org.slug, project.slug, filters, groupBy]);
  const runs = useAsync(
    () =>
      embedded ? Promise.resolve(null) :
      perfApi.aiRuns(org.slug, project.slug, filters, {
        sort: tab === "failed" || tab === "negative" ? "recent" : tab,
        failed: tab === "failed",
        negative: tab === "negative",
        page,
      }),
    [org.slug, project.slug, filters, tab, page, embedded],
  );
  const storage = useAsync(
    () => (embedded ? traceApi.aiStorage(org.slug, project.slug) : Promise.resolve(null)),
    [org.slug, project.slug, embedded],
  );
  const alertLink = isAdmin(role) && (
    <Link
      to={`/${org.slug}/${project.slug}/alerts/metrics/new?metric=ai_failure_rate`}
      className={buttonVariants({ variant: "outline", size: "sm" })}
    >
      <Icon name="bell" size={14} /> Crear alerta de IA
    </Link>
  );
  const o = overview.data;
  const t = o?.totals;
  const options = usePerfOptions(org.slug, project.slug);
  // A5 / G1: "no AI activity in this range" vs "never any": when the current view is empty, look at the widest
  // window without filters. Only then is the page replaced by the setup guide.
  const widest = filters.period === "14d" && !hasNarrowingFilters(filters);
  const empty = isEmpty(o);
  const probe = useAsync(
    () => (empty && !widest ? perfApi.aiOverview(org.slug, project.slug, { period: "14d" }) : Promise.resolve(null)),
    [org.slug, project.slug, empty, widest],
  );
  const neverAi = empty && (widest || isEmpty(probe.data));
  const deciding = !overview.error && (!o || (empty && !widest && probe.loading && !probe.data));

  return (
    <div className={embedded ? "perf-page tz-ai" : "page page-wide perf-page"}>
      {embedded ? (
        <div className="tz-ai-head">
          <div>
            <h2 className="tz-scn-title">Panorama de IA</h2>
            <p className="muted small">
              Todos los agentes del proyecto en el periodo elegido. Para ver una ejecución, elígela en la lista: en cada paso verás
              lo que se le dijo al modelo y lo que respondió, si tu app lo envía.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            {isAdmin(role) && storage.data && (
              <label className="small flex items-center gap-2" title="Prompts, respuestas y datos de herramientas, después de las reglas de privacidad del proyecto.">
                <input
                  type="checkbox"
                  checked={storage.data.storeAiContent}
                  onChange={async (e) => {
                    await traceApi.setAiStorage(org.slug, project.slug, e.target.checked);
                    storage.reload();
                  }}
                />
                Guardar conversaciones
              </label>
            )}
            {alertLink}
          </div>
        </div>
      ) : (
      <PageHeader
        title="IA y agentes"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: project.name, to: `/${org.slug}/${project.slug}` }, { label: "IA" }]}
        actions={alertLink}
      >
        <p className="page-sub">
          Ejecuciones de agentes, llamadas a modelos y herramientas de las integraciones de IA del SDK (<code>gen_ai.*</code>). Solo medimos
          tokens y tiempos; lo que se dijo en cada paso se ve en Trazabilidad.
        </p>
      </PageHeader>
      )}
      {overview.error && <ErrorState message={overview.error} onRetry={overview.reload} />}
      <LoadSwap loading={deciding} skeleton={<LoadingBlock rows={6} />}>
      {neverAi ? (
        <SdkGuide
          icon="sparkles"
          title="Mide tus agentes y llamadas a modelos"
          intro={
            <>
              Todavía no llegó actividad de IA a este proyecto. Con la integración de tu proveedor verás ejecuciones de agentes, tokens por
              modelo y herramientas, qué ejecuciones fallaron y, si tu app lo envía, lo que se dijo en cada paso.
            </>
          }
          snippet={aiSnippet}
          steps={[
            <>
              <strong>Ejecuta tu agente</strong> o haz una llamada al modelo con el tracing activado.
            </>,
            <>
              <strong>Vuelve aquí:</strong> cada ejecución aparece con su duración, tokens y herramientas.
            </>,
          ]}
          action={
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                overview.reload();
                probe.reload();
                options.reload();
              }}
            >
              <Icon name="refresh" size={14} /> Comprobar de nuevo
            </Button>
          }
        />
      ) : (
        !embedded && <FilterBar org={org.slug} project={project.slug} filters={filters} onChange={setFilters} options={options} />
      )}
      {!neverAi && empty && embedded && <p className="muted small">Sin actividad de IA en este periodo. Elige uno más largo en la lista.</p>}
      {!neverAi && empty && !embedded && (
        <PeriodEmpty icon="sparkles" title="Sin actividad de IA en este periodo" filters={filters} onChange={setFilters}>
          Hubo ejecuciones en los últimos 14 días: amplía el rango o quita filtros para verlas.
        </PeriodEmpty>
      )}
      {t && (t.runs > 0 || t.llmCalls > 0) && (
        <>
          <div className="perf-tiles">
            <StatTile
              label="Ejecuciones"
              value={formatCount(t.runs)}
              hint={`tiempo típico ${formatMs(t.p50DurationMs)} · las lentas, más de ${formatMs(t.p95DurationMs)}`}
            />
            <StatTile
              label="Fallidas"
              value={formatCount(t.failedRuns)}
              hint={t.runs ? `${formatPct(t.failedRuns / t.runs)} · ${t.runsWithErrors} con errores` : undefined}
              hot={t.failedRuns > 0}
            />
            <StatTile label="Llamadas a modelos" value={formatCount(t.llmCalls)} />
            <StatTile label="Herramientas" value={formatCount(t.toolCalls)} />
            <StatTile
              label="Tokens"
              value={formatTokens(t.totalTokens)}
              hint={`${formatTokens(t.inputTokens)} entrada · ${formatTokens(t.outputTokens)} salida · ${formatTokens(t.cachedTokens)} en caché`}
            />
            {t.scores.count > 0 && (
              <StatTile
                label="Opiniones positivas"
                value={formatPct(t.scores.positive / t.scores.count)}
                hint={`${formatCount(t.scores.count)} opiniones sobre ${formatCount(t.scores.scoredRuns)} ejecuciones · ${formatCount(t.scores.negativeRuns)} con 👎`}
                hot={t.scores.negative > t.scores.positive}
              />
            )}
          </div>

          <section className="panel perf-panel" aria-labelledby="ai-series">
            <div className="perf-panel-head">
              <h2 id="ai-series" className="panel-title">
                Tokens en el tiempo
              </h2>
              <Tabs
                idPrefix="ai-group"
                label="Agrupar por"
                variant="segmented"
                value={groupBy}
                onChange={setGroupBy}
                tabs={[
                  { id: "model", label: "Modelo" },
                  { id: "tool", label: "Herramienta" },
                  { id: "agent", label: "Agente" },
                ]}
              />
            </div>
            {groupBy === "tool" && (
              <p className="section-note muted small">Tokens de las llamadas LLM hechas dentro de cada herramienta.</p>
            )}
            {series.data && series.data.groups.length > 0 ? (
              <StackedBars
                groups={series.data.groups}
                points={series.data.points.map((p) => ({ t: p.t, values: p.tokens }))}
                formatTime={bucketFormatter(series.data.bucketSeconds)}
                label="Tokens por intervalo"
              />
            ) : (
              <p className="muted small">Sin tokens para esta agrupación.</p>
            )}
          </section>

          <SectionTabs
            size="lg"
            className="ai-tabs mt-8 gap-3"
            label="Detalle del uso de IA"
            tabs={([
              {
                id: "ejecuciones",
                label: "Ejecuciones",
                icon: "activity",
                count: t.runs,
                content: (
                  <>
                    <section className="panel perf-panel" aria-labelledby="ai-runs">
                      <div className="perf-panel-head">
                        <h2 id="ai-runs" className="panel-title">
                          Ejecuciones
                        </h2>
                        <Tabs
                          idPrefix="ai-runs-tab"
                          label="Ejecuciones"
                          variant="segmented"
                          value={tab}
                          onChange={(v) => {
                            setTab(v);
                            setPage(1);
                          }}
                          tabs={[
                            { id: "recent", label: "Recientes" },
                            { id: "slowest", label: "Más lentas" },
                            { id: "tokens", label: "Más tokens" },
                            { id: "failed", label: "Fallidas" },
                            ...(t.scores.negative > 0 ? [{ id: "negative" as const, label: "Con 👎" }] : []),
                          ]}
                        />
                      </div>
                      {runs.error && <ErrorState message={runs.error} onRetry={runs.reload} />}
                      {runs.data && runs.data.results.length === 0 && <p className="muted small">Sin ejecuciones.</p>}
                      {runs.data && runs.data.results.length > 0 && (
                        <>
                          <DataCardList label="Ejecuciones">
                            {runs.data.results.map((r) => (
                              <RunCard key={r.id} org={org.slug} project={project.slug} run={r} />
                            ))}
                          </DataCardList>
                          <div className="hidden sm:block">
                            <AiTable
                              label="Ejecuciones"
                              rows={runs.data.results}
                              rowKey={(r) => String(r.id)}
                              name={{ label: "Ejecución", cell: (r) => <RunName org={org.slug} project={project.slug} run={r} /> }}
                              columns={[
                                { label: "Duración", cell: (r) => formatMs(r.durationMs) },
                                { label: <Term k="tokens">Tokens</Term>, cell: (r) => formatTokens(r.totalTokens) },
                                { label: "Estado", cell: (r) => <RunStatus run={r} /> },
                                { label: "Cuándo", cell: (r) => <RelTime value={r.timestamp} /> },
                              ]}
                              details={(r) => <RunDetails org={org.slug} project={project.slug} run={r} />}
                            />
                          </div>
                          {runs.data.pages > 1 && (
                            <nav className="pager" aria-label="Paginación de ejecuciones">
                              <span className="muted small">
                                Página {runs.data.page} de {runs.data.pages}
                              </span>
                              <div className="pager-btns">
                                <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                                  Anterior
                                </Button>
                                <Button
                                  type="button"
                                  variant="outline"
                                  size="sm"
                                  disabled={page >= runs.data.pages}
                                  onClick={() => setPage(page + 1)}
                                >
                                  Siguiente
                                </Button>
                              </div>
                            </nav>
                          )}
                        </>
                      )}
                    </section>
                  </>
                ),
              },
              {
                id: "modelos",
                label: "Modelos",
                icon: "sparkles",
                count: o.models.length,
                content: (
                  <>
                    <section className="panel perf-panel" aria-labelledby="ai-models">
                      <h2 id="ai-models" className="panel-title">
                        Modelos
                      </h2>
                      <AiTable
                        label="Modelos"
                        rows={o.models}
                        rowKey={(m) => m.model ?? "-"}
                        name={{ label: "Modelo", cell: (m) => <span className="mono">{m.model ?? "(sin modelo)"}</span> }}
                        columns={[
                          { label: "Llamadas", cell: (m) => formatCount(m.calls) },
                          { label: <Term k="tokens">Tokens</Term>, cell: (m) => formatTokens(m.totalTokens) },
                          { label: "Tiempo promedio", cell: (m) => formatMs(m.avgMs) },
                          { label: "Fallos", cell: (m) => formatCount(m.failures), tone: (m) => (m.failures ? "perf-bad" : undefined) },
                        ]}
                        details={(m) => (
                          <TechList
                            items={[
                              ["Tokens de entrada", formatTokens(m.inputTokens)],
                              ["Tokens en caché", formatTokens(m.cachedTokens)],
                              ["Tokens de salida", formatTokens(m.outputTokens)],
                              [<Term k="p95">p95</Term>, `${formatMs(m.p95Ms)} (1 de cada 20 llamadas tarda más)`],
                            ]}
                          />
                        )}
                      />
                    </section>
                  </>
                ),
              },
              {
                id: "herramientas",
                label: "Herramientas",
                icon: "sliders",
                count: o.tools.length,
                content: (
                  <>
                    <section className="panel perf-panel" aria-labelledby="ai-tools">
                      <h2 id="ai-tools" className="panel-title">
                        Herramientas
                      </h2>
                      {o.tools.length === 0 ? (
                        <p className="muted small">
                          Sin llamadas a herramientas (pasos <code>gen_ai.execute_tool</code>).
                        </p>
                      ) : (
                        <AiTable
                          label="Herramientas"
                          rows={o.tools}
                          rowKey={(x) => x.tool ?? "-"}
                          name={{ label: "Herramienta", cell: (x) => <span className="mono">{x.tool ?? "(sin nombre)"}</span> }}
                          columns={[
                            { label: "Llamadas", cell: (x) => formatCount(x.calls) },
                            { label: "Tiempo promedio", cell: (x) => formatMs(x.avgMs) },
                            { label: "Fallos", cell: (x) => formatCount(x.failures), tone: (x) => (x.failures ? "perf-bad" : undefined) },
                          ]}
                          details={(x) => (
                            <TechList
                              items={[
                                [<Term k="p95">p95</Term>, `${formatMs(x.p95Ms)} (1 de cada 20 llamadas tarda más)`],
                                ["Llamadas a modelos dentro", formatCount(x.llmCallsInside)],
                                ["Tokens dentro", x.totalTokens ? formatTokens(x.totalTokens) : "—"],
                                ["Entrada / caché / salida", `${formatTokens(x.inputTokens)} / ${formatTokens(x.cachedTokens)} / ${formatTokens(x.outputTokens)}`],
                              ]}
                            />
                          )}
                        />
                      )}
                    </section>
                  </>
                ),
              },
              ...(o.agents.length > 0
                ? [
                    {
                      id: "agentes",
                      label: "Agentes",
                      icon: "cpu" as const,
                      count: o.agents.length,
                      content: (
                        <>
                          <section className="panel perf-panel" aria-labelledby="ai-agents">
                            <h2 id="ai-agents" className="panel-title">
                              Agentes
                            </h2>
                            <AiTable
                              label="Agentes"
                              rows={o.agents}
                              rowKey={(a) => `${a.kind}:${a.name}`}
                              name={{
                                label: "Agente",
                                cell: (a) => (
                                  <>
                                    {a.name} {a.kind === "transaction" && <span className="muted small">(transacción)</span>}
                                  </>
                                ),
                              }}
                              columns={[
                                { label: "Ejecuciones", cell: (a) => formatCount(a.runs) },
                                { label: <Term k="tokens">Tokens</Term>, cell: (a) => formatTokens(a.totalTokens) },
                                { label: "Tiempo promedio", cell: (a) => formatMs(a.avgMs) },
                                { label: "Fallidas", cell: (a) => formatCount(a.failures), tone: (a) => (a.failures ? "perf-bad" : undefined) },
                              ]}
                              details={(a) => (
                                <TechList
                                  items={[
                                    ["Llamadas a modelos", formatCount(a.llmCalls)],
                                    ["Llamadas a herramientas", formatCount(a.toolCalls)],
                                    [<Term k="p95">p95</Term>, `${formatMs(a.p95Ms)} (1 de cada 20 ejecuciones tarda más)`],
                                    ["Entrada / caché / salida", `${formatTokens(a.inputTokens)} / ${formatTokens(a.cachedTokens)} / ${formatTokens(a.outputTokens)}`],
                                  ]}
                                />
                              )}
                            />
                          </section>
                        </>
                      ),
                    },
                  ]
                : []),
            ] as SectionTab[]).filter((x) => !embedded || x.id !== "ejecuciones")}
          />
        </>
      )}
      </LoadSwap>
    </div>
  );
}

function RunCard({ org, project, run }: { org: string; project: string; run: AgentRun }) {
  const failed = run.isFailure || run.errorCount > 0;
  const text = failed ? (run.errorCount ? `${run.errorCount} error${run.errorCount === 1 ? "" : "es"}` : run.status || "fallida") : "ok";
  return (
    <DataCard
      title={
        <Link to={runPath(org, project, run)} className="perf-name">
          {run.name}
        </Link>
      }
      subtitle={run.models.join(", ") || undefined}
      aside={<span className={failed ? "perf-bad" : "perf-ok"}>{text}</span>}
      fields={[
        ["Duración", formatMs(run.durationMs)],
        ["Cuándo", <RelTime value={run.timestamp} />],
        ["LLM / herramientas", `${run.llmCalls} / ${run.toolCalls}`],
        ["Tokens entrada / salida", `${formatTokens(run.inputTokens)} / ${formatTokens(run.outputTokens)}`],
      ]}
    />
  );
}

const runPath = (org: string, project: string, run: AgentRun) => `/${org}/${project}/ai/runs/${run.id}`;

function runFailed(run: AgentRun) {
  return run.isFailure || run.errorCount > 0;
}

function RunStatus({ run }: { run: AgentRun }) {
  const failed = runFailed(run);
  return (
    <span className={failed ? "perf-bad" : "perf-ok"}>
      {failed ? (run.errorCount ? `${run.errorCount} error${run.errorCount === 1 ? "" : "es"}` : run.status || "fallida") : "ok"}
    </span>
  );
}

function RunName({ org, project, run }: { org: string; project: string; run: AgentRun }) {
  return (
    <div className="perf-name-cell">
      <Link to={runPath(org, project, run)} className="perf-name">
        {run.name}
      </Link>
      <span className="muted small">
        {run.models.join(", ") || "—"}
        {run.scores.negative > 0 && (
          <span className="perf-bad">
            {" "}
            · <Icon name="thumbsDown" size={12} /> {run.scores.negative}
          </span>
        )}
      </span>
    </div>
  );
}

function RunDetails({ org, project, run }: { org: string; project: string; run: AgentRun }) {
  return (
    <TechList
      items={[
        ["Llamadas a modelos", formatCount(run.llmCalls)],
        ["Llamadas a herramientas", run.toolCalls ? `${formatCount(run.toolCalls)} · ${run.tools.join(", ")}` : "0"],
        ["Tokens de entrada", formatTokens(run.inputTokens)],
        ["Tokens en caché", formatTokens(run.cachedTokens)],
        ["Tokens de salida", formatTokens(run.outputTokens)],
        ["Entorno", run.environment || "—"],
        ["Release", run.release || "—"],
        ...(run.tags.length ? ([["Etiquetas", run.tags.map(([k, v]) => `${k}: ${v}`).join(" · ")]] as [string, string][]) : []),
      ]}
    >
      <div className="flex flex-wrap gap-2">
        <Link to={runPath(org, project, run)} className={buttonVariants({ size: "sm" })}>
          <Icon name="play" size={14} /> Ver cómo pasó
        </Link>
        <Link to={`/${org}/traces/${run.traceId}?span=${run.spanId}`} className={buttonVariants({ variant: "outline", size: "sm" })}>
          <Icon name="navigation" size={14} /> Ver traza
        </Link>
      </div>
    </TechList>
  );
}
