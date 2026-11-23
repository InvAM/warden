// Trazabilidad: everything that ran in the project in one page. Pick an operation (AI or not) or an error on the
// left; its whole scenario opens on the right — what happened, every step, the errors with their stack trace and
// suggested improvements, the AI runs, the logs and the session recording — as sections of the same page.
// Nothing here navigates away or opens a modal: selection, section, step and error live in the URL
// (`?sel=…&ver=…&paso=…&error=…`), so the browser's back button walks through what was looked at.
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { ErrorState, KVTable, LevelBadge, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { ExceptionChain } from "../../components/event/StackTrace";
import { Breadcrumbs } from "../../components/event/EventSections";
import { Disclosure } from "../../components/Disclosure";
import { FilterSelect } from "../../components/FilterSelect";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { absoluteTime } from "../../lib/time";
import { cn } from "../../lib/cn";
import { perfApi, type AgentRunDetail, type Period } from "../performance/api";
import { RunDiagram, RunLegend, RunPlayer, Sentence, usePlayback } from "../performance/RunPage";
import { RunOpinions } from "../performance/RunOpinions";
import { AiPage } from "../performance/AiPage";
import { Conversation } from "./Conversation";
import { AI_KINDS, buildRunTree, findNode, finishReasonText, flattenTree, kindMeta, playbackLength, slowestStep, stepPhrase, tellStory, type RunNode } from "../performance/runTree";
import { formatMs, formatTokens } from "../performance/shared";
import { replaysApi } from "../replays/api";
import { traceApi, type ActivityFilters, type ActivityItem, type Scenario, type ScenarioError } from "./api";
import { traceToRun } from "./traceRun";
import { Suggestions } from "./Suggestions";
import "../performance/performance.css";
import "../performance/run.css";
import "./traza.css";

const ReplayPlayer = lazy(() => import("../replays/Player"));

type View = "resumen" | "pasos" | "errores" | "ia" | "logs" | "grabacion";
const PERIODS: { id: Period; label: string }[] = [
  { id: "1h", label: "Última hora" },
  { id: "24h", label: "24 horas" },
  { id: "7d", label: "7 días" },
  { id: "14d", label: "14 días" },
];
const KIND_LABEL = { ai: "IA", normal: "Proceso", error: "Error" } as const;
const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"];

export function TrazabilidadPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Trazabilidad · ${project.name}`);
  const [params, setParams] = useSearchParams();
  const filters: ActivityFilters = {
    q: params.get("q") ?? "",
    status: (params.get("estado") as ActivityFilters["status"]) ?? "",
    kind: (params.get("tipo") as ActivityFilters["kind"]) ?? "",
    period: (params.get("periodo") as Period) ?? "24h",
    negative: params.get("opinion") === "negativa",
    method: params.get("metodo") ?? "",
  };
  const sel = params.get("sel");

  /** Update URL params; `push` adds a history entry (so "back" returns to the previous view inside the page). */
  const patch = useCallback(
    (changes: Record<string, string | null>, push = false) =>
      setParams(
        (p) => {
          const next = new URLSearchParams(p);
          for (const [k, v] of Object.entries(changes)) {
            if (v) next.set(k, v);
            else next.delete(k);
          }
          return next;
        },
        { replace: !push },
      ),
    [setParams],
  );

  return (
    <div className={cn("page page-wide perf-page run-page tz-page", sel && "has-sel")}>
      <PageHeader
        title="Trazabilidad"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: project.name, to: `/${org.slug}/${project.slug}` }, { label: "Trazabilidad" }]}
      >
        <p className="page-sub">
          Todo lo que corrió en el proyecto: procesos normales, agentes de IA y errores. Elige uno y verás su recorrido completo aquí mismo.
        </p>
      </PageHeader>
      <FilterBar filters={filters} patch={patch} />
      <div className="tz">
        <ActivityList org={org.slug} project={project.slug} filters={filters} sel={sel} patch={patch} />
        <section className="tz-detail" aria-label="Detalle">
          {sel ? (
            <ScenarioPane key={sel} org={org.slug} project={project.slug} sel={sel} params={params} patch={patch} />
          ) : filters.kind === "ai" ? (
            <AiPage embedded period={filters.period} />
          ) : (
            <div className="tz-empty">
              <Icon name="layers" size={28} />
              <p>Elige una operación o un error de la lista para ver todo su recorrido.</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- Filters

/** One bar across the page, above the list and the detail: search, status, kind and period. */
function FilterBar({ filters, patch }: { filters: ActivityFilters; patch: (c: Record<string, string | null>, push?: boolean) => void }) {
  const [query, setQuery] = useState(filters.q);
  // Debounced search.
  useEffect(() => {
    if (query === filters.q) return;
    const t = window.setTimeout(() => patch({ q: query || null }), 300);
    return () => window.clearTimeout(t);
  }, [query, filters.q, patch]);

  const chip = (param: string, value: string, label: string, current: string) => (
    <button type="button" className="tz-chip" aria-pressed={current === value} onClick={() => patch({ [param]: value || null })}>
      {label}
    </button>
  );

  return (
    <div className="tz-filters" role="search" aria-label="Filtros">
      <div className="tz-filters-row tz-filters-top">
        <div className="tz-search">
          <Icon name="search" size={15} />
          <Input
            type="search"
            className="pl-9"
            placeholder="Buscar por nombre, p. ej. consultar_stock"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label="Buscar operación"
          />
        </div>
        <FilterSelect
          id="tz-metodo"
          label="Método"
          value={filters.method ?? ""}
          onChange={(v) => patch({ metodo: v || null })}
          options={[{ id: "", label: "Todos los métodos" }, ...METHODS.map((m) => ({ id: m, label: m }))]}
        />
        <FilterSelect id="tz-periodo" label="Periodo" icon="clock" value={filters.period} onChange={(v) => patch({ periodo: v })} options={PERIODS} />
      </div>
      <div className="tz-filters-row">
        <div className="tz-chips" role="group" aria-label="Estado">
          <span className="tz-filter-label">Estado</span>
          {chip("estado", "", "Todos", filters.status)}
          {chip("estado", "ok", "Correctos", filters.status)}
          {chip("estado", "error", "Con error", filters.status)}
        </div>
        <div className="tz-chips" role="group" aria-label="Tipo">
          <span className="tz-filter-label">Tipo</span>
          {chip("tipo", "", "Todo", filters.kind)}
          {chip("tipo", "normal", "Procesos", filters.kind)}
          {chip("tipo", "ai", "IA", filters.kind)}
          {chip("tipo", "error", "Errores sueltos", filters.kind)}
          {filters.kind === "ai" && (
            <button
              type="button"
              className="tz-chip"
              aria-pressed={!!filters.negative}
              onClick={() => patch({ opinion: filters.negative ? null : "negativa" })}
            >
              <Icon name="thumbsDown" size={12} /> Con opinión negativa
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- List

function ActivityList({
  org,
  project,
  filters,
  sel,
  patch,
}: {
  org: string;
  project: string;
  filters: ActivityFilters;
  sel: string | null;
  patch: (c: Record<string, string | null>, push?: boolean) => void;
}) {
  const [items, setItems] = useState<ActivityItem[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const key = `${org}|${project}|${filters.q}|${filters.status}|${filters.kind}|${filters.period}|${filters.negative}|${filters.method}`;

  const load = useCallback(
    async (before?: string) => {
      setLoading(true);
      setError(null);
      try {
        const page = await traceApi.activity(org, project, filters, before);
        setItems((prev) => (before ? [...prev, ...page.results] : page.results));
        setNext(page.next);
      } catch (e) {
        setError(e instanceof Error ? e.message : "No se pudo cargar.");
      } finally {
        setLoading(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [key],
  );
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <aside className="tz-list" aria-label="Operaciones y errores">
      {error && <ErrorState message={error} onRetry={() => load()} />}
      {!error && items.length === 0 && !loading && (
        <p className="tz-none muted small">Nada en este periodo con esos filtros. Amplía el periodo o quita filtros.</p>
      )}
      <ul className="tz-items">
        {items.map((item) => {
          const id = `${item.type === "error" ? "err" : "op"}:${item.id}`;
          return (
            <li key={id}>
              <button
                type="button"
                className={cn("tz-item", `is-${item.status}`)}
                aria-current={sel === id ? "true" : undefined}
                onClick={() => patch({ sel: id, ver: null, paso: null, error: null }, true)}
              >
                <span className="tz-dot" aria-hidden="true" />
                <span className="tz-item-main">
                  <span className="tz-item-name">{item.name}</span>
                  <span className="tz-item-meta">
                    <span className={cn("tz-kind", `k-${item.kind}`)}>{KIND_LABEL[item.kind]}</span>
                    {item.method && !item.name.startsWith(`${item.method} `) && <span className="tz-kind tz-method">{item.method}</span>}
                    <span className="tz-item-state">
                      {item.status === "ok" ? "Correcto" : item.errorCount ? `${item.errorCount} error${item.errorCount === 1 ? "" : "es"}` : "Con error"}
                    </span>
                    {item.durationMs !== undefined && <> · {formatMs(item.durationMs)}</>}
                  </span>
                  {item.ai && (
                    <span className="tz-item-meta tz-item-ai">
                      {item.ai.agents.length > 0 && <>{item.ai.agents.join(", ")} · </>}
                      {formatTokens(item.ai.totalTokens)} tokens · {item.ai.llmCalls} al modelo · {item.ai.toolCalls} herramientas
                      {item.ai.negative && (
                        <span className="perf-bad">
                          {" "}
                          · <Icon name="thumbsDown" size={11} />
                        </span>
                      )}
                    </span>
                  )}
                </span>
                <RelTime value={item.timestamp} className="tz-item-time" />
              </button>
            </li>
          );
        })}
      </ul>
      {loading && <LoadingBlock rows={items.length ? 1 : 6} />}
      {next && !loading && (
        <Button type="button" variant="outline" size="sm" className="tz-more" onClick={() => load(next)}>
          Cargar más antiguos
        </Button>
      )}
    </aside>
  );
}

// ---------------------------------------------------------------- Scenario

function ScenarioPane({
  org,
  project,
  sel,
  params,
  patch,
}: {
  org: string;
  project: string;
  sel: string;
  params: URLSearchParams;
  patch: (c: Record<string, string | null>, push?: boolean) => void;
}) {
  const [type, id] = sel.split(":") as ["op" | "err", string];
  const state = useAsync(() => traceApi.scenario(org, project, type === "err" ? "error" : "operation", id), [org, project, sel]);
  const sc = state.data;
  // A trace that only holds the error itself (no transaction or span stored) has no steps to draw.
  const run = useMemo(
    () => (sc?.trace && sc.trace.transactions.length + sc.trace.spans.length > 0 ? traceToRun(sc.trace, sc) : null),
    [sc],
  );

  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!sc) return <LoadingBlock rows={8} />;

  const failed = sc.errors.length > 0 || !!run?.isFailure;
  const views: { id: View; label: string }[] = [
    { id: "resumen", label: "Resumen" },
    ...(run ? [{ id: "pasos" as const, label: `Pasos (${run.steps.length})` }] : []),
    ...(sc.errors.length ? [{ id: "errores" as const, label: `Errores (${sc.errors.length})` }] : []),
    ...(sc.runs.length ? [{ id: "ia" as const, label: "IA" }] : []),
    ...(sc.logs.length ? [{ id: "logs" as const, label: `Logs (${sc.logs.length})` }] : []),
    ...(sc.replays.length ? [{ id: "grabacion" as const, label: "Grabación" }] : []),
  ];
  const wanted = params.get("ver") as View | null;
  const view: View = wanted && views.some((v) => v.id === wanted) ? wanted : !run && sc.errors.length ? "errores" : "resumen";
  const go = (v: View, extra: Record<string, string | null> = {}) => patch({ ver: v, ...extra }, true);

  return (
    <div className="tz-scn">
      <button type="button" className="tz-back" onClick={() => patch({ sel: null, ver: null, paso: null, error: null }, true)}>
        <Icon name="undo" size={14} /> Volver a la lista
      </button>
      <header className="tz-scn-head">
        <div className="min-w-0">
          <h2 className="tz-scn-title">{sc.focus.name}</h2>
          <p className="tz-scn-meta">
            <span className={cn("tz-status", failed ? "is-error" : "is-ok")}>
              <Icon name={failed ? "alert" : "check"} size={13} /> {failed ? "Con error" : "Correcto"}
            </span>
            {run && (
              <>
                <span>{formatMs(run.durationMs)}</span>
                <span title={absoluteTime(run.timestamp)}>
                  <RelTime value={run.timestamp} />
                </span>
                {run.environment && <span>{run.environment}</span>}
                {run.totalTokens > 0 && <span>{formatTokens(run.totalTokens)} tokens</span>}
              </>
            )}
            {!run && sc.errors[0] && <RelTime value={sc.errors[0].timestamp} />}
          </p>
        </div>
      </header>
      <Tabs idPrefix="tz-view" label="Secciones del recorrido" value={view} onChange={(v) => go(v)} tabs={views} />

      <div className="tz-view" key={view}>
        {view === "resumen" && <Summary org={org} project={project} sc={sc} run={run} go={go} />}
        {view === "pasos" && run && <Steps org={org} project={project} sc={sc} run={run} stepId={params.get("paso")} patch={patch} go={go} />}
        {view === "errores" && <Errors org={org} project={project} errors={sc.errors} openId={params.get("error")} patch={patch} />}
        {view === "ia" && <AiRuns org={org} sc={sc} go={go} />}
        {view === "logs" && <Logs sc={sc} run={run} go={go} />}
        {view === "grabacion" && <Recording org={org} sc={sc} />}
      </div>
    </div>
  );
}

type Go = (v: View, extra?: Record<string, string | null>) => void;

function Summary({ org, project, sc, run, go }: { org: string; project: string; sc: Scenario; run: AgentRunDetail | null; go: Go }) {
  const root = useMemo(() => (run ? buildRunTree(run) : null), [run]);
  const story = useMemo(() => (root && run ? tellStory(root, run) : null), [root, run]);
  const slow = useMemo(() => (root ? slowestStep(root) : null), [root]);
  const first = sc.errors[0];
  // Leaf-most failures first: the step that actually broke, not the parents that failed because of it.
  const failedSteps = (run?.steps ?? []).filter((s) => s.isFailure && s.spanId !== run?.rootSpanId).reverse();
  return (
    <div className="tz-cols">
      <div className="tz-block">
        <h3 className="tz-h">Qué pasó</h3>
        {story ? (
          <>
            <ol className="run-story-list">
              {story.sentences.map((s, i) => (
                <li key={s.nodeId + i}>
                  <button type="button" className={cn("run-sentence", `is-${s.tone}`)} onClick={() => go("pasos", { paso: s.nodeId })}>
                    <span className="run-sentence-n" aria-hidden="true">
                      {i + 1}
                    </span>
                    <Sentence s={s} />
                  </button>
                </li>
              ))}
            </ol>
            {story.hidden > 0 && <p className="muted small run-story-more">Y {story.hidden} pasos más: están en «Pasos».</p>}
            <p className={cn("run-ending", `is-${story.ending.tone}`)}>
              <Icon name={story.ending.tone === "bad" ? "alert" : "check"} size={16} />
              <Sentence s={story.ending} />
            </p>
            {slow && (
              <button type="button" className="run-insight" onClick={() => go("pasos", { paso: slow.node.id })}>
                <Icon name="timer" size={16} />
                <span>
                  Lo que más hizo esperar: <strong>{stepPhrase(slow.node)}</strong>, {Math.round(slow.share * 100)} % del tiempo.
                </span>
              </button>
            )}
          </>
        ) : (
          <p className="muted small">
            Este error llegó sin una operación medida (la app no envió su traza). Aun así tienes el stack trace y las mejoras sugeridas.
          </p>
        )}
      </div>
      <div className="tz-block">
        {first ? (
          <>
            <h3 className="tz-h">El error</h3>
            <button type="button" className="tz-errcard" onClick={() => go("errores", { error: first.eventId })}>
              <LevelBadge level={first.level} />
              <span className="tz-errcard-title">{first.title}</span>
              <span className="muted small">{first.culprit || first.shortId}</span>
              <span className="tz-link">
                Ver stack trace <Icon name="arrowRight" size={13} />
              </span>
            </button>
            {sc.errors.length > 1 && (
              <button type="button" className="tz-link tz-more-errors" onClick={() => go("errores")}>
                y {sc.errors.length - 1} error{sc.errors.length === 2 ? "" : "es"} más
              </button>
            )}
            <h3 className="tz-h mt-5">Mejoras sugeridas</h3>
            <Suggestions org={org} project={first.projectSlug || project} eventId={first.eventId} items={first.suggestions} />
          </>
        ) : failedSteps.length > 0 ? (
          <>
            <h3 className="tz-h">Dónde falló</h3>
            <p className="muted small">La app no registró un error con stack trace, pero {failedSteps.length === 1 ? "este paso terminó" : "estos pasos terminaron"} mal:</p>
            {failedSteps.slice(0, 4).map((s) => (
              <button key={s.spanId} type="button" className="tz-errcard mt-2" onClick={() => go("pasos", { paso: s.spanId })}>
                <span className="tz-errcard-title">{s.label}</span>
                <span className="muted small">
                  {kindMeta(s.kind).name} · {s.status || "falló"} · {formatMs(s.durationMs)}
                </span>
                <span className="tz-link">
                  Ver el paso <Icon name="arrowRight" size={13} />
                </span>
              </button>
            ))}
          </>
        ) : (
          <>
            <h3 className="tz-h">Estado</h3>
            <p className="tz-allgood">
              <Icon name="check" size={16} /> Terminó sin errores registrados.
            </p>
          </>
        )}
        <h3 className="tz-h mt-5">También en este recorrido</h3>
        <ul className="tz-also">
          {sc.runs.length > 0 && (
            <li>
              <button type="button" onClick={() => go("ia")}>
                <Icon name="bot" size={14} /> {sc.runs.length} ejecución{sc.runs.length === 1 ? "" : "es"} de IA
              </button>
            </li>
          )}
          {sc.logs.length > 0 && (
            <li>
              <button type="button" onClick={() => go("logs")}>
                <Icon name="logs" size={14} /> {sc.logs.length} líneas de log
              </button>
            </li>
          )}
          {sc.replays.length > 0 && (
            <li>
              <button type="button" onClick={() => go("grabacion")}>
                <Icon name="video" size={14} /> Grabación de la sesión del usuario
              </button>
            </li>
          )}
          {sc.runs.length + sc.logs.length + sc.replays.length === 0 && <li className="muted small">Sin logs, IA ni grabación ligados a este recorrido.</li>}
        </ul>
      </div>
    </div>
  );
}

function Steps({
  org,
  project,
  sc,
  run,
  stepId,
  patch,
  go,
}: {
  org: string;
  project: string;
  sc: Scenario;
  run: AgentRunDetail;
  stepId: string | null;
  patch: (c: Record<string, string | null>, push?: boolean) => void;
  go: Go;
}) {
  const root = useMemo(() => buildRunTree(run), [run]);
  const rows = useMemo(() => (root ? flattenTree(root) : []), [root]);
  const player = usePlayback(run.durationMs, playbackLength(run));
  const selected = root && stepId ? findNode(root, stepId) : null;
  useEffect(() => {
    if (stepId) document.getElementById(`rt-${stepId}`)?.scrollIntoView({ block: "nearest" });
  }, [stepId]);
  if (!root) return <p className="muted small">No hay pasos guardados para esta operación.</p>;
  return (
    <div className={cn("tz-steps", selected && "has-step")}>
      <div className="tz-tree">
        <RunLegend />
        <RunPlayer run={run} rows={rows} player={player} />
        <RunDiagram
          rows={rows}
          total={run.durationMs}
          t={player.t}
          playing={player.started}
          selectedId={selected?.id ?? null}
          focusId={null}
          onSelect={(id) => patch({ paso: id }, true)}
        />
      </div>
      {selected && <StepPanel org={org} project={project} sc={sc} node={selected} onClose={() => patch({ paso: null })} go={go} />}
    </div>
  );
}

/** The selected step, beside the tree (never a modal). */
function StepPanel({
  org,
  project,
  sc,
  node,
  onClose,
  go,
}: {
  org: string;
  project: string;
  sc: Scenario;
  node: RunNode;
  onClose: () => void;
  go: Go;
}) {
  const s = node.step;
  const meta = kindMeta(s.kind);
  const reason = finishReasonText(s.finishReason);
  const spanIds = new Set(node.group ? node.group.map((g) => g.spanId) : [s.spanId]);
  const logs = sc.logs.filter((l) => l.spanId && spanIds.has(l.spanId));
  const rows: [string, React.ReactNode][] = [
    ["Qué es", meta.name],
    ["Empezó", `${formatMs(node.start)} después del inicio`],
    ["Duró", formatMs(node.end - node.start)],
    ["Resultado", node.failed ? <span className="perf-bad">falló{s.status ? ` (${s.status})` : ""}</span> : <span className="perf-ok">bien</span>],
  ];
  if (!node.group) {
    if (s.model) rows.push(["Modelo", <code>{s.model}</code>]);
    if (reason) rows.push(["Cómo terminó", reason.text]);
    if (s.ttftMs != null) rows.push(["Primera palabra", formatMs(s.ttftMs)]);
    if (s.inputTokens || s.outputTokens) rows.push(["Tokens", `${formatTokens(s.inputTokens ?? 0)} entrada · ${formatTokens(s.outputTokens ?? 0)} salida`]);
    rows.push(["Operación técnica", <code>{s.op}</code>]);
  }
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    const el = panel.current;
    if (!el || !window.matchMedia("(max-width: 1100px)").matches) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView({ block: "start", behavior: reduce ? "auto" : "smooth" });
  }, [node.id]);
  return (
    <aside className="tz-step" aria-label="Detalle del paso" ref={panel}>
      <div className="tz-step-head">
        <h3 className="tz-h">{s.label}</h3>
        <button type="button" className="tz-x" onClick={onClose} aria-label="Cerrar detalle del paso">
          <Icon name="x" size={14} />
        </button>
      </div>
      <KVTable mono={false} rows={rows} />
      {node.group && (
        <ul className="run-group-list">
          {node.group.map((g) => (
            <li key={g.spanId}>
              <code>{g.label}</code>
              <span className={cn("small", g.isFailure ? "perf-bad" : "muted")}>{formatMs(g.durationMs)}</span>
            </li>
          ))}
        </ul>
      )}
      {!node.group && AI_KINDS.has(s.kind) && sc.traceId && (
        <Conversation key={s.spanId} org={org} project={project} traceId={sc.traceId} spanId={s.spanId} kind={s.kind} />
      )}
      {node.errors.map((e) => (
        <button key={e.eventId} type="button" className="tz-errcard" onClick={() => go("errores", { error: e.eventId })}>
          <LevelBadge level={e.level} />
          <span className="tz-errcard-title">{e.title}</span>
          <span className="tz-link">
            Ver stack trace <Icon name="arrowRight" size={13} />
          </span>
        </button>
      ))}
      {logs.length > 0 && (
        <>
          <h4 className="tz-h">Logs de este paso</h4>
          <LogLines logs={logs} />
        </>
      )}
    </aside>
  );
}

function Errors({
  org,
  project,
  errors,
  openId,
  patch,
}: {
  org: string;
  project: string;
  errors: ScenarioError[];
  openId: string | null;
  patch: (c: Record<string, string | null>, push?: boolean) => void;
}) {
  const open = openId ?? errors[0]?.eventId;
  return (
    <div className="tz-errors">
      {errors.map((e) => {
        const isOpen = e.eventId === open;
        return (
          <article key={e.eventId} className={cn("tz-error", isOpen && "is-open")}>
            <button type="button" className="tz-error-head" aria-expanded={isOpen} onClick={() => patch({ error: isOpen ? null : e.eventId })}>
              <LevelBadge level={e.level} />
              <span className="tz-errcard-title">{e.title}</span>
              <span className="muted small">
                {e.shortId} · <RelTime value={e.timestamp} />
              </span>
            </button>
            {isOpen && (
              <div className="tz-error-body">
                <h4 className="tz-h">Mejoras sugeridas</h4>
                <Suggestions org={org} project={e.projectSlug || project} eventId={e.eventId} items={e.suggestions} />
                <h4 className="tz-h mt-5">Stack trace</h4>
                {e.exception ? <ExceptionChain values={e.exception.values} /> : <p className="muted small">{e.message || "Sin stack trace."}</p>}
                {e.breadcrumbs.length > 0 && (
                  <Disclosure variant="plain" icon="history" title={`Qué pasó antes (${e.breadcrumbs.length})`}>
                    <Breadcrumbs crumbs={e.breadcrumbs} />
                  </Disclosure>
                )}
                {e.tags.length > 0 && (
                  <Disclosure variant="plain" icon="tag" title={`Etiquetas (${e.tags.length})`}>
                    <KVTable rows={e.tags.map(([k, v]) => [k, v])} />
                  </Disclosure>
                )}
                <p className="muted small">
                  Para asignarlo, comentarlo o marcarlo como corregido:{" "}
                  <Link className="link" to={`/${org}/${e.projectSlug}/issues/${e.issueId}`}>
                    abrir el issue {e.shortId}
                  </Link>
                  .
                </p>
              </div>
            )}
          </article>
        );
      })}
    </div>
  );
}

function AiRuns({ org, sc, go }: { org: string; sc: Scenario; go: Go }) {
  return (
    <div className="tz-errors">
      {sc.runs.map((r) => (
        <AiRun key={r.id} org={org} project={r.projectSlug} id={r.id} go={go} />
      ))}
    </div>
  );
}

function AiRun({ org, project, id, go }: { org: string; project: string; id: number; go: Go }) {
  const state = useAsync(() => perfApi.aiRun(org, project, id), [org, project, id]);
  const run = state.data;
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!run) return <LoadingBlock rows={3} />;
  const failed = run.isFailure || run.errorCount > 0;
  return (
    <article className="tz-airun">
      <h3 className="tz-h">
        Agente <strong>{run.name}</strong>
      </h3>
      <p className="tz-scn-meta">
        <span className={cn("tz-status", failed ? "is-error" : "is-ok")}>
          <Icon name={failed ? "alert" : "check"} size={13} />{" "}
          {failed ? (run.errorCount ? `${run.errorCount} error${run.errorCount === 1 ? "" : "es"}` : run.status || "Falló") : "Correcto"}
        </span>
        <span>{formatMs(run.durationMs)}</span>
        <span>{formatTokens(run.totalTokens)} tokens</span>
      </p>
      <div className="tz-ai-facts">
        <KVTable
          mono={false}
          rows={[
            ["Modelos", run.models.length ? run.models.map((m) => <code key={m}>{m} </code>) : "—"],
            ["Llamadas al modelo", String(run.llmCalls)],
            ["Herramientas", run.toolCalls ? `${run.toolCalls} · ${run.tools.join(", ")}` : "0"],
            ["Tokens de entrada", formatTokens(run.inputTokens)],
            ["Tokens en caché", formatTokens(run.cachedTokens)],
            ["Tokens de salida", formatTokens(run.outputTokens)],
            ["Entorno", run.environment || "—"],
            ["Versión", run.release || "—"],
            ...(run.tags.length ? ([["Etiquetas", run.tags.map(([k, v]) => `${k}: ${v}`).join(" · ")]] as [string, string][]) : []),
          ]}
        />
        <div>
          <h4 className="tz-h">Llamadas al modelo</h4>
          <ul className="run-group-list">
            {run.steps
              .filter((s) => s.kind === "llm" || s.kind === "embedding")
              .map((s) => {
                const reason = finishReasonText(s.finishReason);
                return (
                  <li key={s.spanId}>
                    <button type="button" className="tz-link" onClick={() => go("pasos", { paso: s.spanId })}>
                      <code>{s.model ?? s.label}</code>
                    </button>
                    <span className={cn("small", s.isFailure ? "perf-bad" : "muted")}>
                      {formatMs(s.durationMs)} · {formatTokens(s.inputTokens ?? 0)} → {formatTokens(s.outputTokens ?? 0)}
                      {s.ttftMs != null && <> · 1.ª palabra {formatMs(s.ttftMs)}</>}
                      {reason && <> · {reason.text}</>}
                    </span>
                  </li>
                );
              })}
          </ul>
          <Button type="button" size="sm" className="mt-3" onClick={() => go("pasos", { paso: run.spanId })}>
            <Icon name="play" size={14} /> Ver cómo pasó
          </Button>
        </div>
      </div>
      <RunOpinions org={org} project={project} run={run} onChange={state.reload} />
    </article>
  );
}

function LogLines({ logs }: { logs: Scenario["logs"] }) {
  return (
    <ul className="tz-logs">
      {logs.map((l) => (
        <li key={l.id} className={`lv-${l.severity}`}>
          <time title={absoluteTime(l.timestamp)}>{new Date(l.timestamp).toLocaleTimeString("es-PE", { hour12: false })}</time>
          <span className="tz-log-sev">{l.severity}</span>
          <span className="tz-log-body">{l.body}</span>
        </li>
      ))}
    </ul>
  );
}

function Logs({ sc, run, go }: { sc: Scenario; run: AgentRunDetail | null; go: Go }) {
  const known = new Set(run?.steps.map((s) => s.spanId));
  return (
    <>
      <p className="muted small">Lo que la app escribió en sus logs durante este recorrido, en orden.</p>
      <ul className="tz-logs">
        {sc.logs.map((l) => (
          <li key={l.id} className={`lv-${l.severity}`}>
            <time title={absoluteTime(l.timestamp)}>{new Date(l.timestamp).toLocaleTimeString("es-PE", { hour12: false })}</time>
            <span className="tz-log-sev">{l.severity}</span>
            <span className="tz-log-body">{l.body}</span>
            {l.spanId && known.has(l.spanId) && (
              <button type="button" className="tz-link" onClick={() => go("pasos", { paso: l.spanId })}>
                ver paso
              </button>
            )}
          </li>
        ))}
      </ul>
    </>
  );
}

function Recording({ org, sc }: { org: string; sc: Scenario }) {
  const replay = sc.replays[0];
  const rec = useAsync(() => replaysApi.recording(org, replay.projectSlug, replay.replayId), [org, replay.projectSlug, replay.replayId]);
  const markers = useMemo(
    () => sc.errors.map((e) => ({ epochMs: Date.parse(e.timestamp), kind: "error" as const, label: e.title })),
    [sc.errors],
  );
  if (rec.error) return <ErrorState message={rec.error} onRetry={rec.reload} />;
  if (!rec.data) return <LoadingBlock rows={6} />;
  return (
    <>
      <p className="muted small">
        Lo que la persona vio y tocó en su navegador durante este recorrido (textos y campos ocultos por privacidad). Los errores están marcados
        en la línea de tiempo.
      </p>
      <Suspense fallback={<Spinner label="Cargando reproductor…" />}>
        <ReplayPlayer events={rec.data} markers={markers} />
      </Suspense>
    </>
  );
}
