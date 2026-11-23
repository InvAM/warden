import { Kpi, KpiRow } from "../../components/Kpi";
import { Term } from "../../components/Term";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { isAdmin } from "../../api";
import { useOrg, useProject, useProjectDsn } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { EmptyState, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { FilterSelect } from "../../components/FilterSelect";
import { LoadSwap, staggerStyle } from "../../components/motion";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { monitorsApi, type TimelineWindow } from "./api";
import { CheckInTimeline, HealthBadge, describeSchedule } from "./components";
import { quickstartSnippet } from "./snippets";
import "./monitors.css";
import { buttonVariants } from "../../components/ui/button";

const REFRESH_MS = 30_000;

export function CronListPage() {
  const { org, role } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Crons · ${project.name}`);
  const [range, setRange] = useState<TimelineWindow>("24h");
  const [environment, setEnvironment] = useState("");
  const state = useAsync(
    () => monitorsApi.crons(org.slug, project.slug, range, environment || undefined),
    [org.slug, project.slug, range, environment],
  );
  const { reload } = state;
  useEffect(() => {
    const t = setInterval(reload, REFRESH_MS);
    return () => clearInterval(t);
  }, [reload]);

  const admin = isAdmin(role);
  const base = `/${org.slug}/${project.slug}/crons`;
  const all = state.data ?? [];
  const envs = [...new Set(all.flatMap((m) => m.environments.map((e) => e.name)))].sort();
  const failing = all.filter((m) => ["error", "missed", "timeout"].includes(m.health)).length;
  // No monitor at all (not "none in this environment"): the guided start replaces filters and KPIs.
  const nothingYet = !!state.data && all.length === 0 && !environment;

  return (
    <div className="page page-wide mon-page">
      <PageHeader
        title="Crons"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Crons" },
        ]}
        actions={
          // Always in the header, also while the list is empty.
          admin && (
            <Link className={buttonVariants({ variant: "default" })} to={`${base}/new`}>
              <Icon name="plus" size={16} /> Nuevo monitor
            </Link>
          )
        }
      >
        <p className="page-sub">
          <Term k="cron">Tareas programadas</Term> que reportan con los SDK de Sentry (<code>monitor</code>, <code>withMonitor</code>) o por HTTP. Si
          una no llega a tiempo, falla o se cuelga, abrimos un incidente y avisamos.
        </p>
      </PageHeader>

      {state.error && !state.data && <ErrorState message={state.error} onRetry={reload} />}

      {nothingYet ? (
        <CronEmptyState admin={admin} newHref={`${base}/new`} />
      ) : (
        <LoadSwap loading={state.loading && !state.data && !state.error} skeleton={<LoadingBlock rows={5} label="Cargando monitores…" />}>
          {all.length > 0 && (
            <KpiRow>
              <Kpi label="Monitores" value={all.length} />
              <Kpi label="Con fallos" value={failing} tone={failing > 0 ? "bad" : "good"} hint={failing === 0 ? "Todo corrió a tiempo" : undefined} />
              <Kpi label="Pausados" value={all.filter((m) => m.status === "paused").length} />
            </KpiRow>
          )}

          <div className="mon-toolbar">
            <Tabs
              idPrefix="cron-window"
              label="Periodo de la línea de tiempo"
              variant="segmented"
              value={range}
              onChange={setRange}
              tabs={[
                { id: "24h", label: "24 h" },
                { id: "7d", label: "7 días" },
              ]}
            />
            {(envs.length > 0 || environment) && (
              <FilterSelect
                id="cron-env"
                label="Entorno"
                value={environment}
                onChange={setEnvironment}
                options={[{ id: "", label: "Todos los entornos" }, ...[...new Set([...envs, environment].filter(Boolean))].map((e) => ({ id: e, label: e }))]}
              />
            )}
          </div>

          {all.length === 0 ? (
            <EmptyState icon="filter" title="Ningún monitor reporta en este entorno">
              Prueba con{" "}
              <button type="button" className="link-btn" onClick={() => setEnvironment("")}>
                todos los entornos
              </button>
              .
            </EmptyState>
          ) : (
            <section className="panel mon-list" aria-label="Monitores cron">
              <div className="mon-list-head" aria-hidden="true">
                <span>Monitor</span>
                <span>Estado</span>
                <span>Último check-in</span>
                <span>Próximo</span>
                <span>{range === "24h" ? "Últimas 24 h" : "Últimos 7 días"}</span>
              </div>
              <ul>
                {all.map((m, i) => (
                  <li key={m.id} className={`mon-row stagger-item mon-row-${m.health}`} style={staggerStyle(i)}>
                    <div className="mon-row-main">
                      <Link to={`${base}/${m.slug}`} className="mon-row-title">
                        {m.name}
                      </Link>
                      <span className="muted small mon-row-sub">
                        <code>{m.slug}</code> · {describeSchedule(m.schedule)} · {m.timezone}
                        {m.muted && <span className="mon-flag">silenciado</span>}
                      </span>
                    </div>
                    <div>
                      <HealthBadge status={m.health} />
                      {m.environments.length > 1 && <div className="muted small">{m.environments.length} entornos</div>}
                    </div>
                    <div className="small mon-cell" data-label="Último">
                      <RelTime value={m.lastCheckIn} />
                    </div>
                    <div className="small mon-cell" data-label="Próximo">
                      {m.status === "paused" ? <span className="muted">—</span> : <RelTime value={m.nextCheckIn} />}
                    </div>
                    <CheckInTimeline timeline={m.timeline} compact />
                  </li>
                ))}
              </ul>
            </section>
          )}
        </LoadSwap>
      )}
    </div>
  );
}

/** No monitors yet: one snippet in the project's language, with its real DSN; or create it by hand. */
function CronEmptyState({ admin, newHref }: { admin: boolean; newHref: string }) {
  const { project } = useProject();
  const dsn = useProjectDsn();
  const snippet = quickstartSnippet(project.platform, dsn);
  const lang = snippet.id === "curl" ? "cualquier lenguaje (HTTP)" : snippet.label;
  return (
    <EmptyState
      icon="timer"
      beam
      title="Vigila tus tareas programadas"
      steps={[
        <>
          <strong>Envuelve la tarea</strong> con el monitor de Sentry ({lang}).{" "}
          {dsn ? "El código de abajo ya lleva el DSN de este proyecto." : "Reemplaza el DSN de ejemplo por el de tu proyecto."}
        </>,
        <>
          <strong>Ejecútala una vez.</strong> El primer check-in crea el monitor con su horario (<code>monitor_config</code>).
        </>,
        <>
          <strong>Listo:</strong> si no llega a tiempo, falla o se cuelga, abrimos un incidente y te avisamos.
        </>,
      ]}
      snippet={{ code: snippet.code, lang: snippet.lang }}
      setupLink
      action={
        admin && (
          <Link className={buttonVariants({ variant: "outline" })} to={newHref}>
            <Icon name="plus" size={15} /> Crear monitor a mano
          </Link>
        )
      }
    >
      Te avisamos cuando un cron no se ejecuta, falla o tarda demasiado. Lo más rápido es reportarlo desde el código:
    </EmptyState>
  );
}
