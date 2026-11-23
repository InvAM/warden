import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { EmptyState, ErrorState, KVTable, LoadingBlock, RelTime } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { absoluteTime } from "../../lib/time";
import { profilingApi, type Period } from "./api";
import { Flamegraph, FunctionTotalsTable } from "./Flamegraph";
import { CONTINUOUS_LABEL, formatMs, shortId } from "./format";
import "./profiling.css";
import { buttonVariants } from "../../components/ui/button";
import { NativeSelect } from "../../components/ui/native-select";
import { Disclosure } from "../../components/Disclosure";

export function ProfileDetailPage() {
  const { org } = useOrg();
  const { project } = useProject();
  const { profileId = "" } = useParams();
  const [thread, setThread] = useState<string | undefined>(undefined);
  const state = useAsync(() => profilingApi.profile(org.slug, project.slug, profileId, thread), [org.slug, project.slug, profileId, thread]);
  const p = state.data;
  useDocumentTitle(p ? `Perfil ${shortId(p.profileId)} · ${p.transaction || CONTINUOUS_LABEL}` : "Perfil");
  const base = `/${org.slug}/${project.slug}/profiling`;
  const title = p ? p.transaction || CONTINUOUS_LABEL : `Perfil ${shortId(profileId)}`;

  return (
    <div className="page page-wide pf-page">
      <PageHeader
        title={<span className={p?.transaction ? "mono pf-title" : undefined}>{title}</span>}
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Profiling", to: base },
          { label: `Perfil ${shortId(profileId)}` },
        ]}
        actions={
          p && (
            <a className={buttonVariants({ variant: "outline", size: "sm" })} href={profilingApi.rawUrl(org.slug, project.slug, p.profileId)}>
              <Icon name="code" size={14} /> Descargar JSON
            </a>
          )
        }
      >
        {p && (
          <p className="page-sub">
            {p.kind === "chunk" ? "Fragmento de perfilado continuo" : "Perfil de transacción"} · {formatMs(p.durationMs)} ·{" "}
            {p.sampleCount} muestras · <RelTime value={p.timestamp} />
          </p>
        )}
      </PageHeader>

      {state.error && !p && (
        state.errorStatus === 404 ? (
          <EmptyState icon="search" title="Perfil no encontrado">
            {state.error} <Link to={base}>Volver a Profiling</Link>
          </EmptyState>
        ) : (
          <ErrorState message={state.error} onRetry={state.reload} />
        )
      )}
      {state.loading && !p && <LoadingBlock rows={8} />}
      {p && (
        <div className="pf-detail">
          <section className="panel pf-panel" aria-label="Flame graph">
            <div className="pf-panel-head">
              <h2 className="pf-h2">Flame graph</h2>
              <label className="pf-inline">
                <span className="muted small">Hilo</span>
                <NativeSelect size="sm" value={p.thread} onChange={(e) => setThread(e.target.value)}>
                  <option value="all">Todos (excepto los del SDK)</option>
                  {p.threads.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name || t.id}
                      {t.active ? " · transacción" : ""}
                      {t.sdk ? " · SDK" : ""} ({t.samples})
                    </option>
                  ))}
                </NativeSelect>
              </label>
              {state.loading && <span className="muted small">Cargando…</span>}
            </div>
            {p.truncated && (
              <p className="pf-note small">El perfil superaba el máximo de muestras y se recortó; el final no aparece.</p>
            )}
            <Flamegraph graph={p.flamegraph} />
          </section>

          <div className="pf-detail-grid">
            <section className="panel pf-panel" aria-label="Funciones con más tiempo propio">
              <h2 className="pf-h2">Funciones con más tiempo propio</h2>
              <FunctionTotalsTable graph={p.flamegraph} />
            </section>
            <section className="panel pf-panel" aria-label="Detalles del perfil">
              <h2 className="pf-h2">Detalles</h2>
              <KVTable
                mono={false}
                rows={[
                  ["Inicio", absoluteTime(p.timestamp)],
                  ["Entorno", p.environment],
                  ...(p.release ? ([["Release", p.release]] as [string, string][]) : []),
                ]}
              />
              <Disclosure
                variant="plain"
                icon="braces"
                title="Detalles técnicos"
                hint={[p.platform, p.runtime, p.os].filter(Boolean).join(" · ")}
              >
                <KVTable
                  rows={[
                    ["ID", p.profileId],
                    ["Plataforma", p.platform],
                    ...(p.runtime ? ([["Runtime", p.runtime]] as [string, string][]) : []),
                    ...(p.os ? ([["Sistema", p.os]] as [string, string][]) : []),
                    ...(p.sdk ? ([["SDK", `${p.sdk.name} ${p.sdk.version}`]] as [string, string][]) : []),
                    ...(p.transactionId ? ([["Transacción (event_id)", p.transactionId]] as [string, string][]) : []),
                  ]}
                />
              </Disclosure>
              <h3 className="pf-h3">Relacionado</h3>
              <ul className="pf-related">
                {p.traceId && (
                  <li>
                    <Link to={`${base}?tab=profiles&traceId=${p.traceId}`}>Perfiles del trace {shortId(p.traceId)}</Link>
                  </li>
                )}
                {p.transaction && (
                  <li>
                    <Link to={`${base}/flamegraph?transaction=${encodeURIComponent(p.transaction)}`}>Flame graph agregado de la transacción</Link>
                  </li>
                )}
                {p.profilerId && (
                  <li>
                    <Link to={`${base}?tab=profiles&profilerId=${p.profilerId}`}>Otros fragmentos de la sesión {shortId(p.profilerId)}</Link>
                  </li>
                )}
              </ul>
            </section>
          </div>
        </div>
      )}
    </div>
  );
}

