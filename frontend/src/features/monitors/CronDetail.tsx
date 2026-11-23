import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import { useOrg, useProject, useProjectDsn } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { NotFoundPanel } from "../../layout/guards";
import { CodeBlock, EmptyState, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { useConfirm, useToast } from "../../components/feedback";
import { DirtyDot } from "../../components/forms";
import { FilterSelect } from "../../components/FilterSelect";
import { staggerStyle } from "../../components/motion";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { absoluteTime, shortDateTime } from "../../lib/time";
import { monitorsApi, type CronMonitor, type TimelineWindow } from "./api";
import { CheckInTimeline, HealthBadge, HEALTH_LABEL, StatusLegend, describeSchedule, formatDuration } from "./components";
import { CronEditorForm } from "./CronEditor";
import { cronSnippets } from "./snippets";
import "./monitors.css";
import { Button } from "../../components/ui/button";
import { MoreActions } from "../../components/MoreActions";

type TabId = "checkins" | "incidentes" | "configuracion" | "instalacion";
const TABS: TabId[] = ["checkins", "incidentes", "configuracion", "instalacion"];

export function CronDetailPage() {
  const { org, role } = useOrg();
  const { project } = useProject();
  const { slug = "" } = useParams();
  const navigate = useNavigate();
  const confirm = useConfirm();
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const tab = (TABS.includes(params.get("tab") as TabId) ? params.get("tab") : "checkins") as TabId;
  const [range, setRange] = useState<TimelineWindow>("24h");
  const [environment, setEnvironment] = useState("");
  const [configDirty, setConfigDirty] = useState(false);
  const dsn = useProjectDsn();
  const state = useAsync(
    () => monitorsApi.cron(org.slug, project.slug, slug, range, environment || undefined),
    [org.slug, project.slug, slug, range, environment],
  );
  const monitor = state.data;
  useDocumentTitle(monitor ? `${monitor.name} · Crons` : "Crons");
  const { reload } = state;
  useEffect(() => {
    const t = setInterval(reload, 30_000);
    return () => clearInterval(t);
  }, [reload]);

  const base = `/${org.slug}/${project.slug}/crons`;
  const admin = isAdmin(role);

  if (state.errorStatus === 404) {
    return <NotFoundPanel title="Monitor no encontrado" body="Puede que lo hayan eliminado o cambiado de slug." />;
  }
  if (state.error && !monitor) {
    return (
      <div className="page">
        <ErrorState message={state.error} onRetry={reload} />
      </div>
    );
  }
  if (!monitor) {
    return (
      <div className="page">
        <LoadingBlock rows={6} />
      </div>
    );
  }

  const setTab = (t: TabId) => setParams(t === "checkins" ? {} : { tab: t }, { replace: true });

  const setStatus = async (status: "active" | "paused", undoable: boolean) => {
    try {
      const updated = await monitorsApi.updateCron(org.slug, project.slug, monitor.slug, { status });
      state.setData(updated);
      toast.success(
        updated.status === "paused" ? "Monitor pausado" : "Monitor reanudado",
        undoable ? { action: { label: "Deshacer", onClick: () => void setStatus(status === "paused" ? "active" : "paused", false) } } : undefined,
      );
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
  const togglePause = () => setStatus(monitor.status === "paused" ? "active" : "paused", true);

  const sendTest = async () => {
    try {
      await monitorsApi.testCronNotification(org.slug, project.slug, monitor.slug);
      toast.success("Prueba en cola. Debería llegar en unos segundos.");
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const remove = async () => {
    const ok = await confirm({
      title: `Eliminar «${monitor.name}»`,
      body: "Se borran sus check-ins e incidentes. Si el SDK vuelve a enviar monitor_config, se creará de nuevo.",
      confirmLabel: "Eliminar monitor",
      danger: true,
    });
    if (!ok) return;
    try {
      await monitorsApi.deleteCron(org.slug, project.slug, monitor.slug);
      toast.success("Monitor eliminado");
      navigate(base, { replace: true });
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <div className="page page-wide mon-page">
      <PageHeader
        title={
          <span className="title-with-icon">
            {monitor.name} <HealthBadge status={monitor.health} />
          </span>
        }
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Crons", to: base },
          { label: monitor.name },
        ]}
        actions={
          admin && (
            <>
              <Button type="button" variant="outline" onClick={togglePause}>
                <Icon name={monitor.status === "paused" ? "refresh" : "clock"} size={15} />
                {monitor.status === "paused" ? "Reanudar" : "Pausar"}
              </Button>
              <MoreActions
                items={[
                  { key: "test", label: "Probar notificación", icon: <Icon name="send" size={15} />, onSelect: sendTest },
                  { key: "delete", label: "Eliminar monitor", icon: <Icon name="trash" size={15} />, danger: true, separator: true, onSelect: remove },
                ]}
              />
            </>
          )
        }
      >
        <p className="page-sub mon-meta">
          <code>{monitor.slug}</code>
          <span>{describeSchedule(monitor.schedule)}</span>
          <span>{monitor.timezone}</span>
          <span>margen {monitor.checkinMargin} min</span>
          <span>máx. {monitor.maxRuntime} min</span>
          {monitor.owner && <span>responsable: {monitor.owner.name || monitor.owner.email}</span>}
          {monitor.muted && <span className="mon-flag">silenciado</span>}
        </p>
      </PageHeader>

      <section className="panel mon-overview">
        <div className="mon-overview-head">
          <h2 className="panel-title">Línea de tiempo</h2>
          <div className="mon-toolbar">
            {monitor.environments.length > 1 || environment ? (
              <FilterSelect
                id="cron-detail-env"
                label="Entorno"
                value={environment}
                onChange={setEnvironment}
                options={[{ id: "", label: "Todos los entornos" }, ...monitor.environments.map((e) => ({ id: e.name, label: e.name }))]}
              />
            ) : null}
            <Tabs
              idPrefix="cron-detail-window"
              label="Periodo"
              variant="segmented"
              value={range}
              onChange={setRange}
              tabs={[
                { id: "24h", label: "24 h" },
                { id: "7d", label: "7 días" },
              ]}
            />
          </div>
        </div>
        <CheckInTimeline timeline={monitor.timeline} axis />
        <Legend />
        {monitor.environments.length === 0 ? (
          <EmptyState
            icon="timer"
            beam
            className="mon-waiting"
            title="Esperando el primer check-in…"
            action={
              tab !== "instalacion" && (
                <Button type="button" size="sm" onClick={() => setTab("instalacion")}>
                  Ver cómo conectarlo
                </Button>
              )
            }
          >
            En cuanto la tarea reporte, verás aquí cada ejecución. Esta página se actualiza sola.
          </EmptyState>
        ) : (
          <div className="mon-envs">
            {monitor.environments.map((env, i) => (
              <div key={env.name} className={`mon-env mon-env-${env.status} stagger-item`} style={staggerStyle(i)}>
                <div className="mon-env-head">
                  <strong>{env.name}</strong>
                  <HealthBadge status={env.status} />
                </div>
                <dl>
                  <dt>Último check-in</dt>
                  <dd>
                    <RelTime value={env.lastCheckIn} />
                  </dd>
                  <dt>Próximo esperado</dt>
                  <dd>{monitor.status === "paused" ? "—" : env.nextCheckIn ? <span title={absoluteTime(env.nextCheckIn)}>{shortDateTime(env.nextCheckIn)}</span> : "—"}</dd>
                  {env.openIncident && (
                    <>
                      <dt>Incidente abierto</dt>
                      <dd className="mon-text-bad">
                        desde <RelTime value={env.openIncident.startedAt} />
                      </dd>
                    </>
                  )}
                </dl>
              </div>
            ))}
          </div>
        )}
      </section>

      <Tabs
        idPrefix="cron-detail"
        label="Secciones del monitor"
        value={tab}
        onChange={setTab}
        className="mon-tabs"
        tabs={[
          { id: "checkins", label: "Check-ins" },
          { id: "incidentes", label: "Incidentes" },
          {
            id: "configuracion",
            label: (
              <>
                Configuración
                {configDirty && <DirtyDot />}
              </>
            ),
          },
          { id: "instalacion", label: "Instalación" },
        ]}
      />
      <div id="cron-detail-panel" role="tabpanel" aria-labelledby={`cron-detail-tab-${tab}`}>
        {tab === "checkins" && <CheckInsTable monitor={monitor} environment={environment} />}
        {tab === "incidentes" && <IncidentsTable monitor={monitor} />}
        {/* Kept mounted so unsaved edits survive a tab switch (the save bar and the tab dot keep reminding). */}
        <section className="panel" hidden={tab !== "configuracion"}>
          <CronEditorForm
            monitor={monitor}
            onDirtyChange={setConfigDirty}
            onSaved={(m) => {
              state.setData(m);
              if (m.slug !== monitor.slug) navigate(`${base}/${m.slug}?tab=configuracion`, { replace: true });
            }}
          />
        </section>
        {tab === "instalacion" && <SetupSnippets monitor={monitor} dsn={dsn} />}
      </div>
    </div>
  );
}

function Legend() {
  const items = ["ok", "error", "missed", "timeout", "in_progress", "empty"] as const;
  return <StatusLegend items={items.map((kind) => ({ kind, label: kind === "empty" ? "Sin check-ins" : HEALTH_LABEL[kind] }))} />;
}

function CheckInsTable({ monitor, environment }: { monitor: CronMonitor; environment: string }) {
  const { org } = useOrg();
  const { project } = useProject();
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState("");
  useEffect(() => setPage(1), [environment, status]);
  const state = useAsync(
    () => monitorsApi.checkIns(org.slug, project.slug, monitor.slug, { page, environment: environment || undefined, status: status || undefined }),
    [org.slug, project.slug, monitor.slug, page, environment, status, monitor.lastCheckIn],
  );
  const data = state.data;
  return (
    <section className="panel">
      <div className="mon-overview-head">
        <h2 className="panel-title">Check-ins</h2>
        <FilterSelect
          id="cron-checkin-status"
          label="Filtrar por estado"
          value={status}
          onChange={setStatus}
          options={[
            { id: "", label: "Todos los estados" },
            ...(["ok", "error", "missed", "timeout", "in_progress"] as const).map((s) => ({ id: s, label: HEALTH_LABEL[s] })),
          ]}
        />
      </div>
      {state.error && !data && <ErrorState message={state.error} onRetry={state.reload} />}
      {!data && !state.error && <LoadingBlock rows={4} label="Cargando check-ins…" />}
      {data && data.total === 0 && <p className="muted">{status ? "Ningún check-in con ese estado." : "Sin check-ins todavía."}</p>}
      {data && data.total > 0 && (
        <>
          <div className="table-scroll">
            <table className="data-table mon-table">
              <thead>
                <tr>
                  <th>Estado</th>
                  <th>Recibido</th>
                  <th>Esperado</th>
                  <th>Duración</th>
                  <th>Entorno</th>
                  <th>Release</th>
                  <th>ID</th>
                </tr>
              </thead>
              <tbody>
                {data.results.map((c) => (
                  <tr key={c.id}>
                    <td>
                      <HealthBadge status={c.status} />
                    </td>
                    <td title={absoluteTime(c.createdAt)}>{shortDateTime(c.createdAt)}</td>
                    <td className="muted">{c.expectedTime ? shortDateTime(c.expectedTime) : "—"}</td>
                    <td>{formatDuration(c.duration)}</td>
                    <td>{c.environment}</td>
                    <td className="mono small">{c.release ?? "—"}</td>
                    <td className="mono small muted" title={c.traceId ? `trace ${c.traceId}` : undefined}>
                      {c.checkInId.slice(0, 8)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {data.pages > 1 && <Pager page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="check-ins" />}
        </>
      )}
    </section>
  );
}

export function Pager({ page, pages, total, onPage, noun }: { page: number; pages: number; total: number; onPage: (p: number) => void; noun: string }) {
  return (
    <nav className="pager" aria-label="Paginación">
      <span className="muted small">
        {total} {noun} · página {page} de {pages}
      </span>
      <div className="pager-btns">
        <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          <Icon name="chevronLeft" size={14} /> Anterior
        </Button>
        <Button type="button" variant="outline" size="sm" disabled={page >= pages} onClick={() => onPage(page + 1)}>
          Siguiente <Icon name="chevronRight" size={14} />
        </Button>
      </div>
    </nav>
  );
}

function IncidentsTable({ monitor }: { monitor: CronMonitor }) {
  const { org } = useOrg();
  const { project } = useProject();
  const state = useAsync(
    () => monitorsApi.cronIncidents(org.slug, project.slug, monitor.slug),
    [org.slug, project.slug, monitor.slug, monitor.health],
  );
  if (state.error && !state.data) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={3} />;
  if (!state.data.length) {
    return (
      <EmptyState icon="check" title="Sin incidentes">
        Abrimos uno tras {monitor.failureIssueThreshold} fallo{monitor.failureIssueThreshold === 1 ? "" : "s"} consecutivo
        {monitor.failureIssueThreshold === 1 ? "" : "s"} y lo cerramos tras {monitor.recoveryThreshold} OK.
      </EmptyState>
    );
  }
  return (
    <section className="panel">
      <div className="table-scroll">
        <table className="data-table mon-table">
          <thead>
            <tr>
              <th>Estado</th>
              <th>Entorno</th>
              <th>Inicio</th>
              <th>Fin</th>
              <th>Duración</th>
              <th>Motivo</th>
            </tr>
          </thead>
          <tbody>
            {state.data.map((i) => (
              <tr key={i.id}>
                <td>{i.resolvedAt ? <span className="mon-badge mon-ok">Resuelto</span> : <span className="mon-badge mon-error">Abierto</span>}</td>
                <td>{i.environment}</td>
                <td title={absoluteTime(i.startedAt)}>{shortDateTime(i.startedAt)}</td>
                <td>{i.resolvedAt ? shortDateTime(i.resolvedAt) : "—"}</td>
                <td>{formatDuration(i.durationSeconds)}</td>
                <td>{HEALTH_LABEL[i.failureStatus as keyof typeof HEALTH_LABEL] ?? i.failureStatus}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function SetupSnippets({ monitor, dsn }: { monitor: CronMonitor; dsn: string | null }) {
  const { org } = useOrg();
  const { project } = useProject();
  const snippets = cronSnippets(monitor, dsn);
  const [shown, setShown] = useState(snippets[0].id);
  const current = snippets.find((s) => s.id === shown) ?? snippets[0];
  return (
    <section className="panel mon-setup">
      {!dsn && (
        <p className="callout callout-sm">
          <Icon name="key" size={14} /> El proyecto no tiene claves activas.{" "}
          <Link to={`/${org.slug}/${project.slug}/settings#claves`}>Crea una</Link> para obtener el DSN.
        </p>
      )}
      <Tabs idPrefix="cron-setup" label="Lenguaje" variant="segmented" value={shown} onChange={setShown} tabs={snippets.map((s) => ({ id: s.id, label: s.label }))} />
      <div id="cron-setup-panel" role="tabpanel">
        {current.note && <p className="muted small mon-setup-note">{current.note}</p>}
        <CodeBlock code={current.code} lang={current.lang} />
      </div>
      <p className="muted small">
        El SDK envía la configuración (<code>monitor_config</code>) en cada check-in: si cambias el horario en el código, Warden lo actualiza.
      </p>
    </section>
  );
}
