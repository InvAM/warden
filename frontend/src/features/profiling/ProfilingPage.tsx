import { Term } from "../../components/Term";
import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { EmptyState, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { LoadSwap } from "../../components/motion";
import { SdkGuide } from "../performance/SdkGuide";
import { profilingSnippet } from "../performance/snippets";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { profilingApi, type FunctionSort, type Period, type ProfilingFilters } from "./api";
import { FunctionName } from "./Flamegraph";
import { CONTINUOUS_LABEL, formatChange, formatMs, shortId } from "./format";
import "./profiling.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { CheckboxInput } from "../../components/ui/checkbox";

type Tab = "functions" | "transactions" | "profiles";
const TABS: { id: Tab; label: string }[] = [
  { id: "functions", label: "Funciones lentas" },
  { id: "transactions", label: "Transacciones" },
  { id: "profiles", label: "Perfiles" },
];
const PERIODS: { id: Period; label: string }[] = [
  { id: "1h", label: "1 h" },
  { id: "24h", label: "24 h" },
  { id: "7d", label: "7 días" },
  { id: "14d", label: "14 días" },
];
const SORTS: { id: FunctionSort; label: string }[] = [
  { id: "self", label: "Tiempo propio" },
  { id: "total", label: "Tiempo total" },
  { id: "avg", label: "Promedio por perfil" },
  { id: "p75", label: "p75 por perfil" },
  { id: "count", label: "Perfiles" },
  { id: "regression", label: "Mayor regresión" },
];
/** Value of the transaction filter for continuous-profiling chunks (no transaction). */
const CONTINUOUS = "__continuous__";


/** URL-backed filters, so links from other pages (traces, issues) can open a filtered view. */
function useFilters() {
  const [params, setParams] = useSearchParams();
  const tab = (TABS.some((t) => t.id === params.get("tab")) ? params.get("tab") : "functions") as Tab;
  const period = (PERIODS.some((p) => p.id === params.get("period")) ? params.get("period") : "24h") as Period;
  const txnParam = params.get("transaction");
  const filters: ProfilingFilters = {
    period,
    environment: params.get("environment") ?? "",
    release: params.get("release") ?? "",
    transaction: txnParam === null ? null : txnParam === CONTINUOUS ? "" : txnParam,
  };
  const update = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) {
      if (v === null || v === "") next.delete(k);
      else next.set(k, v);
    }
    if (!("page" in changes)) next.delete("page");
    setParams(next, { replace: false });
  };
  return { params, tab, filters, txnParam, update };
}

