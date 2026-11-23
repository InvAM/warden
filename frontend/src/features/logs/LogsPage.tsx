import { Term } from "../../components/Term";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { EmptyState, ErrorState, Field, LoadingBlock, Spinner } from "../../components/ui";
import { Popover, PopoverContent, PopoverTrigger } from "../../components/ui/popover";
import { Icon } from "../../components/Icon";
import { isTypingOrModal, useToast } from "../../components/feedback";
import { AnimatedCount, BeamSearch } from "../../components/motion";
import { LogsGettingStarted } from "./LogsEmpty";
import { errorMessage } from "../../api";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { prefersReducedMotion } from "../../lib/motion";
import { logsApi, SEVERITIES, type LogEntry, type LogFilters, type Period, type Severity } from "./api";
import { LogRow } from "./LogRow";
import { LogsHistogram } from "./LogsHistogram";
import {
  PERIODS,
  SEVERITY_LABEL,
  lineFilterTerms,
  rangeLabel,
  removeMatcher,
  selectorMatchers,
  setMatcher,
  useLogFilters,
} from "./shared";
import "./logs.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { cn } from "../../lib/cn";

const PAGE = 100;
const MAX_ROWS = 2000;
const TAIL_MS = 2000;

interface ListState {
  rows: LogEntry[];
  nextCursor: string | null;
  loading: boolean;
  loadingMore: boolean;
  error: string | null;
  partial: boolean;
  scanned: number;
}

const EMPTY: ListState = { rows: [], nextCursor: null, loading: true, loadingMore: false, error: null, partial: false, scanned: 0 };

const QUERY_EXAMPLES = [
  { query: '{source="nginx"} |= " 502 "', text: "Respuestas 502 en los logs de nginx." },
  { query: '{level="error"}', text: "Solo errores, de cualquier origen." },
  { query: '{app="api"} != "healthcheck"', text: "Todo lo de la app «api» menos los healthchecks." },
  { query: '{source="journald"} |~ "(?i)timeout"', text: "Líneas de los servicios del servidor que mencionan timeout." },
];

