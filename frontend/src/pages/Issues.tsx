import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, errorMessage, isAdmin, type IssueSort, type IssueStatus, type IssueSummary, type Paginated, type Project } from "../api";
import { useMe, useOrg, useProject, useCanWrite } from "../session";
import { PageHeader } from "../layout/AppShell";
import { Tabs } from "../components/Tabs";
import { Sparkline } from "../components/Charts";
import { SetupGuideView } from "../components/SetupGuide";
import { EmptyState, ErrorState, Field, LevelBadge, PlatformIcon, RelTime, Spinner, StatusPill, levelKey } from "../components/ui";
import { Icon } from "../components/Icon";
import { isTypingOrModal, useToast } from "../components/feedback";
import { prefersReducedMotion } from "../lib/motion";
import { BeamSearch } from "../components/motion";
import { wfApi, type WorkflowIssue } from "../features/issues-workflow/api";
import { useAsync, useDocumentTitle } from "../lib/hooks";
import { formatCount } from "../lib/format";
import { IssueQuickViews, IssueRowAssignee, IssueRowBadges, IssueSearchBar, WorkflowBulkActions } from "../features/issues-workflow";
import { Button } from "../components/ui/button";
import { FilterSelect } from "../components/FilterSelect";
import { Kpi, KpiRow } from "../components/Kpi";
import { CheckboxInput } from "../components/ui/checkbox";
import { NativeSelect } from "../components/ui/native-select";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover";

type StatusTab = IssueStatus | "all";
const STATUS_TABS: { id: StatusTab; label: string }[] = [
  { id: "unresolved", label: "Pendientes" },
  { id: "resolved", label: "Corregidos" },
  { id: "ignored", label: "Ignorados" },
  { id: "all", label: "Todos" },
];
const SORTS: { id: IssueSort; label: string }[] = [
  { id: "lastSeen", label: "Visto por última vez" },
  { id: "firstSeen", label: "Visto por primera vez" },
  { id: "count", label: "Más eventos" },
  { id: "users", label: "Más usuarios" },
];
const LEVELS = [
  { id: "", label: "Todos los niveles" },
  { id: "fatal", label: "Fatal" },
  { id: "error", label: "Error" },
  { id: "warning", label: "Advertencia" },
  { id: "info", label: "Info" },
  { id: "debug", label: "Debug" },
];
const LIMIT = 25;
/** The "?" help: `write` rows are hidden for read-only roles. */
const KEYS: { keys: string[]; label: string; write: boolean }[] = [{"keys":["j","k"],"label":"Moverse entre issues","write":false},{"keys":["Enter"],"label":"Abrir","write":false},{"keys":["x"],"label":"Seleccionar","write":true},{"keys":["r"],"label":"Marcar corregido / reabrir","write":true},{"keys":["i"],"label":"Ignorar / dejar de ignorar","write":true},{"keys":["a"],"label":"Asignarme","write":true},{"keys":["u"],"label":"Deshacer lo último","write":true},{"keys":["/"],"label":"Buscar","write":false},{"keys":["Esc"],"label":"Salir de la lista","write":false}];

const HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"];
const METHOD_TERM = /(^|\s)(?:http\.)?method:(\w+)/i;

/** The HTTP method filtered in a search (`http.method:POST`), or "". The filter lives in the query, so it can be saved. */
function methodOf(query: string): string {
  const m = METHOD_TERM.exec(query);
  return m && !query.slice(0, m.index + m[1].length).endsWith("!") ? m[2].toUpperCase() : "";
}

/** `query` with its method term replaced by `method` ("" removes it). */
function withMethod(query: string, method: string): string {
  const rest = query.replace(METHOD_TERM, "$1").replace(/\s+/g, " ").trim();
  return method ? `${rest} http.method:${method}`.trim() : rest;
}

