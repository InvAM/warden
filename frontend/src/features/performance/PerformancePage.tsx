import { Term, TermIcon, type GlossaryKey } from "../../components/Term";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useOrg, useProject, useCanWrite } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { EmptyState, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { BarChart } from "../../components/Charts";
import { Tabs } from "../../components/Tabs";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { perfApi, type PerfIssue, type TransactionGroup } from "./api";
import { bucketFormatter } from "./charts";
import {
  FilterBar,
  PerfHeadline,
  PerfTechMetrics,
  PeriodEmpty,
  filterQuery,
  formatMs,
  formatPct,
  formatRate,
  neverSentTransactions,
  usePerfFilters,
  usePerfOptions,
} from "./shared";
import { SdkGuide } from "./SdkGuide";
import { tracingSnippet } from "./snippets";
import { LoadSwap } from "../../components/motion";
import { useToast } from "../../components/feedback";
import { Icon } from "../../components/Icon";
import { errorMessage } from "../../api";
import { Switch } from "../../components/ui/switch";
import "./performance.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { DataCard, DataCardList } from "../../components/DataCard";

type View = "transactions" | "issues";
type SortKey = "count" | "tpm" | "p50" | "p75" | "p95" | "failureRate" | "apdex" | "name";

// Plain columns always; the specialist ones (rate, percentiles, Apdex) only with "Columnas técnicas" on.
const COLUMNS: { key: SortKey; label: string; term?: GlossaryKey; tech?: boolean }[] = [
  { key: "count", label: "Transacciones" },
  { key: "p50", label: "Tiempo típico", term: "p50" },
  { key: "failureRate", label: "Fallos" },
  { key: "tpm", label: "Ritmo", term: "tpm", tech: true },
  { key: "p75", label: "p75", term: "p75", tech: true },
  { key: "p95", label: "p95", term: "p95", tech: true },
  { key: "apdex", label: "Apdex", term: "apdex", tech: true },
];
const TECH_KEY = "warden.perf.techColumns";
function readTech(): boolean {
  try {
    return localStorage.getItem(TECH_KEY) === "1";
  } catch {
    return false;
  }
}

export function PerformancePage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Rendimiento · ${project.name}`);
  const [filters, setFilters] = usePerfFilters();
  const [view, setView] = useState<View>("transactions");
  const [sort, setSort] = useState<SortKey>("count");
  const [page, setPage] = useState(1);
  const [tech, setTechState] = useState(readTech);
  const setTech = (on: boolean) => {
    setTechState(on);
    if (!on && COLUMNS.find((c) => c.key === sort)?.tech) setSort("count");
    try {
      localStorage.setItem(TECH_KEY, on ? "1" : "0");
    } catch {
      /* private mode: the toggle just does not persist */
    }
  };
  const columns = COLUMNS.filter((c) => tech || !c.tech);
  const list = useAsync(
    () => perfApi.transactions(org.slug, project.slug, filters, { sort, order: sort === "name" ? "asc" : "desc", page }),
    [org.slug, project.slug, filters, sort, page],
  );
  const series = useAsync(() => perfApi.series(org.slug, project.slug, filters), [org.slug, project.slug, filters]);
  const options = usePerfOptions(org.slug, project.slug);
  const base = `/${org.slug}/${project.slug}/performance`;
  const totals = list.data?.totals;
  // A5 / G1: a project that never sent a transaction gets the setup guide instead of zeros, tabs and filters. No
  // environments or releases seen is the hint; an empty list confirms it (transactions may carry neither tag).
  const optionsEmpty = neverSentTransactions(options);
  const never = optionsEmpty && !!list.data && list.data.results.length === 0;

  return (
    <div className="page page-wide perf-page">
      <PageHeader
        title="Rendimiento"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Rendimiento" },
        ]}
        description={
          <>
            Qué tan rápido responde tu app: cada fila es una operación (una ruta, una tarea). Los tiempos salen de las transacciones que
            envía el <Term k="sdk">SDK</Term> con <code>traces_sample_rate</code>.
          </>
        }
      />

      {never ? (
        <SdkGuide
          icon="activity"
          title="Mide cuánto tardan tus operaciones"
          intro={
            <>
              Todavía no llegó ninguna transacción a este proyecto. Con el tracing activado verás aquí cuántas peticiones atiende tu app,
              cuánto tardan, cuáles fallan y las consultas N+1 de cada ruta.
            </>
          }
          snippet={tracingSnippet}
          steps={[
            <>
              <strong>Despliega</strong> y genera tráfico: abre unas páginas o llama a tus endpoints.
            </>,
            <>
              <strong>Vuelve aquí.</strong> Las transacciones aparecen en segundos, agrupadas por nombre.
            </>,
          ]}
          action={
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                options.reload();
                list.reload();
              }}
            >
              <Icon name="refresh" size={14} /> Comprobar de nuevo
            </Button>
          }
        />
      ) : (options.loading && !options.data) || (optionsEmpty && !list.data && !list.error) ? (
        <LoadingBlock rows={6} />
      ) : (
      <>
      <Tabs
        idPrefix="perf-view"
        label="Vista"
        value={view}
        onChange={setView}
        tabs={[
          { id: "transactions", label: "Transacciones" },
          { id: "issues", label: "Problemas N+1" },
        ]}
      />

      {view === "issues" ? (
        <PerfIssues org={org.slug} project={project.slug} />
      ) : (
        <>
          <FilterBar org={org.slug} project={project.slug} filters={filters} onChange={setFilters} options={options} />
          {list.error && !list.data && <ErrorState message={list.error} onRetry={list.reload} />}
          <LoadSwap loading={!list.error && !list.data} skeleton={<LoadingBlock rows={6} />}>
          {totals && totals.count > 0 && (
            <>
              <PerfHeadline stats={totals} />
              <PerfTechMetrics stats={totals} apdexThreshold={list.data?.apdexThreshold} />
            </>
          )}
          {series.data && totals && totals.count > 0 && (
            <section className="panel perf-panel" aria-labelledby="perf-throughput">
              <h2 id="perf-throughput" className="panel-title">
                Transacciones por intervalo
              </h2>
              <BarChart
                data={series.data.points.map((p) => p.count)}
                buckets={series.data.points.map((p) => new Date(p.t))}
                formatBucket={bucketFormatter(series.data.bucketSeconds)}
                formatTick={bucketFormatter(series.data.bucketSeconds)}
                unit="transacciones"
                label="Transacciones por intervalo"
              />
            </section>
          )}
          {list.data && list.data.results.length === 0 && (
            <PeriodEmpty title="No hay transacciones en este periodo" filters={filters} onChange={setFilters}>
              Este proyecto sí envió transacciones antes: amplía el rango o quita filtros para verlas.
            </PeriodEmpty>
          )}
          {list.data && list.data.results.length > 0 && (
            <section className="panel perf-panel" aria-label="Transacciones">
              <div className="perf-table-head">
                <h2 className="panel-title">Operaciones</h2>
                <label className="perf-tech-toggle" htmlFor="perf-tech-cols">
                  <Switch id="perf-tech-cols" checked={tech} onCheckedChange={setTech} />
                  Columnas técnicas
                </label>
              </div>
              <DataCardList label="Transacciones">
                {list.data.results.map((t) => (
                  <DataCard
                    key={t.name}
                    title={
                      <Link to={`${base}/summary?transaction=${encodeURIComponent(t.name)}&${filterQuery(filters)}`} className="perf-name">
                        {t.name}
                      </Link>
                    }
                    subtitle={t.op}
                    aside={(t.failureRate ?? 0) > 0 ? <span className="perf-bad">{formatPct(t.failureRate)} fallos</span> : undefined}
                    fields={[
                      ["Transacciones", formatCount(t.count)],
                      ["Tiempo típico", formatMs(t.p50)],
                      ...(tech ? ([["p95", formatMs(t.p95)]] as [string, string][]) : []),
                      ["Última", <RelTime value={t.lastSeen} />],
                    ]}
                  />
                ))}
              </DataCardList>
              <div className="table-scroll hidden sm:block">
                <table className="data-table perf-table">
                  <thead>
                    <tr>
                      <th>
                        <SortButton active={sort === "name"} onClick={() => setSort("name")}>
                          Transacción
                        </SortButton>
                      </th>
                      {columns.map((c) => (
                        <th key={c.key} className="perf-num" aria-sort={sort === c.key ? "descending" : undefined}>
                          <span className="inline-flex items-center justify-end gap-0.5">
                            <SortButton active={sort === c.key} onClick={() => setSort(c.key)}>
                              {c.label}
                            </SortButton>
                            {c.term && <TermIcon k={c.term} label={c.label} />}
                          </span>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="stagger">
                    {list.data.results.map((t) => (
                      <TransactionRow key={t.name} t={t} tech={tech} href={`${base}/summary?transaction=${encodeURIComponent(t.name)}&${filterQuery(filters)}`} />
                    ))}
                  </tbody>
                </table>
              </div>
              {list.data.pages > 1 && (
                <nav className="pager" aria-label="Paginación">
                  <span className="muted small">
                    Página {list.data.page} de {list.data.pages}
                  </span>
                  <div className="pager-btns">
                    <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                      Anterior
                    </Button>
                    <Button type="button" variant="outline" size="sm" disabled={page >= list.data.pages} onClick={() => setPage(page + 1)}>
                      Siguiente
                    </Button>
                  </div>
                </nav>
              )}
            </section>
          )}
          </LoadSwap>
        </>
      )}
      </>
      )}
    </div>
  );
}

function SortButton({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button type="button" className={`perf-sort${active ? " is-active" : ""}`} onClick={onClick}>
      {children}
      {active && <span aria-hidden="true"> ↓</span>}
    </button>
  );
}

function TransactionRow({ t, href, tech }: { t: TransactionGroup; href: string; tech: boolean }) {
  return (
    <tr>
      <td>
        <div className="perf-name-cell">
        <Link to={href} className="perf-name">
          {t.name}
        </Link>
        <span className="muted small">
          {t.op} · <RelTime value={t.lastSeen} />
        </span>
        </div>
      </td>
      <td className="perf-num">{formatCount(t.count)}</td>
      <td className="perf-num">{formatMs(t.p50)}</td>
      <td className={`perf-num${(t.failureRate ?? 0) > 0 ? " perf-bad" : ""}`}>{formatPct(t.failureRate)}</td>
      {tech && (
        <>
          <td className="perf-num">{formatRate(t.tpm)}</td>
          <td className="perf-num">{formatMs(t.p75)}</td>
          <td className="perf-num">{formatMs(t.p95)}</td>
          <td className="perf-num">{t.apdex === null ? "—" : t.apdex.toFixed(2)}</td>
        </>
      )}
    </tr>
  );
}

function PerfIssues({ org, project }: { org: string; project: string }) {
  const [status, setStatus] = useState("unresolved");
  const canWrite = useCanWrite();
  const toast = useToast();
  const state = useAsync(() => perfApi.issues(org, project, status), [org, project, status]);
  const update = async (issue: PerfIssue, next: PerfIssue["status"], { undo = true }: { undo?: boolean } = {}) => {
    try {
      await perfApi.updateIssue(org, project, issue.id, next);
      state.reload();
      if (!undo) return;
      // P1: resolve / ignore are one click, so they are undoable instead of confirmed.
      const prev = issue.status;
      toast.success(next === "resolved" ? "Problema N+1 corregido" : next === "ignored" ? "Problema N+1 ignorado" : "Problema N+1 reabierto", {
        action: { label: "Deshacer", onClick: () => void update({ ...issue, status: next }, prev, { undo: false }) },
      });
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
  return (
    <section className="perf-section" aria-label="Problemas de rendimiento">
      <div className="perf-toolbar">
        <Tabs
          idPrefix="perf-issue-status"
          label="Estado"
          variant="segmented"
          value={status}
          onChange={setStatus}
          tabs={[
            { id: "unresolved", label: "Pendientes", count: state.data?.counts.unresolved },
            { id: "resolved", label: "Corregidos", count: state.data?.counts.resolved },
            { id: "ignored", label: "Ignorados", count: state.data?.counts.ignored },
          ]}
        />
      </div>
      {state.error && <ErrorState message={state.error} onRetry={state.reload} />}
      <LoadSwap loading={!state.error && !state.data} skeleton={<LoadingBlock rows={3} />}>
      {state.data && state.data.results.length === 0 && (
        <EmptyState icon="database" title={status === "unresolved" ? "Sin problemas N+1 pendientes" : "Nada por aquí"}>
          Te avisamos cuando una transacción repite la misma consulta en secuencia dentro de un paso (N+1).
        </EmptyState>
      )}
      {state.data && state.data.results.length > 0 && (
        <ul className="perf-issue-list panel stagger">
          {state.data.results.map((i) => (
            <li key={i.id} className="perf-issue">
              <div className="perf-issue-main">
                <span className="perf-issue-title">
                  Consulta repetida <strong>{i.repeats} veces</strong> en <strong>{i.transaction}</strong>
                </span>
                <code className="perf-query">{i.title}</code>
                <span className="perf-issue-meta">
                  {formatMs(i.durationMs)} en total · visto {formatCount(i.count)} {i.count === 1 ? "vez" : "veces"} · última vez <RelTime value={i.lastSeen} />
                </span>
              </div>
              <div className="perf-issue-actions">
                {i.lastTraceId && (
                  <Link className={buttonVariants({ variant: "ghost", size: "sm" })} to={`/${org}/traces/${i.lastTraceId}`}>
                    Ver traza
                  </Link>
                )}
                {canWrite && i.status !== "resolved" && (
                  <Button type="button" variant="outline" size="sm" onClick={() => update(i, "resolved")}>
                    Marcar corregido
                  </Button>
                )}
                {canWrite && i.status !== "ignored" && (
                  <Button type="button" variant="ghost" size="sm" onClick={() => update(i, "ignored")}>
                    Ignorar
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      </LoadSwap>
    </section>
  );
}