export function LogsPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Logs · ${project.name}`);
  const [filters, update] = useLogFilters();
  const [draft, setDraft] = useState(filters.query ?? "");
  const [searchDraft, setSearchDraft] = useState(filters.search ?? "");
  const [helpOpen, setHelpOpen] = useState(false);
  const [list, setList] = useState<ListState>(EMPTY);
  const [live, setLive] = useState(false);
  const [paused, setPaused] = useState(false);
  const [pending, setPending] = useState<LogEntry[]>([]);
  const [newIds, setNewIds] = useState<Set<string>>(new Set());
  const scrollRef = useRef<HTMLDivElement>(null);
  const queryRef = useRef<HTMLInputElement>(null);
  const lastId = useRef<string | null>(null);
  const toast = useToast();
  // Lines that arrived since "Ver en vivo" was turned on (visible counter + announcement).
  const [liveCount, setLiveCount] = useState(0);
  const [announce, setAnnounce] = useState("");

  // N1: "/" jumps to the query, like the issue search. Not while typing or with a dialog open.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
      if (isTypingOrModal(e.target)) return;
      e.preventDefault();
      queryRef.current?.focus();
      queryRef.current?.select();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const filtersKey = JSON.stringify(filters);

  useEffect(() => setDraft(filters.query ?? ""), [filters.query]);
  useEffect(() => setSearchDraft(filters.search ?? ""), [filters.search]);

  // Search (first page) whenever the filters change.
  useEffect(() => {
    const ctrl = new AbortController();
    setList((s) => ({ ...EMPTY, rows: s.rows, loading: true }));
    setPending([]);
    logsApi.search(org.slug, project.slug, filters, { limit: PAGE }, ctrl.signal).then(
      (data) =>
        setList({
          rows: data.results,
          nextCursor: data.nextCursor,
          loading: false,
          loadingMore: false,
          error: null,
          partial: data.partial,
          scanned: data.scanned,
        }),
      (err) => {
        if ((err as Error).name === "AbortError") return;
        setList({ ...EMPTY, loading: false, error: errorMessage(err) });
      },
    );
    return () => ctrl.abort();
  }, [org.slug, project.slug, filtersKey]);

  const histogram = useAsync(() => logsApi.histogram(org.slug, project.slug, filters), [org.slug, project.slug, filtersKey]);
  const labels = useAsync(
    () => logsApi.labels(org.slug, project.slug, { period: filters.period, start: filters.start, end: filters.end }),
    [org.slug, project.slug, filters.period, filters.start, filters.end],
  );

  const loadMore = () => {
    if (!list.nextCursor) return;
    setList((s) => ({ ...s, loadingMore: true }));
    logsApi.search(org.slug, project.slug, filters, { cursor: list.nextCursor, limit: PAGE }).then(
      (data) =>
        setList((s) => ({
          ...s,
          rows: [...s.rows, ...data.results].slice(0, MAX_ROWS),
          nextCursor: s.rows.length + data.results.length >= MAX_ROWS ? null : data.nextCursor,
          loadingMore: false,
          partial: data.partial,
        })),
      (err) => setList((s) => ({ ...s, loadingMore: false, error: errorMessage(err) })),
    );
  };

  // Live tail: poll lines newer than the last id every 2 s; buffer them while the list is scrolled.
  useEffect(() => {
    if (!live) return;
    let stopped = false;
    let timer: number | undefined;
    const tailFilters: LogFilters = { ...filters, start: undefined, end: undefined };
    const tick = async () => {
      try {
        const data = await logsApi.tail(org.slug, project.slug, tailFilters, lastId.current);
        if (stopped) return;
        lastId.current = data.lastId;
        if (data.results.length) {
          const fresh = [...data.results].reverse();
          setPending((p) => [...fresh, ...p].slice(0, MAX_ROWS));
          setLiveCount((n) => n + fresh.length);
        }
      } catch {
        /* transient: retry on the next tick */
      }
      if (!stopped) timer = window.setTimeout(tick, TAIL_MS);
    };
    lastId.current = null;
    tick();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [live, org.slug, project.slug, filtersKey]);

  const flush = useCallback(() => {
    setPending((p) => {
      if (p.length) {
        setNewIds(new Set(p.map((r) => r.id)));
        setList((s) => {
          const seen = new Set(s.rows.map((r) => r.id));
          return { ...s, rows: [...p.filter((r) => !seen.has(r.id)), ...s.rows].slice(0, MAX_ROWS) };
        });
      }
      return [];
    });
  }, []);

  useEffect(() => {
    if (live && !paused && pending.length) flush();
  }, [live, paused, pending, flush]);

  const onScroll = () => {
    const top = scrollRef.current?.scrollTop ?? 0;
    setPaused(top > 24);
  };

  const setLiveMode = (on: boolean) => {
    setLive(on);
    setPaused(false);
    setLiveCount(0);
    if (on && absolute) update({ start: "", end: "" });
    setAnnounce(on ? "En vivo: buscamos nuevas líneas cada 2 segundos." : "En vivo detenido.");
    if (on && absolute) toast.info("En vivo muestra lo más reciente: quitamos el rango personalizado.");
  };

  const run = (e?: FormEvent) => {
    e?.preventDefault();
    update({ query: draft.trim(), search: searchDraft.trim() });
  };

  const toggleSeverity = (sev: Severity) => {
    const current = new Set(filters.severity ?? []);
    if (current.has(sev)) current.delete(sev);
    else current.add(sev);
    update({ severity: SEVERITIES.filter((s) => current.has(s)) });
  };

  const addLabel = (name: string, value: string, exclude = false) => update({ query: setMatcher(filters.query ?? "", name, value, exclude ? "!=" : "=") });

  const terms = useMemo(() => [...lineFilterTerms(filters.query), ...(filters.search ? [filters.search] : [])], [filters.query, filters.search]);
  const matchers = selectorMatchers(filters.query ?? "");
  const filterCount = selectorMatchers(filters.query ?? "").length + (filters.search ? 1 : 0);
  const severityCounts = new Map((labels.data?.severities ?? []).map((s) => [s.severity, s.count]));
  const absolute = !!filters.start;
  const base = `/${org.slug}/${project.slug}`;
  const nothingYet = !list.loading && !list.error && list.rows.length === 0 && (histogram.data?.total ?? 0) === 0;
  // N1: with no filters and nothing in range, find out whether the project ever received a line (last 30 days).
  const unfiltered = !filters.query && !filters.search && !filters.traceId && !filters.environment && !filters.severity?.length;
  const checkFirstRun = nothingYet && unfiltered && !histogram.loading;
  const firstRun = useAsync(
    () =>
      checkFirstRun
        ? Promise.all([logsApi.usage(org.slug, project.slug, 30), logsApi.settings(org.slug, project.slug)]).then(([usage, settings]) => ({
            never: usage.today.acceptedLines === 0 && usage.days.every((d) => d.acceptedLines === 0),
            settings,
          }))
        : Promise.resolve(null),
    [org.slug, project.slug, checkFirstRun],
  );
  const neverReceived = checkFirstRun && firstRun.data?.never === true;

  return (
    <div className="page page-wide logs-page">
      <PageHeader
        title="Logs"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: project.name, to: base }, { label: "Logs" }]}
        actions={
          <Link className={buttonVariants({ variant: "outline" })} to={`${base}/logs/settings`}>
            <Icon name="settings" size={16} /> Enviar logs y uso
          </Link>
        }
        description={
          <>
            Todo lo que escriben tus apps y servidores, en un solo lugar. Filtra por texto, nivel o etiqueta, o escribe una consulta{" "}
            <Term k="logql">LogQL</Term>. Arrastra sobre el gráfico para acercar un rango.
          </>
        }
      />

      <form className="logs-querybar" onSubmit={run} role="search" aria-label="Consulta de logs">
        <div className="logs-query">
          <label htmlFor="logs-query" className="sr-only">
            Consulta LogQL
          </label>
          <Icon name="terminal" size={16} aria-hidden="true" />
          <Input
            ref={queryRef}
            id="logs-query"
            className="h-[34px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0 font-mono text-[13px]"
            spellCheck={false}
            autoComplete="off"
            placeholder={'{app="api", env="qa"} |= "error" | json | status >= 500'}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onFocus={() => setHelpOpen(true)}
            onBlur={() => setHelpOpen(false)}
            onKeyDown={(e) => {
              if (e.key !== "Escape") return;
              // First Esc closes the examples; the second leaves the field (keyboard shortcuts work again).
              if (helpOpen) setHelpOpen(false);
              else e.currentTarget.blur();
            }}
            aria-describedby={helpOpen ? "logs-query-help" : undefined}
            aria-keyshortcuts="/"
          />
          {!draft && !helpOpen && (
            <kbd className="logs-query-kbd" aria-hidden="true" title="Pulsa / para escribir una consulta">
              /
            </kbd>
          )}
          {/* Query examples: only while the query box has focus, so they never take room on the page. */}
          {helpOpen && (
            <div id="logs-query-help" className="logs-query-help" onMouseDown={(e) => e.preventDefault()}>
              <span className="logs-query-help-head">
                Ejemplos de consulta <Term k="logql">LogQL</Term> · haz clic para usar uno
              </span>
              <ul>
                {QUERY_EXAMPLES.map((ex) => (
                  <li key={ex.query}>
                    <button
                      type="button"
                      onClick={() => {
                        setDraft(ex.query);
                        update({ query: ex.query });
                        setHelpOpen(false);
                      }}
                    >
                      <code>{ex.query}</code>
                      <span>{ex.text}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
        <Popover>
          <PopoverTrigger asChild>
            <Button type="button" variant="outline" className="logs-filters-btn" aria-label={`Filtros${filterCount ? ` (${filterCount} activos)` : ""}`}>
              <Icon name="sliders" size={15} />
              <span className="max-sm:sr-only">Filtros</span>
              {filterCount > 0 && <span className="logs-filters-count">{filterCount}</span>}
            </Button>
          </PopoverTrigger>
          <PopoverContent align="end" className="grid w-80 gap-4">
            <Field label="Contiene el texto" htmlFor="logs-search">
              <Input
                id="logs-search"
                type="search"
                placeholder="p. ej. timeout"
                value={searchDraft}
                onChange={(e) => setSearchDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    update({ search: searchDraft.trim(), query: draft.trim() });
                  }
                }}
              />
            </Field>
            <LabelPicker summary={labels.data} onAdd={addLabel} />
            <Button type="button" size="sm" className="justify-self-start" onClick={() => update({ search: searchDraft.trim(), query: draft.trim() })}>
              Aplicar
            </Button>
          </PopoverContent>
        </Popover>
        <label htmlFor="logs-period" className="sr-only">
          Periodo
        </label>
        <NativeSelect
          id="logs-period"
          className="logs-period"
          value={absolute ? "custom" : filters.period}
          onChange={(e) => update({ period: e.target.value as Period, start: "", end: "" })}
        >
          {absolute && <option value="custom">Rango personalizado</option>}
          {PERIODS.map((p) => (
            <option key={p.id} value={p.id}>
              Últimos {p.label}
            </option>
          ))}
        </NativeSelect>
        <Button type="submit">
          <Icon name="search" size={14} /> Consultar
        </Button>
        <Button
          type="button"
          variant={live ? "default" : "outline"}
          className={cn(live && "logs-live-on")}
          aria-pressed={live}
          onClick={() => setLiveMode(!live)}
          title={live ? "Detener: deja de buscar nuevas líneas" : "Busca nuevas líneas cada 2 segundos"}
        >
          <span className={`logs-live-dot${live ? " is-on" : ""}`} aria-hidden="true" /> {live ? "Recibiendo en vivo" : "Ver en vivo"}
        </Button>
      </form>
      <p className="sr-only" role="status" aria-live="polite">
        {announce}
      </p>


      {(matchers.length > 0 || filters.search || filters.traceId || absolute || filters.environment) && (
        <div className="logs-active" aria-label="Filtros activos">
          {filters.search && (
            <span className="logs-active-chip">
              <code>contiene "{filters.search}"</code>
              <button
                type="button"
                aria-label="Quitar búsqueda de texto"
                onClick={() => {
                  setSearchDraft("");
                  update({ search: "" });
                }}
              >
                <Icon name="x" size={12} />
              </button>
            </span>
          )}
          {matchers.map((m) => (
            <span key={`${m.name}${m.op}${m.value}`} className="logs-active-chip">
              <code>
                {m.name}
                {m.op}"{m.value}"
              </code>
              <button type="button" aria-label={`Quitar ${m.name}`} onClick={() => update({ query: removeMatcher(filters.query ?? "", m.name) })}>
                <Icon name="x" size={12} />
              </button>
            </span>
          ))}
          {filters.traceId && (
            <span className="logs-active-chip">
              <code>traza {filters.traceId.slice(0, 12)}…</code>
              <Link className="logs-active-link" to={`/${org.slug}/traces/${filters.traceId}`}>
                Ver traza
              </Link>
              <button type="button" aria-label="Quitar filtro de traza" onClick={() => update({ traceId: "" })}>
                <Icon name="x" size={12} />
              </button>
            </span>
          )}
          {filters.environment && (
            <span className="logs-active-chip">
              <code>entorno {filters.environment}</code>
              <button type="button" aria-label="Quitar entorno" onClick={() => update({ environment: "" })}>
                <Icon name="x" size={12} />
              </button>
            </span>
          )}
          {absolute && (
            <span className="logs-active-chip">
              <code>{rangeLabel(filters.start!, filters.end ?? "")}</code>
              <button type="button" aria-label="Quitar rango" onClick={() => update({ start: "", end: "" })}>
                <Icon name="x" size={12} />
              </button>
            </span>
          )}
        </div>
      )}

      {list.error && <ErrorState title="Consulta inválida o fallida" message={list.error} />}

      {!list.error && (
        <section className="panel logs-panel" aria-labelledby="logs-volume">
          <div className="logs-panel-head">
            <h2 id="logs-volume" className="logs-panel-title">
              Volumen
            </h2>
            <span className="muted small">
              {histogram.data ? `${formatCount(histogram.data.total)} líneas${histogram.data.partial ? " (muestra parcial)" : ""}` : ""}
              {histogram.loading && <Spinner size={12} />}
            </span>
            {/* Levels double as the chart legend and as the level filter. */}
            <div className="logs-sev-chips" role="group" aria-label="Filtrar por nivel">
              {SEVERITIES.filter((s) => severityCounts.has(s) || filters.severity?.includes(s)).map((s) => {
                const on = filters.severity?.includes(s) ?? false;
                return (
                  <button
                    key={s}
                    type="button"
                    className={`logs-sev-chip logs-sev-chip-${s}${on ? " is-on" : ""}`}
                    aria-pressed={on}
                    title={on ? `Quitar filtro ${SEVERITY_LABEL[s]}` : `Ver solo ${SEVERITY_LABEL[s]}`}
                    onClick={() => toggleSeverity(s)}
                  >
                    <i className={`logs-dot logs-fill-${s}`} aria-hidden="true" />
                    {SEVERITY_LABEL[s]}
                    {severityCounts.has(s) && <span className="logs-sev-count">{formatCount(severityCounts.get(s))}</span>}
                  </button>
                );
              })}
            </div>
          </div>
          {histogram.data ? (
            <LogsHistogram data={histogram.data} legend={false} onZoom={(start, end) => update({ start, end })} />
          ) : histogram.loading ? (
            <div className="logs-hist-placeholder" />
          ) : null}
        </section>
      )}

      {neverReceived && !live && firstRun.data ? (
        <LogsGettingStarted
          projectName={project.name}
          platform={project.platform}
          dsn={project.dsn}
          settings={firstRun.data.settings}
          base={base}
          onLive={() => setLiveMode(true)}
        />
      ) : nothingYet && !live && checkFirstRun && firstRun.loading ? (
        <LoadingBlock rows={3} />
      ) : nothingYet && !live ? (
        <EmptyState
          icon="terminal"
          title={`No hay líneas de log en ${absolute ? "este rango" : `los últimos ${PERIODS.find((p) => p.id === filters.period)?.label ?? "minutos"}`}`}
          action={
            <div className="flex flex-wrap gap-2">
              {/* The usual cause is a short window: offer the next wider ones in one click. */}
              {(["24h", "7d"] as Period[])
                .filter((p) => absolute || PERIODS.findIndex((x) => x.id === p) > PERIODS.findIndex((x) => x.id === filters.period))
                .map((p) => (
                  <Button key={p} type="button" size="sm" variant={p === "24h" ? "default" : "outline"} onClick={() => update({ period: p, start: "", end: "" })}>
                    Ver últimos {PERIODS.find((x) => x.id === p)?.label}
                  </Button>
                ))}
              <Link className={buttonVariants({ variant: "ghost", size: "sm" })} to={`${base}/logs/settings`}>
                Cómo enviar logs
              </Link>
            </div>
          }
        >
          Prueba con un periodo más largo o quita filtros. Si nunca llegó nada, configura el envío desde el SDK o con el agente de Warden en tus servidores.
        </EmptyState>
      ) : (
        !list.error && (
          <section className="panel logs-panel logs-results" aria-label="Resultados">
            <div className="logs-panel-head">
              <h2 className="logs-panel-title">Líneas</h2>
              <span className="muted small" aria-live="polite">
                {list.loading ? (
                  <Spinner size={12} label="Buscando" />
                ) : (
                  <>
                    {formatCount(list.rows.length)} mostradas{list.nextCursor ? " · hay más" : ""}
                    {list.partial && " · búsqueda parcial (acota el rango)"}
                  </>
                )}
              </span>
              {live && (
                <span className={`logs-live-status${paused ? " is-paused" : ""}`} role="status">
                  {paused ? (
                    <Button type="button" variant="ghost" size="sm" onClick={() => scrollRef.current?.scrollTo({ top: 0, behavior: prefersReducedMotion() ? "auto" : "smooth" })}>
                      En pausa{pending.length ? ` · ${pending.length} nuevas` : ""} · volver arriba
                    </Button>
                  ) : (
                    <>
                      <span className="logs-live-dot is-on" aria-hidden="true" /> En vivo
                      {liveCount > 0 && (
                        <>
                          {" · "}
                          <AnimatedCount value={liveCount} format={formatCount} /> nuevas
                        </>
                      )}
                    </>
                  )}
                </span>
              )}
            </div>
            {list.loading && list.rows.length === 0 ? (
              <LoadingBlock rows={8} />
            ) : (
              <div className="logs-scroll" ref={scrollRef} onScroll={onScroll} tabIndex={-1}>
                <ol className="logs-list">
                  {list.rows.map((entry) => (
                    <LogRow
                      key={entry.id}
                      entry={entry}
                      org={org.slug}
                      project={project.slug}
                      terms={terms}
                      onAddLabel={addLabel}
                      isNew={newIds.has(entry.id)}
                    />
                  ))}
                </ol>
                {list.rows.length === 0 && !list.loading &&
                  (live ? (
                    <div className="logs-none logs-waiting">
                      <BeamSearch size={40}>
                        <Icon name="logs" size={15} />
                      </BeamSearch>
                      <span className="muted small">Esperando nuevas líneas… aparecen aquí en cuanto lleguen.</span>
                    </div>
                  ) : (
                    <p className="muted small logs-none">Sin resultados para esta consulta.</p>
                  ))}
                {list.nextCursor && (
                  <div className="logs-more">
                    <Button type="button" variant="outline" size="sm" onClick={loadMore} disabled={list.loadingMore}>
                      {list.loadingMore ? <Spinner size={12} /> : null} Cargar más antiguas
                    </Button>
                  </div>
                )}
              </div>
            )}
          </section>
        )
      )}
    </div>
  );
}

function LabelPicker({
  summary,
  onAdd,
}: {
  summary: { labels: { name: string; values: { value: string; count: number }[] }[] } | undefined;
  onAdd: (name: string, value: string, exclude?: boolean) => void;
}) {
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const label = summary?.labels.find((l) => l.name === name);
  useEffect(() => setValue(""), [name]);
  return (
    <fieldset className="logs-labelpicker" aria-label="Filtrar por etiqueta">
      <Field label="Etiqueta" htmlFor="logs-label-name">
        <NativeSelect id="logs-label-name" value={name} onChange={(e) => setName(e.target.value)}>
          <option value="">Elige una etiqueta…</option>
          {(summary?.labels ?? []).map((l) => (
            <option key={l.name} value={l.name}>
              {l.name}
            </option>
          ))}
        </NativeSelect>
      </Field>
      <Field label="Valor" htmlFor="logs-label-value">
        <NativeSelect id="logs-label-value" value={value} onChange={(e) => setValue(e.target.value)} disabled={!label}>
          <option value="">{label ? "Elige un valor…" : "Primero elige una etiqueta"}</option>
          {(label?.values ?? []).map((v) => (
            <option key={v.value} value={v.value}>
              {v.value} ({formatCount(v.count)})
            </option>
          ))}
        </NativeSelect>
      </Field>
      <div className="flex gap-2">
        <Button type="button" variant="outline" size="sm" disabled={!name || !value} onClick={() => onAdd(name, value)}>
          Mostrar solo esto
        </Button>
        <Button type="button" variant="ghost" size="sm" disabled={!name || !value} onClick={() => onAdd(name, value, true)}>
          Excluir
        </Button>
      </div>
    </fieldset>
  );
}