export function IssuesPage() {
  const { org, role, projects: orgProjects } = useOrg();
  const { project } = useProject();
  const canWrite = useCanWrite();
  const me = useMe();
  const summary = orgProjects.data?.find((p) => p.slug === project.slug);
  const peak = summary ? Math.max(0, ...summary.series24h) : 0;
  useDocumentTitle(project.name);
  const toast = useToast();
  const [params, setParams] = useSearchParams();

  const status = (params.get("status") as StatusTab) || "unresolved";
  const query = params.get("query") ?? "";
  const environment = params.get("environment") ?? "";
  const release = params.get("release") ?? "";
  const level = params.get("level") ?? "";
  const method = methodOf(query);
  const activeFilters = [environment, release, level, method].filter(Boolean).length;
  const sort = (params.get("sort") as IssueSort) || "lastSeen";
  const page = Math.max(1, Number(params.get("page")) || 1);

  const update = (patch: Record<string, string | number | null>, resetPage = true) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === "" || (k === "status" && v === "unresolved") || (k === "sort" && v === "lastSeen") || (k === "page" && v === 1)) {
        next.delete(k);
      } else next.set(k, String(v));
    }
    if (resetPage && !("page" in patch)) next.delete("page");
    setParams(next, { replace: false });
  };

  // Saved / pinned searches set query and sort together.
  const applySearch = (q: string, s: IssueSort, replace = false) => {
    const next = new URLSearchParams(params);
    if (q) next.set("query", q);
    else next.delete("query");
    if (s && s !== "lastSeen") next.set("sort", s);
    else next.delete("sort");
    next.delete("page");
    setParams(next, { replace });
  };

  const environments = useAsync(() => api.environments(org.slug, project.slug), [org.slug, project.slug]);
  const releases = useAsync(() => api.releases(org.slug, project.slug), [org.slug, project.slug]);

  const [data, setData] = useState<Paginated<IssueSummary> | null>(null);
  // P5: last known total per tab + filters, so the tab count stays put (and rolls) while a tab reloads.
  const countKey = `${status}|${query}|${environment}|${release}|${level}`;
  const [totals, setTotals] = useState<Record<string, number>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const [hasAnyEvents, setHasAnyEvents] = useState<boolean | null>(null);
  const reload = () => setTick((t) => t + 1);

  useEffect(() => {
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    api
      .issues(org.slug, project.slug, { status, query, environment, release, level, sort, page, limit: LIMIT }, ctrl.signal)
      .then(
        (d) => {
          setData(d);
          setTotals((t) => ({ ...t, [countKey]: d.total }));
          setLoading(false);
        },
        (err: unknown) => {
          if (err instanceof Error && err.name === "AbortError") return;
          setError(errorMessage(err));
          setLoading(false);
        },
      );
    return () => ctrl.abort();
  }, [org.slug, project.slug, status, query, environment, release, level, sort, page, tick]);

  useEffect(() => {
    if (data && !loading) setTotals((t) => (t[countKey] === data.total ? t : { ...t, [countKey]: data.total }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data?.total]);

  const filtered = !!(query || environment || release || level);

  // Distinguish "no events ever" (show setup) from "nothing in this tab".
  useEffect(() => {
    if (!data) return;
    if (data.total > 0) {
      setHasAnyEvents(true);
      return;
    }
    if (hasAnyEvents) return;
    let cancelled = false;
    api.issues(org.slug, project.slug, { status: "all", limit: 1 }).then(
      (d) => !cancelled && setHasAnyEvents(d.total > 0),
      () => !cancelled && setHasAnyEvents(true),
    );
    return () => {
      cancelled = true;
    };
  }, [data, hasAnyEvents, org.slug, project.slug]);

  // While waiting for the first event, poll quietly.
  useEffect(() => {
    if (hasAnyEvents !== false) return;
    const t = window.setInterval(reload, 8000);
    return () => window.clearInterval(t);
  }, [hasAnyEvents]);

  // The moment the first event lands, say so (the list replaces the setup guide right after).
  const wasWaiting = useRef(false);
  useEffect(() => {
    if (hasAnyEvents === false) wasWaiting.current = true;
    else if (hasAnyEvents && wasWaiting.current) {
      wasWaiting.current = false;
      toast.success("¡Llegó tu primer evento! Warden ya está vigilando este proyecto.");
      orgProjects.reload();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasAnyEvents]);

  // Selection (bulk actions)
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  // Keep the selection across a refresh of the same list (quick actions, undo); drop ids that left it.
  useEffect(
    () =>
      setSelected((s) => {
        if (!s.size) return s;
        const ids = new Set((data?.results ?? []).map((i) => i.id));
        const kept = [...s].filter((id) => ids.has(id));
        return kept.length === s.size ? s : new Set(kept);
      }),
    [data],
  );
  const results = data?.results ?? [];
  const allSelected = results.length > 0 && results.every((i) => selected.has(i.id));
  const someSelected = selected.size > 0 && !allSelected;

  // I: quick status change from the row. The row collapses, then leaves the list.
  const navigate = useNavigate();
  const [leaving, setLeaving] = useState<Set<number>>(new Set());
  const [cursor, setCursor] = useState<number | null>(null);
  const [showKeys, setShowKeys] = useState(false);
  useEffect(() => setCursor((c) => (c === null ? null : Math.min(c, Math.max(0, (data?.results.length ?? 1) - 1)))), [data]);
  // A new status tab (or search, filter, sort, page) is a new list: the keyboard cursor and the selection start over.
  useEffect(() => {
    setCursor(null);
    setSelected(new Set());
  }, [status, query, environment, release, level, sort, page]);

  // "Asignarme" from the row (same API as the issue header's assignee picker), with undo.
  const assignToMe = async (issue: IssueSummary) => {
    if (!canWrite) return;
    const w = issue as WorkflowIssue;
    const prev = w.assignedTo ?? null;
    if (prev?.id === me.user.id) return;
    const patch = (assignedTo: WorkflowIssue["assignedTo"]) =>
      setData((d) => (d ? { ...d, results: d.results.map((i) => (i.id === issue.id ? ({ ...i, assignedTo } as IssueSummary) : i)) } : d));
    const mine = { id: me.user.id, email: me.user.email, name: me.user.name, picture: me.user.picture };
    patch(mine);
    try {
      const updated = await wfApi.updateIssue(org.slug, project.slug, issue.id, { assignedTo: me.user.id });
      patch(updated.assignedTo ?? mine);
      toast.success(`${issue.shortId} asignado a ti`, {
        action: {
          label: "Deshacer",
          onClick: async () => {
            patch(prev);
            try {
              await wfApi.updateIssue(org.slug, project.slug, issue.id, { assignedTo: prev ? prev.id : null });
              toast.info("Asignación deshecha");
            } catch (err) {
              toast.error(errorMessage(err));
              reload();
            }
          },
        },
      });
    } catch (err) {
      patch(prev);
      toast.error(errorMessage(err));
    }
  };

  const quickSet = async (issue: IssueSummary, to: IssueStatus) => {
    if (!canWrite) return;
    const prev = issue.status;
    if (prev === to || leaving.has(issue.id)) return;
    const leavesTab = status !== "all" && to !== status;
    try {
      await api.updateIssue(org.slug, project.slug, issue.id, to);
    } catch (err) {
      toast.error(errorMessage(err));
      return;
    }
    orgProjects.reload();
    const verb = to === "resolved" ? "corregido" : to === "ignored" ? "ignorado" : "reabierto";
    toast.success(`${issue.shortId} ${verb}`, {
      action: {
        label: "Deshacer",
        onClick: async () => {
          try {
            await api.updateIssue(org.slug, project.slug, issue.id, prev);
            toast.info("Cambio deshecho");
          } catch (err) {
            toast.error(errorMessage(err));
          }
          reload();
          orgProjects.reload();
        },
      },
    });
    if (!leavesTab) {
      setData((d) => (d ? { ...d, results: d.results.map((i) => (i.id === issue.id ? { ...i, status: to } : i)) } : d));
      return;
    }
    setLeaving((l) => new Set(l).add(issue.id));
    window.setTimeout(
      () => {
        setData((d) => (d ? { ...d, total: Math.max(0, d.total - 1), results: d.results.filter((i) => i.id !== issue.id) } : d));
        setLeaving((l) => {
          const n = new Set(l);
          n.delete(issue.id);
          return n;
        });
      },
      prefersReducedMotion() ? 0 : 280,
    );
  };

  // I: keyboard triage. j/k move, Enter/o open, x selects, r resolves, i ignores, a assigns, / searches, ? help.
  const keyState = useRef({
    results: [] as IssueSummary[],
    cursor: null as number | null,
    canWrite: false,
    quick: (_i: IssueSummary, _to: IssueStatus) => undefined as unknown,
    toggle: (_id: number) => undefined as unknown,
    assign: (_i: IssueSummary) => undefined as unknown,
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // The target can be `window`/`document` (synthetic or focus-less events), which have no `closest`.
      const t = e.target instanceof Element ? e.target : null;
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || isTypingOrModal(e.target)) return;
      if (t?.closest("[role='menu'], [role='listbox'], [data-radix-popper-content-wrapper]")) return;
      const { results: list, cursor: c, canWrite: write, quick, toggle: tog, assign } = keyState.current;
      const cur = c !== null ? list[c] : undefined;
      const move = (d: number) => {
        if (!list.length) return;
        e.preventDefault();
        const nextIdx = c === null ? (d > 0 ? 0 : list.length - 1) : Math.min(list.length - 1, Math.max(0, c + d));
        setCursor(nextIdx);
        // Roving focus: the row's title link takes keyboard focus, so Enter opens it natively and a button that
        // kept focus from an earlier click (a tab, a filter chip) can't steal Enter.
        const row = document.querySelector<HTMLElement>(`[data-issue-idx="${nextIdx}"]`);
        row?.querySelector<HTMLElement>("a.issue-title")?.focus({ preventScroll: true });
        row?.scrollIntoView({ block: "nearest" });
      };
      switch (e.key) {
        case "j":
        case "ArrowDown":
          if (e.key === "ArrowDown" && c === null) return;
          move(1);
          break;
        case "k":
        case "ArrowUp":
          if (e.key === "ArrowUp" && c === null) return;
          move(-1);
          break;
        case "Enter":
        case "o":
          // Enter on a focused link/button (the row title after j/k, quick actions, pager…) activates that control.
          if (!cur || (e.key === "Enter" && t?.closest("a, button, [role='button'], [role='tab']"))) return;
          e.preventDefault();
          navigate(`/${org.slug}/${project.slug}/issues/${cur.id}`);
          break;
        case "x":
          if (!cur || !write) return;
          e.preventDefault();
          tog(cur.id);
          break;
        case "r":
          if (!cur || !write) return;
          e.preventDefault();
          void quick(cur, cur.status === "resolved" ? "unresolved" : "resolved");
          break;
        case "i":
          if (!cur || !write) return;
          e.preventDefault();
          void quick(cur, cur.status === "ignored" ? "unresolved" : "ignored");
          break;
        case "a":
          if (!cur || !write) return;
          e.preventDefault();
          void assign(cur);
          break;
        case "/": {
          const box = document.getElementById("issue-search") as HTMLInputElement | null;
          if (!box) return;
          e.preventDefault();
          box.focus();
          break;
        }
        case "?":
          e.preventDefault();
          setShowKeys((v) => !v);
          break;
        case "Escape":
          setShowKeys(false);
          setCursor(null);
          break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [org.slug, project.slug, status]);

  const toggle = (id: number) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  keyState.current = { results, cursor, canWrite, quick: quickSet, toggle, assign: assignToMe };

  const bulk = async (to: IssueStatus) => {
    const ids = [...selected];
    if (!ids.length) return;
    // Remember where each issue was, so the toast can undo the change.
    const before = new Map<IssueStatus, number[]>();
    for (const i of results) {
      if (!selected.has(i.id) || i.status === to) continue;
      before.set(i.status, [...(before.get(i.status) ?? []), i.id]);
    }
    setBulkBusy(true);
    try {
      const res = await api.bulkUpdateIssues(org.slug, project.slug, ids, to);
      const n = res?.updated ?? ids.length;
      const verb = to === "resolved" ? (n === 1 ? "corregido" : "corregidos") : to === "ignored" ? (n === 1 ? "ignorado" : "ignorados") : n === 1 ? "reabierto" : "reabiertos";
      const undo = async () => {
        try {
          await Promise.all([...before].map(([st, list]) => api.bulkUpdateIssues(org.slug, project.slug, list, st)));
          toast.info("Cambio deshecho");
        } catch (err) {
          toast.error(errorMessage(err));
        } finally {
          reload();
          orgProjects.reload();
        }
      };
      toast.success(
        `${n} ${n === 1 ? "issue" : "issues"} ${verb}`,
        before.size ? { action: { label: "Deshacer", onClick: () => void undo() } } : undefined,
      );
      setSelected(new Set());
      reload();
      orgProjects.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBulkBusy(false);
    }
  };

  const bulkActions: { to: IssueStatus; label: string; icon: "check" | "eyeOff" | "undo" }[] = [];
  if (status !== "resolved") bulkActions.push({ to: "resolved", label: "Marcar corregido", icon: "check" });
  if (status !== "ignored") bulkActions.push({ to: "ignored", label: "Ignorar", icon: "eyeOff" });
  if (status !== "unresolved") bulkActions.push({ to: "unresolved", label: "Reabrir", icon: "undo" });

  const envOptions = useMemo(() => {
    const list = environments.data ?? [];
    return environment && !list.includes(environment) ? [environment, ...list] : list;
  }, [environments.data, environment]);
  const relOptions = useMemo(() => {
    const list = (releases.data ?? []).map((r) => r.version);
    return release && !list.includes(release) ? [release, ...list] : list;
  }, [releases.data, release]);

  const waitingFirst = hasAnyEvents === false && !filtered;

  return (
    <div className="page page-wide">
      <PageHeader
        title={
          <span className="title-with-icon">
            <PlatformIcon platform={project.platform} size={30} /> {project.name}
          </span>
        }
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: project.name }]}
      />

      {waitingFirst ? (
        <WaitingForEvents project={project} admin={isAdmin(role)} />
      ) : (
        <>
          {summary && (
            <KpiRow>
              <Kpi label="Pendientes" value={formatCount(summary.unresolvedCount)} tone={summary.unresolvedCount > 0 ? "bad" : "good"} />
              <Kpi label="Eventos en 24 h" value={formatCount(summary.events24h)} hint={peak ? `pico: ${formatCount(peak)} en una hora` : undefined} />
              {data && status === "unresolved" && <Kpi label="En esta vista" value={formatCount(data.total)} hint="con los filtros actuales" />}
            </KpiRow>
          )}
          <div className="issues-toolbar">
            {/* Row 1: what to look at (status + quick views). */}
            <div className="issues-views">
              <Tabs
                idPrefix="issues"
                label="Estado de los issues"
                tabs={STATUS_TABS.map((t) => ({ ...t, count: t.id === status ? totals[countKey] : undefined }))}
                value={status}
                onChange={(v) => update({ status: v })}
              />
              <IssueQuickViews query={query} onSearch={(q) => update({ query: q || null })} />
            </div>
            {/* Row 2: how to narrow it (search, filters, sort, saved searches). */}
            <IssueSearchBar
              org={org.slug}
              project={project.slug}
              query={query}
              sort={sort}
              onSearch={(q) => update({ query: q })}
              onApply={applySearch}
              autoApplyPinned={!params.has("query")}
              trailing={
                <>
                  <Popover>
                    <PopoverTrigger asChild>
                      <Button type="button" variant="outline" className="issues-filters-btn" aria-label={`Filtros${activeFilters ? ` (${activeFilters} activos)` : ""}`}>
                        <Icon name="sliders" size={15} />
                        <span className="max-sm:sr-only">Filtros</span>
                        {activeFilters > 0 && <span className="issues-filters-count">{activeFilters}</span>}
                      </Button>
                    </PopoverTrigger>
                    <PopoverContent align="end" className="grid w-72 gap-3">
                      <Field label="Entorno" htmlFor="f-env">
                        <NativeSelect id="f-env" value={environment} onChange={(e) => update({ environment: e.target.value || null })}>
                          <option value="">Todos los entornos</option>
                          {envOptions.map((e) => (
                            <option key={e} value={e}>
                              {e}
                            </option>
                          ))}
                        </NativeSelect>
                      </Field>
                      <Field label="Release" htmlFor="f-rel">
                        <NativeSelect id="f-rel" value={release} onChange={(e) => update({ release: e.target.value || null })}>
                          <option value="">Todos los releases</option>
                          {relOptions.map((r) => (
                            <option key={r} value={r}>
                              {r}
                            </option>
                          ))}
                        </NativeSelect>
                      </Field>
                      <Field label="Nivel" htmlFor="f-level">
                        <NativeSelect id="f-level" value={level} onChange={(e) => update({ level: e.target.value || null })}>
                          {LEVELS.map((l) => (
                            <option key={l.id} value={l.id}>
                              {l.label}
                            </option>
                          ))}
                        </NativeSelect>
                      </Field>
                      <Field label="Método HTTP" htmlFor="f-method">
                        <NativeSelect id="f-method" value={method} onChange={(e) => update({ query: withMethod(query, e.target.value) || null })}>
                          <option value="">Todos los métodos</option>
                          {HTTP_METHODS.map((m) => (
                            <option key={m} value={m}>
                              {m}
                            </option>
                          ))}
                        </NativeSelect>
                      </Field>
                      {activeFilters > 0 && (
                        <Button type="button" variant="ghost" size="sm" className="justify-self-start" onClick={() => update({ environment: null, release: null, level: null, query: withMethod(query, "") || null })}>
                          Quitar filtros
                        </Button>
                      )}
                    </PopoverContent>
                  </Popover>
                  <FilterSelect id="f-sort" label="Orden" value={sort} onChange={(v) => update({ sort: v })} options={SORTS} icon="sort" />
                </>
              }
            />
            {/* Row 3, only when something is filtered: what is applied, removable one by one. */}
            {activeFilters > 0 && (
              <div className="issues-active-filters" aria-label="Filtros aplicados">
                {[
                  environment && { key: "environment", label: `Entorno: ${environment}` },
                  release && { key: "release", label: `Release: ${release}` },
                  level && { key: "level", label: `Nivel: ${LEVELS.find((l) => l.id === level)?.label ?? level}` },
                  method && { key: "method", label: `Método: ${method}` },
                ]
                  .filter((f): f is { key: string; label: string } => !!f)
                  .map((f) => (
                    <span key={f.key} className="issues-filter-chip">
                      {f.label}
                      <button
                        type="button"
                        aria-label={`Quitar ${f.label}`}
                        onClick={() => update(f.key === "method" ? { query: withMethod(query, "") || null } : { [f.key]: null })}
                      >
                        <Icon name="x" size={12} />
                      </button>
                    </span>
                  ))}
                {activeFilters > 1 && (
                  <button
                    type="button"
                    className="link-btn small"
                    onClick={() => update({ environment: null, release: null, level: null, query: withMethod(query, "") || null })}
                  >
                    Quitar todos
                  </button>
                )}
              </div>
            )}
          </div>

          <section id="issues-panel" role="tabpanel" aria-labelledby={`issues-tab-${status}`} className="issues-panel">
            <div className={`issues-head${selected.size ? " has-selection" : ""}`}>
              <label className="check">
                <CheckboxInput
                  indeterminate={someSelected}
                  checked={allSelected}
                  disabled={!results.length || !canWrite}
                  onChange={() => setSelected(allSelected ? new Set() : new Set(results.map((i) => i.id)))}
                  aria-label="Seleccionar todos los issues de esta página"
                />
              </label>
              <span className="col-issue">Issue</span>
              <span className="col-graph">Últimas 24 h</span>
              <span className="col-num">Eventos</span>
              <span className="col-num">Usuarios</span>
              <span className="col-assignee" title="Asignado a">
                <Icon name="user" size={14} />
                <span className="sr-only">Asignado a</span>
              </span>
            </div>

            {/* Selection actions float at the bottom, away from the filters, until the selection is cleared. */}
            {selected.size > 0 && (
              <div className="bulk-float" role="toolbar" aria-label="Acciones para los issues seleccionados">
                <span className="bulk-count">
                  {selected.size} {selected.size === 1 ? "seleccionado" : "seleccionados"}
                </span>
                <span className="bulk-sep" aria-hidden="true" />
                {bulkActions.map((a) => (
                  <Button key={a.to} type="button" variant={a.to === "resolved" ? "default" : "outline"} size="sm" disabled={bulkBusy} onClick={() => bulk(a.to)}>
                    <Icon name={a.icon} size={14} /> {a.label}
                  </Button>
                ))}
                {bulkBusy && <Spinner size={14} />}
                <WorkflowBulkActions
                  org={org.slug}
                  project={project.slug}
                  issues={results.filter((i) => selected.has(i.id))}
                  disabled={bulkBusy}
                  onDone={() => {
                    setSelected(new Set());
                    reload();
                  }}
                />
                <Button type="button" variant="ghost" size="icon-sm" aria-label="Quitar selección" title="Quitar selección" onClick={() => setSelected(new Set())}>
                  <Icon name="x" size={16} />
                </Button>
              </div>
            )}

            {error && !data && <ErrorState message={error} onRetry={reload} />}
            {error && data && (
              <div className="inline-error" role="alert">
                {error}{" "}
                <button type="button" className="link-btn" onClick={reload}>
                  Reintentar
                </button>
              </div>
            )}

            {loading && !data && <IssueSkeleton />}

            {data && results.length === 0 && !loading && (
              filtered ? (
                <EmptyState
                  icon="filter"
                  title="Ningún issue coincide con los filtros"
                  action={
                    <Button type="button" variant="outline" size="sm" onClick={() => update({ query: null, environment: null, release: null, level: null })}>
                      Limpiar filtros
                    </Button>
                  }
                >
                  Prueba con otra búsqueda o quita algún filtro.
                </EmptyState>
              ) : (
                <EmptyState icon={status === "unresolved" ? "check" : "search"} title={emptyTitle(status)} beam={status === "unresolved"}>
                  {status === "unresolved" ? "No hay errores pendientes en este proyecto. Te avisaremos si aparece uno nuevo." : null}
                </EmptyState>
              )
            )}

            {results.length > 0 && (
              <ul className={`issue-list${loading ? " is-refreshing" : ""}`} aria-busy={loading}>
                {results.map((issue, idx) => (
                  <IssueRow
                    key={issue.id}
                    index={idx}
                    cursor={cursor === idx}
                    leaving={leaving.has(issue.id)}
                    onQuick={canWrite ? (to) => void quickSet(issue, to) : undefined}
                    onAssignMe={
                      canWrite && (issue as WorkflowIssue).assignedTo?.id !== me.user.id ? () => void assignToMe(issue) : undefined
                    }
                    onPointer={() => cursor !== null && cursor !== idx && setCursor(idx)}
                    issue={issue}
                    href={`/${org.slug}/${project.slug}/issues/${issue.id}`}
                    selected={selected.has(issue.id)}
                    onToggle={() => toggle(issue.id)}
                    showStatus={status === "all"}
                  />
                ))}
              </ul>
            )}

            {results.length > 0 && (
              <div className="keys-bar">
                <button type="button" className="keys-toggle" aria-expanded={showKeys} aria-controls="issue-keys" onClick={() => setShowKeys((v) => !v)}>
                  <kbd>?</kbd> Atajos de teclado
                </button>
                {showKeys && (
                  <dl className="keys-list" id="issue-keys">
                    {KEYS.filter((k) => canWrite || !k.write).map((k) => (
                      <div key={k.label}>
                        <dt>
                          {k.keys.map((key) => (
                            <kbd key={key}>{key}</kbd>
                          ))}
                        </dt>
                        <dd>{k.label}</dd>
                      </div>
                    ))}
                  </dl>
                )}
              </div>
            )}

            {data && data.pages > 1 && (
              <nav className="pager" aria-label="Paginación">
                <span className="muted small">
                  {formatCount(data.total)} issues · página {data.page} de {data.pages}
                </span>
                <div className="pager-btns">
                  <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => update({ page: page - 1 }, false)}>
                    <Icon name="chevronLeft" size={14} /> Anterior
                  </Button>
                  <Button
                    type="button"
                    variant="outline" size="sm"
                    disabled={page >= data.pages}
                    onClick={() => update({ page: page + 1 }, false)}
                  >
                    Siguiente <Icon name="chevronRight" size={14} />
                  </Button>
                </div>
              </nav>
            )}
          </section>
        </>
      )}
    </div>
  );

}