export function ProfilingPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Profiling · ${project.name}`);
  const { params, tab, filters, txnParam, update } = useFilters();
  const filterOptions = useAsync(() => profilingApi.filters(org.slug, project.slug, filters.period), [org.slug, project.slug, filters.period]);
  const txnOptions = useAsync(
    () => profilingApi.transactions(org.slug, project.slug, { period: filters.period }),
    [org.slug, project.slug, filters.period],
  );
  const names = (txnOptions.data?.results ?? []).map((r) => r.transaction);
  const period = filters.period ?? "24h";
  const pinned = !!(txnParam || params.get("traceId") || params.get("profilerId"));
  const emptyHere = !!txnOptions.data && txnOptions.data.results.length === 0;
  // A5 / G1: tell "nothing in this range" from "never sent a profile" by looking at the widest window.
  const probe = useAsync(
    () => (emptyHere && period !== "14d" ? profilingApi.transactions(org.slug, project.slug, { period: "14d" }) : Promise.resolve(null)),
    [org.slug, project.slug, emptyHere, period],
  );
  const never = emptyHere && !pinned && (period === "14d" || (!!probe.data && probe.data.results.length === 0));
  const emptyPeriod = emptyHere && !pinned && !never;
  const deciding = !txnOptions.error && (!txnOptions.data || (emptyHere && period !== "14d" && !probe.data && !probe.error));

  return (
    <div className="page page-wide pf-page">
      <PageHeader
        title="Profiling"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Profiling" },
        ]}
      >
        <p className="page-sub">
          Qué código consume el tiempo de tus transacciones (<Term k="profiling">profiling</Term>), a partir de muestras de pila que envían los SDK de Sentry (perfiles por
          transacción y perfilado continuo).
        </p>
      </PageHeader>

      {txnOptions.error && <ErrorState message={txnOptions.error} onRetry={txnOptions.reload} />}
      <LoadSwap loading={deciding} skeleton={<LoadingBlock rows={6} />}>
      {never ? (
        <SdkGuide
          icon="flame"
          title="Descubre qué código consume el tiempo"
          intro={
            <>
              Todavía no llegó ningún perfil a este proyecto. Con el profiling activado verás las funciones más lentas, su evolución entre
              releases y un flame graph por transacción.
            </>
          }
          snippet={profilingSnippet}
          steps={[
            <>
              <strong>Despliega</strong> y genera tráfico. Usa tasas menores a 1.0 en producción.
            </>,
            <>
              <strong>Vuelve aquí:</strong> las funciones aparecen agrupadas en cuanto llega el primer perfil.
            </>,
          ]}
          action={
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                txnOptions.reload();
                probe.reload();
              }}
            >
              <Icon name="refresh" size={14} /> Comprobar de nuevo
            </Button>
          }
        />
      ) : (
      <>
      <div className="pf-toolbar">
        <Tabs idPrefix="pf-tab" label="Vista" value={tab} onChange={(id) => update({ tab: id === "functions" ? null : id })} tabs={TABS} />
      </div>
      <div className="pf-filters">
        <Tabs
          idPrefix="pf-period"
          label="Periodo"
          variant="segmented"
          value={filters.period ?? "24h"}
          onChange={(id) => update({ period: id === "24h" ? null : id })}
          tabs={PERIODS}
        />
        <NativeSelect
          size="sm"
          aria-label="Transacción"
          value={txnParam ?? ""}
          onChange={(e) => update({ transaction: e.target.value || null })}
        >
          <option value="">Todas las transacciones</option>
          {names.includes("") && <option value={CONTINUOUS}>{CONTINUOUS_LABEL}</option>}
          {txnParam && txnParam !== CONTINUOUS && !names.includes(txnParam) && <option value={txnParam}>{txnParam}</option>}
          {names
            .filter((n) => n)
            .map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
        </NativeSelect>
        <NativeSelect
          size="sm"
          aria-label="Entorno"
          value={filters.environment}
          onChange={(e) => update({ environment: e.target.value || null })}
        >
          <option value="">Todos los entornos</option>
          {filters.environment && !filterOptions.data?.environments.includes(filters.environment) && (
            <option value={filters.environment}>{filters.environment}</option>
          )}
          {filterOptions.data?.environments.map((e) => (
            <option key={e} value={e}>
              {e}
            </option>
          ))}
        </NativeSelect>
        <NativeSelect
          size="sm"
          aria-label="Release"
          value={filters.release}
          onChange={(e) => update({ release: e.target.value || null })}
        >
          <option value="">Todos los releases</option>
          {filters.release && !filterOptions.data?.releases.includes(filters.release) && (
            <option value={filters.release}>{filters.release}</option>
          )}
          {filterOptions.data?.releases.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </NativeSelect>
      </div>

      {emptyPeriod ? (
        <EmptyState
          icon="flame"
          title="No hay perfiles en este periodo"
          action={
            <Button type="button" variant="outline" size="sm" onClick={() => update({ period: "14d" })}>
              Ver últimos 14 días
            </Button>
          }
        >
          Este proyecto sí envió perfiles antes: amplía el rango para verlos.
        </EmptyState>
      ) : tab === "functions" ? (
        <FunctionsTab filters={filters} sort={(params.get("sort") as FunctionSort) || "self"} update={update} />
      ) : tab === "transactions" ? (
        <TransactionsTab filters={filters} update={update} />
      ) : (
        <ProfilesTab filters={filters} params={params} update={update} />
      )}
      </>
      )}
      </LoadSwap>
    </div>
  );
}

type Update = (changes: Record<string, string | null>) => void;

// --- slow functions -------------------------------------------------------------------------------

function FunctionsTab({ filters, sort, update }: { filters: ProfilingFilters; sort: FunctionSort; update: Update }) {
  const { org } = useOrg();
  const { project } = useProject();
  const [inApp, setInApp] = useState(false);
  const state = useAsync(
    () => profilingApi.functions(org.slug, project.slug, { ...filters, sort, inApp }),
    [org.slug, project.slug, filters.period, filters.environment, filters.release, filters.transaction, sort, inApp],
  );
  const rows = state.data?.results ?? [];
  return (
    <section className="panel pf-panel" aria-label="Funciones lentas">
      <div className="pf-panel-head">
        <label className="pf-inline">
          <span className="muted small">Ordenar por</span>
          <NativeSelect size="sm" value={sort} onChange={(e) => update({ sort: e.target.value === "self" ? null : e.target.value })}>
            {SORTS.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </NativeSelect>
        </label>
        <label className="pf-inline small">
          <CheckboxInput checked={inApp} onChange={(e) => setInApp(e.target.checked)} /> Solo tu código
        </label>
        {state.data && (
          <span className="muted small">
            {state.data.totalFunctions} funciones con muestras · cambio respecto al periodo anterior
          </span>
        )}
      </div>
      {state.error && !state.data && <ErrorState message={state.error} onRetry={state.reload} />}
      {state.loading && !state.data && <LoadingBlock rows={6} />}
      {state.data && rows.length === 0 && <p className="muted">No hay funciones para estos filtros.</p>}
      {rows.length > 0 && (
        <div className="table-scroll">
          <table className="data-table pf-table">
            <thead>
              <tr>
                <th>Función</th>
                <th className="pf-num" title="Suma del tiempo en que la función estaba en la cima de la pila">
                  Tiempo propio
                </th>
                <th className="pf-num" title="Tiempo total promedio de la función en cada perfil donde aparece">
                  Promedio
                </th>
                <th className="pf-num">p75</th>
                <th className="pf-num">Perfiles</th>
                <th className="pf-num">Cambio</th>
                <th>Transacciones</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.fingerprint}>
                  <td>
                    <FunctionName fn={r} />
                  </td>
                  <td className="pf-num">{formatMs(r.selfMs)}</td>
                  <td className="pf-num">{formatMs(r.avgMs)}</td>
                  <td className="pf-num">{formatMs(r.p75Ms)}</td>
                  <td className="pf-num">{r.profiles}</td>
                  <td className={`pf-num ${r.change !== null && r.change > 0.1 ? "pf-worse" : r.change !== null && r.change < -0.1 ? "pf-better" : ""}`}>
                    {formatChange(r.change)}
                  </td>
                  <td className="pf-txns">
                    {r.transactions.map((t) => (
                      <button key={t} type="button" className="pf-chip" onClick={() => update({ transaction: t || CONTINUOUS })}>
                        {t || CONTINUOUS_LABEL}
                      </button>
                    ))}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// --- transactions ---------------------------------------------------------------------------------

function TransactionsTab({ filters, update }: { filters: ProfilingFilters; update: Update }) {
  const { org } = useOrg();
  const { project } = useProject();
  const state = useAsync(
    () => profilingApi.transactions(org.slug, project.slug, filters),
    [org.slug, project.slug, filters.period, filters.environment, filters.release],
  );
  const base = `/${org.slug}/${project.slug}/profiling`;
  const rows = (state.data?.results ?? []).filter((r) => filters.transaction == null || r.transaction === filters.transaction);
  const flameLink = (transaction: string) => {
    const q = new URLSearchParams({ transaction });
    if (filters.period && filters.period !== "24h") q.set("period", filters.period);
    if (filters.environment) q.set("environment", filters.environment);
    if (filters.release) q.set("release", filters.release);
    return `${base}/flamegraph?${q}`;
  };
  return (
    <section className="panel pf-panel" aria-label="Transacciones con perfiles">
      {state.error && !state.data && <ErrorState message={state.error} onRetry={state.reload} />}
      {state.loading && !state.data && <LoadingBlock rows={5} />}
      {state.data && rows.length === 0 && <p className="muted">No hay transacciones con perfiles para estos filtros.</p>}
      {rows.length > 0 && (
        <div className="table-scroll">
          <table className="data-table pf-table">
            <thead>
              <tr>
                <th>Transacción</th>
                <th className="pf-num">Perfiles</th>
                <th className="pf-num">p75</th>
                <th className="pf-num"><Term k="p95">p95</Term></th>
                <th>Funciones con más tiempo propio</th>
                <th>Último</th>
                <th>
                  <span className="sr-only">Acciones</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.transaction}>
                  <td className="mono pf-txn-name">{r.transaction || <span className="muted">{CONTINUOUS_LABEL}</span>}</td>
                  <td className="pf-num">{r.profiles}</td>
                  <td className="pf-num">{formatMs(r.p75DurationMs)}</td>
                  <td className="pf-num">{formatMs(r.p95DurationMs)}</td>
                  <td>
                    <ul className="pf-top-fns">
                      {r.topFunctions.map((f) => (
                        <li key={f.fingerprint}>
                          <FunctionName fn={f} /> <span className="muted small">{formatMs(f.selfMs)}</span>
                        </li>
                      ))}
                    </ul>
                  </td>
                  <td className="small">
                    <RelTime value={r.lastSeen} />
                  </td>
                  <td className="pf-actions">
                    <Link className={buttonVariants({ variant: "outline", size: "sm" })} to={flameLink(r.transaction)}>
                      Flame graph
                    </Link>
                    <Button
                      type="button"
                      variant="ghost" size="sm"
                      onClick={() => update({ tab: "profiles", transaction: r.transaction || CONTINUOUS })}
                    >
                      Perfiles
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// --- profiles -------------------------------------------------------------------------------------

function ProfilesTab({ filters, params, update }: { filters: ProfilingFilters; params: URLSearchParams; update: Update }) {
  const { org } = useOrg();
  const { project } = useProject();
  const traceId = params.get("traceId") ?? "";
  const profilerId = params.get("profilerId") ?? "";
  const sort = params.get("sort") === "duration" ? "duration" : "timestamp";
  const page = Math.max(1, Number(params.get("page")) || 1);
  const [lookup, setLookup] = useState(traceId);
  const state = useAsync(
    () => profilingApi.profiles(org.slug, project.slug, { ...filters, traceId, profilerId, sort, page }),
    [org.slug, project.slug, filters.period, filters.environment, filters.release, filters.transaction, traceId, profilerId, sort, page],
  );
  const base = `/${org.slug}/${project.slug}/profiling`;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    update({ traceId: lookup.trim().replace(/-/g, "") || null });
  };
  const data = state.data;
  return (
    <section className="panel pf-panel" aria-label="Perfiles">
      <div className="pf-panel-head">
        <form className="pf-lookup" onSubmit={submit} role="search">
          <Input
            className="h-8 px-2 text-[13px] font-mono text-[13px]"
            value={lookup}
            onChange={(e) => setLookup(e.target.value)}
            placeholder="Trace ID (32 caracteres hex)"
            aria-label="Buscar perfiles por trace ID"
          />
          <Button type="submit" variant="outline" size="sm">
            <Icon name="search" size={14} /> Buscar
          </Button>
        </form>
        {(traceId || profilerId) && (
          <span className="pf-chip is-active">
            {traceId ? `Trace ${shortId(traceId)}` : `Sesión ${shortId(profilerId)}`}
            <button
              type="button"
              aria-label="Quitar filtro"
              onClick={() => {
                setLookup("");
                update({ traceId: null, profilerId: null });
              }}
            >
              <Icon name="x" size={12} />
            </button>
          </span>
        )}
        <label className="pf-inline">
          <span className="muted small">Ordenar por</span>
          <NativeSelect size="sm" value={sort} onChange={(e) => update({ sort: e.target.value === "duration" ? "duration" : null })}>
            <option value="timestamp">Más recientes</option>
            <option value="duration">Más lentos</option>
          </NativeSelect>
        </label>
      </div>
      {state.error && !data && <ErrorState message={state.error} onRetry={state.reload} />}
      {state.loading && !data && <LoadingBlock rows={6} />}
      {data && data.results.length === 0 && <p className="muted">No hay perfiles para estos filtros.</p>}
      {data && data.results.length > 0 && (
        <div className="table-scroll">
          <table className="data-table pf-table">
            <thead>
              <tr>
                <th>Perfil</th>
                <th>Transacción</th>
                <th className="pf-num">Duración</th>
                <th className="pf-num">Muestras</th>
                <th>Entorno · release</th>
                <th>Trace</th>
                <th>Fecha</th>
              </tr>
            </thead>
            <tbody>
              {data.results.map((p) => (
                <tr key={p.profileId}>
                  <td>
                    <Link className="mono" to={`${base}/profiles/${p.profileId}`}>
                      {shortId(p.profileId)}
                    </Link>
                    {p.kind === "chunk" && <span className="pf-tag">continuo</span>}
                  </td>
                  <td className="mono pf-txn-name">{p.transaction || <span className="muted">—</span>}</td>
                  <td className="pf-num">{formatMs(p.durationMs)}</td>
                  <td className="pf-num">{p.sampleCount}</td>
                  <td className="small">
                    {p.environment}
                    {p.release && <span className="muted"> · {p.release}</span>}
                  </td>
                  <td className="mono small">
                    {p.traceId ? (
                      <button type="button" className="pf-link" onClick={() => update({ traceId: p.traceId })}>
                        {shortId(p.traceId)}
                      </button>
                    ) : p.profilerId ? (
                      <button type="button" className="pf-link" title="Sesión de perfilado continuo" onClick={() => update({ profilerId: p.profilerId })}>
                        sesión {shortId(p.profilerId)}
                      </button>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="small">
                    <RelTime value={p.timestamp} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.pages > 1 && (
        <nav className="pager" aria-label="Paginación">
          <span className="muted small">
            Página {data.page} de {data.pages} · {data.total} perfiles
          </span>
          <div className="pager-btns">
            <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => update({ page: String(page - 1) })}>
              <Icon name="chevronLeft" size={14} /> Anterior
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={page >= data.pages} onClick={() => update({ page: String(page + 1) })}>
              Siguiente <Icon name="chevronRight" size={14} />
            </Button>
          </div>
        </nav>
      )}
    </section>
  );
}