const PERIOD_LABEL: Record<Period, string> = { "1h": "la última hora", "24h": "las últimas 24 h", "7d": "los últimos 7 días", "14d": "los últimos 14 días" };

/** Flame graph merged from the latest profiles of one transaction. */
export function AggregatedFlamegraphPage() {
  const { org } = useOrg();
  const { project } = useProject();
  const [params] = useSearchParams();
  const transaction = params.get("transaction") ?? "";
  const period = (["1h", "24h", "7d", "14d"].includes(params.get("period") ?? "") ? params.get("period") : "24h") as Period;
  const environment = params.get("environment") ?? "";
  const release = params.get("release") ?? "";
  useDocumentTitle(`Flame graph · ${transaction || CONTINUOUS_LABEL}`);
  const state = useAsync(
    () => profilingApi.flamegraph(org.slug, project.slug, { transaction, period, environment, release }),
    [org.slug, project.slug, transaction, period, environment, release],
  );
  const base = `/${org.slug}/${project.slug}/profiling`;
  const listQuery = new URLSearchParams({ tab: "profiles", transaction: transaction || "__continuous__" });
  if (period !== "24h") listQuery.set("period", period);
  if (environment) listQuery.set("environment", environment);
  if (release) listQuery.set("release", release);
  const d = state.data;

  return (
    <div className="page page-wide pf-page">
      <PageHeader
        title={<span className={transaction ? "mono pf-title" : undefined}>{transaction || CONTINUOUS_LABEL}</span>}
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Profiling", to: `${base}?tab=transactions` },
          { label: "Flame graph agregado" },
        ]}
        actions={
          <Link className={buttonVariants({ variant: "outline", size: "sm" })} to={`${base}?${listQuery}`}>
            Ver perfiles
          </Link>
        }
      >
        <p className="page-sub">
          Todas las muestras de {PERIOD_LABEL[period]}
          {environment && ` en ${environment}`}
          {release && ` (release ${release})`} combinadas en un solo árbol de llamadas.
          {d && d.profilesTotal > d.profilesUsed && ` Se usan los ${d.profilesUsed} perfiles más recientes de ${d.profilesTotal}.`}
        </p>
      </PageHeader>
      {state.error && !d && <ErrorState message={state.error} onRetry={state.reload} />}
      {state.loading && !d && <LoadingBlock rows={8} />}
      {d && d.profilesUsed === 0 && <EmptyState icon="cpu" title="No hay perfiles de esta transacción en el periodo" />}
      {d && d.profilesUsed > 0 && (
        <>
          <section className="panel pf-panel" aria-label="Flame graph agregado">
            <div className="pf-panel-head">
              <h2 className="pf-h2">Flame graph</h2>
              <span className="muted small">
                {d.profilesUsed} perfil{d.profilesUsed === 1 ? "" : "es"}
              </span>
            </div>
            <Flamegraph graph={d} />
          </section>
          <section className="panel pf-panel" aria-label="Funciones con más tiempo propio">
            <h2 className="pf-h2">Funciones con más tiempo propio</h2>
            <FunctionTotalsTable graph={d} limit={25} />
          </section>
        </>
      )}
    </div>
  );
}