function WaitingForEvents({ project, admin }: { project: Project; admin: boolean }) {
  return (
    <div className="waiting">
      <div className="waiting-head">
        <BeamSearch size={52}>
          <Icon name="activity" size={18} />
        </BeamSearch>
        <div>
          <h2>Esperando tu primer evento…</h2>
          <p className="muted">
            Este proyecto todavía no ha recibido errores. Configura el SDK con el DSN de abajo; esta página se actualiza sola.
          </p>
        </div>
      </div>
      <section className="panel">
        <SetupGuideView platform={project.platform} dsn={project.dsn} switchable />
      </section>
      {!admin && <p className="muted small">¿Necesitas otra clave? Pide a un administrador que la cree.</p>}
    </div>
  );
}

function emptyTitle(status: StatusTab): string {
  switch (status) {
    case "unresolved":
      return "Todo en orden";
    case "resolved":
      return "No hay issues corregidos";
    case "ignored":
      return "No hay issues ignorados";
    default:
      return "No hay issues";
  }
}

function IssueRow({
  issue,
  href,
  selected,
  onToggle,
  showStatus,
  index,
  cursor,
  leaving,
  onQuick,
  onAssignMe,
  onPointer,
}: {
  issue: IssueSummary;
  href: string;
  selected: boolean;
  onToggle: () => void;
  showStatus: boolean;
  index: number;
  cursor: boolean;
  leaving: boolean;
  /** Absent for read-only roles: no quick actions. */
  onQuick?: (to: IssueStatus) => void;
  /** Absent when the issue is already yours (or for read-only roles). */
  onAssignMe?: () => void;
  onPointer: () => void;
}) {
  const canWrite = useCanWrite();
  const type = issue.metadata?.type;
  const value = issue.metadata?.value;
  const lk = levelKey(issue.level);
  const quick: { to: IssueStatus; label: string; icon: "check" | "eyeOff" | "undo"; key: string }[] =
    issue.status === "unresolved"
      ? [
          { to: "resolved", label: "Marcar corregido", icon: "check", key: "r" },
          { to: "ignored", label: "Ignorar", icon: "eyeOff", key: "i" },
        ]
      : [
          {
            to: "unresolved",
            label: issue.status === "resolved" ? "Reabrir" : "Dejar de ignorar",
            icon: "undo",
            key: issue.status === "resolved" ? "r" : "i",
          },
        ];
  return (
    <li
      data-issue-idx={index}
      onMouseMove={onPointer}
      style={{ "--i": Math.min(index, 9) } as CSSProperties}
      className={`issue-row level-stripe-${lk}${selected ? " is-selected" : ""}${issue.status !== "unresolved" ? " is-muted" : ""}${cursor ? " is-cursor" : ""}${leaving ? " is-leaving" : ""}`}
      aria-current={cursor ? "true" : undefined}
    >
      {onQuick && (
        <div className="row-quick" role="group" aria-label={`Acciones rápidas para ${issue.shortId}`}>
          {quick.map((q) => (
            <button
              key={q.to}
              type="button"
              className="row-quick-btn"
              onClick={() => onQuick(q.to)}
              title={`${q.label} (${q.key})`}
              aria-label={`${q.label} ${issue.shortId}`}
              disabled={leaving}
            >
              <Icon name={q.icon} size={14} />
              <span>{q.label}</span>
            </button>
          ))}
          {onAssignMe && (
            <button
              type="button"
              className="row-quick-btn"
              onClick={onAssignMe}
              title="Asignarme (a)"
              aria-label={`Asignarme ${issue.shortId}`}
              disabled={leaving}
            >
              <Icon name="user" size={14} />
              <span>Asignarme</span>
            </button>
          )}
        </div>
      )}
      <label className="check">
        <CheckboxInput checked={selected} onChange={onToggle} disabled={!canWrite} aria-label={`Seleccionar ${issue.shortId}`} />
      </label>
      <div className="col-issue issue-main">
        <Link to={href} className="issue-title">
          {type ? (
            <>
              <strong>{type}</strong>
              {value && <span className="issue-value">{value}</span>}
            </>
          ) : (
            <strong>{issue.title}</strong>
          )}
        </Link>
        <div className="issue-meta">
          <LevelBadge level={issue.level} />
          <span className="issue-shortid">{issue.shortId}</span>
          {issue.culprit && <span className="issue-culprit" title={issue.culprit}>{issue.culprit}</span>}
          {showStatus && issue.status !== "unresolved" && <StatusPill status={issue.status} />}
          <IssueRowBadges issue={issue} />
        </div>
        <div className="issue-times">
          <span>
            <Icon name="clock" size={12} /> <RelTime value={issue.lastSeen} />
          </span>
          <span className="muted">
            primera vez <RelTime value={issue.firstSeen} />
          </span>
        </div>
      </div>
      <div className="col-graph">
        <Sparkline data={issue.series24h} width={120} height={30} />
      </div>
      <div className="col-num">
        <span className="num">{formatCount(issue.count)}</span>
        <span className="num-label">eventos</span>
      </div>
      <div className="col-num">
        <span className="num">{formatCount(issue.userCount)}</span>
        <span className="num-label">usuarios</span>
      </div>
      <IssueRowAssignee issue={issue} />
    </li>
  );
}

function IssueSkeleton() {
  return (
    <ul className="issue-list" aria-busy="true" aria-label="Cargando issues">
      {Array.from({ length: 6 }, (_, i) => (
        <li key={i} className="issue-row is-skeleton">
          <span />
          <div className="col-issue">
            <div className="skeleton" style={{ width: `${70 - i * 6}%` }} />
            <div className="skeleton" style={{ width: "40%" }} />
          </div>
          <div className="col-graph">
            <div className="skeleton skeleton-spark" />
          </div>
          <div className="col-num">
            <div className="skeleton" style={{ width: 32 }} />
          </div>
          <div className="col-num">
            <div className="skeleton" style={{ width: 24 }} />
          </div>
        </li>
      ))}
    </ul>
  );
}
