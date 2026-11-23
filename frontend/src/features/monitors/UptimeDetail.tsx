import { useEffect, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { NotFoundPanel } from "../../layout/guards";
import { EmptyState, ErrorState, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { useConfirm, useToast } from "../../components/feedback";
import { DirtyDot } from "../../components/forms";
import { FilterSelect } from "../../components/FilterSelect";
import { LoadSwap } from "../../components/motion";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { absoluteTime, shortDateTime } from "../../lib/time";
import { monitorsApi, type SeriesPoint, type SeriesWindow, type UptimeMonitor } from "./api";
import {
  ResponseChart,
  StatTile,
  StatusBars,
  StatusLegend,
  UPTIME_LEGEND,
  UptimeBadge,
  formatDuration,
  formatMs,
  formatPercent,
  uptimeBarsFromSeries,
  uptimeLabel,
} from "./components";
import { Pager } from "./CronDetail";
import { UptimeEditorForm } from "./UptimeEditor";
import "./monitors.css";
import { Button } from "../../components/ui/button";
import { MoreActions } from "../../components/MoreActions";

type TabId = "comprobaciones" | "incidentes" | "configuracion";
const TABS: TabId[] = ["comprobaciones", "incidentes", "configuracion"];

export function UptimeDetailPage() {
  const { org, role } = useOrg();
  const { project } = useProject();
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const confirm = useConfirm();
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const tab = (TABS.includes(params.get("tab") as TabId) ? params.get("tab") : "comprobaciones") as TabId;
  const [range, setRange] = useState<SeriesWindow>("24h");
  const [checking, setChecking] = useState(false);
  const [configDirty, setConfigDirty] = useState(false);
  const state = useAsync(() => monitorsApi.uptime(org.slug, project.slug, id), [org.slug, project.slug, id]);
  const monitor = state.data;
  useDocumentTitle(monitor ? `${monitor.name} · Uptime` : "Uptime");
  const { reload } = state;
  useEffect(() => {
    const t = setInterval(reload, 30_000);
    return () => clearInterval(t);
  }, [reload]);
  const series = useAsync(
    () => (monitor ? monitorsApi.uptimeSeries(org.slug, project.slug, monitor.id, range) : Promise.resolve(null)),
    [org.slug, project.slug, monitor?.id, range, monitor?.lastCheckedAt],
  );

  const base = `/${org.slug}/${project.slug}/uptime`;
  const admin = isAdmin(role);

  if (state.errorStatus === 404) return <NotFoundPanel title="Monitor no encontrado" body="Puede que lo hayan eliminado." />;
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

  const setTab = (t: TabId) => setParams(t === "comprobaciones" ? {} : { tab: t }, { replace: true });

  const checkNow = async () => {
    setChecking(true);
    try {
      const result = await monitorsApi.checkNow(org.slug, project.slug, monitor.id);
      if (result.status === "up") toast.success(`Operativo · HTTP ${result.statusCode} · ${formatMs(result.responseTimeMs)}`);
      else toast.error(result.error ?? "Caído");
      reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setChecking(false);
    }
  };

  const setActive = async (active: boolean, undoable: boolean) => {
    try {
      const updated = await monitorsApi.updateUptime(org.slug, project.slug, monitor.id, { active });
      state.setData(updated);
      toast.success(
        updated.active ? "Monitor reanudado" : "Monitor pausado",
        undoable ? { action: { label: "Deshacer", onClick: () => void setActive(!active, false) } } : undefined,
      );
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
  const toggleActive = () => setActive(!monitor.active, true);

  const sendTest = async () => {
    try {
      await monitorsApi.testUptimeNotification(org.slug, project.slug, monitor.id);
      toast.success("Prueba en cola. Debería llegar en unos segundos.");
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const remove = async () => {
    const ok = await confirm({
      title: `Eliminar «${monitor.name}»`,
      body: "Se borran su historial de comprobaciones e incidentes.",
      confirmLabel: "Eliminar monitor",
      danger: true,
    });
    if (!ok) return;
    try {
      await monitorsApi.deleteUptime(org.slug, project.slug, monitor.id);
      toast.success("Monitor eliminado");
      navigate(base, { replace: true });
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const ssl = monitor.sslDaysLeft;
  const sslTone = ssl === null ? undefined : ssl < 0 ? "bad" : ssl <= monitor.sslWarningDays ? "warn" : "good";
  const pctTone = (v: number | null) => (v === null ? undefined : v >= 99.9 ? "good" : v >= 99 ? "warn" : "bad");

  return (
    <div className="page page-wide mon-page">
      <PageHeader
        title={
          <span className="title-with-icon">
            {monitor.name} <UptimeBadge status={monitor.status} />
          </span>
        }
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Uptime", to: base },
          { label: monitor.name },
        ]}
        actions={
          admin && (
            <>
              <Button type="button" onClick={checkNow} disabled={checking}>
                {checking ? <Spinner size={14} /> : <Icon name="refresh" size={15} />} Comprobar ahora
              </Button>
              <Button type="button" variant="outline" onClick={toggleActive}>
                <Icon name="clock" size={15} /> {monitor.active ? "Pausar" : "Reanudar"}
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
          <a className="mono" href={monitor.url} target="_blank" rel="noreferrer noopener">
            {monitor.method} {monitor.url} <Icon name="external" size={12} />
          </a>
          <span>cada {monitor.intervalMinutes} min</span>
          <span>espera {monitor.expectedStatus}</span>
          {monitor.environment && <span className="mon-flag">{monitor.environment}</span>}
          {monitor.lastCheckedAt && (
            <span>
              última comprobación <RelTime value={monitor.lastCheckedAt} />
            </span>
          )}
        </p>
      </PageHeader>

      {monitor.openIncident && (
        <div className="mon-incident-banner" role="alert">
          <Icon name="alert" size={16} />
          <div>
            <strong>Caído desde {shortDateTime(monitor.openIncident.startedAt)}</strong> ({formatDuration(monitor.openIncident.downtimeSeconds)})
            {monitor.openIncident.error && <div className="small">{monitor.openIncident.error}</div>}
          </div>
        </div>
      )}

      {!monitor.lastCheckedAt && monitor.status !== "paused" ? (
        <EmptyState
          icon="pulse"
          beam
          className="mon-waiting"
          title="Haciendo la primera comprobación…"
          action={
            admin && (
              <Button type="button" size="sm" onClick={checkNow} disabled={checking}>
                {checking ? <Spinner size={14} /> : <Icon name="refresh" size={14} />} Comprobar ahora
              </Button>
            )
          }
        >
          Sale en unos segundos y luego {monitor.intervalMinutes === 1 ? "cada minuto" : `cada ${monitor.intervalMinutes} minutos`}. Esta página
          se actualiza sola.
        </EmptyState>
      ) : (
        <>
          <div className="mon-stats">
            <StatTile label="Disponibilidad 24 h" value={formatPercent(monitor.uptime["24h"])} tone={pctTone(monitor.uptime["24h"])} />
            <StatTile label="7 días" value={formatPercent(monitor.uptime["7d"])} tone={pctTone(monitor.uptime["7d"])} />
            <StatTile label="30 días" value={formatPercent(monitor.uptime["30d"])} tone={pctTone(monitor.uptime["30d"])} />
            <StatTile label="Respuesta media 24 h" value={formatMs(monitor.avgResponseMs24h)} />
            <StatTile
              label={monitor.sslExpiresAt ? `Certificado · vence ${shortDateTime(monitor.sslExpiresAt)}` : "Certificado SSL"}
              value={ssl === null ? "—" : ssl < 0 ? "Vencido" : `${ssl} días`}
              tone={sslTone}
            />
          </div>

          <section className="panel">
            <div className="mon-overview-head">
              <h2 className="panel-title">Disponibilidad y tiempo de respuesta</h2>
              <Tabs
                idPrefix="uptime-window"
                label="Periodo"
                variant="segmented"
                value={range}
                onChange={setRange}
                tabs={[
                  { id: "24h", label: "24 h" },
                  { id: "7d", label: "7 días" },
                  { id: "30d", label: "30 días" },
                ]}
              />
            </div>
            {series.error && <ErrorState message={series.error} onRetry={series.reload} />}
            <LoadSwap loading={!series.data && !series.error} skeleton={<LoadingBlock rows={3} label="Cargando la serie…" />}>
              {series.data && <SeriesView points={series.data.points} window={series.data.window} bucketSeconds={series.data.bucketSeconds} />}
            </LoadSwap>
          </section>
        </>
      )}

      <Tabs
        idPrefix="uptime-detail"
        label="Secciones del monitor"
        value={tab}
        onChange={setTab}
        className="mon-tabs"
        tabs={[
          { id: "comprobaciones", label: "Comprobaciones" },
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
        ]}
      />
      <div id="uptime-detail-panel" role="tabpanel" aria-labelledby={`uptime-detail-tab-${tab}`}>
        {tab === "comprobaciones" && <ChecksTable monitor={monitor} />}
        {tab === "incidentes" && <IncidentsTable monitor={monitor} />}
        {/* Kept mounted so unsaved edits survive a tab switch (the save bar and the tab dot keep reminding). */}
        <section className="panel" hidden={tab !== "configuracion"}>
          <UptimeEditorForm monitor={monitor} onSaved={(m) => state.setData(m)} onDirtyChange={setConfigDirty} />
        </section>
      </div>
    </div>
  );
}

function ChecksTable({ monitor }: { monitor: UptimeMonitor }) {
  const { org } = useOrg();
  const { project } = useProject();
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState("");
  useEffect(() => setPage(1), [status]);
  const state = useAsync(
    () => monitorsApi.uptimeChecks(org.slug, project.slug, monitor.id, page, status || undefined),
    [org.slug, project.slug, monitor.id, page, status, monitor.lastCheckedAt],
  );
  const data = state.data;
  return (
    <section className="panel">
      <div className="mon-overview-head">
        <h2 className="panel-title">Registro de comprobaciones</h2>
        <FilterSelect
          id="uptime-check-status"
          label="Filtrar por estado"
          value={status}
          onChange={setStatus}
          options={[
            { id: "", label: "Todas" },
            { id: "up", label: "Operativo" },
            { id: "down", label: "Caído" },
          ]}
        />
      </div>
      {state.error && !data && <ErrorState message={state.error} onRetry={state.reload} />}
      {!data && !state.error && <LoadingBlock rows={4} label="Cargando comprobaciones…" />}
      {data && data.total === 0 && <p className="muted">{status ? "Ninguna comprobación con ese estado." : "Sin comprobaciones todavía."}</p>}
      {data && data.total > 0 && (
        <>
          <div className="table-scroll">
            <table className="data-table mon-table">
              <thead>
                <tr>
                  <th>Estado</th>
                  <th>Hora</th>
                  <th>HTTP</th>
                  <th>Respuesta</th>
                  <th>Detalle</th>
                </tr>
              </thead>
              <tbody>
                {data.results.map((c) => (
                  <tr key={c.id}>
                    <td>
                      <UptimeBadge status={c.status} />
                    </td>
                    <td title={absoluteTime(c.checkedAt)}>{shortDateTime(c.checkedAt)}</td>
                    <td className="mono">{c.statusCode ?? "—"}</td>
                    <td>{formatMs(c.responseTimeMs)}</td>
                    <td className="small">
                      {c.error ?? (c.finalUrl && c.finalUrl !== monitor.url ? <span className="muted mono">→ {c.finalUrl}</span> : "")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {data.pages > 1 && <Pager page={data.page} pages={data.pages} total={data.total} onPage={setPage} noun="comprobaciones" />}
        </>
      )}
    </section>
  );
}

const PERIOD: Record<SeriesWindow, string> = { "24h": "Últimas 24 horas", "7d": "Últimos 7 días", "30d": "Últimos 30 días" };

/** Status strip (green / amber / red / gray) over the response-time chart, same period. */
function SeriesView({ points, window, bucketSeconds }: { points: SeriesPoint[]; window: SeriesWindow; bucketSeconds: number | null }) {
  const bars = uptimeBarsFromSeries(points, window, bucketSeconds);
  const first = bars.length ? bars[0].title.split(" – ")[0] : "";
  return (
    <div className="mon-series">
      <StatusBars key={window} bars={bars} label={`${PERIOD[window]}: ${uptimeLabel(bars, ["tramo", "tramos"])}`} axis={[first, "ahora"]} />
      <StatusLegend items={UPTIME_LEGEND} />
      <h3 className="mon-series-sub">Tiempo de respuesta</h3>
      <ResponseChart points={points} />
    </div>
  );
}

function IncidentsTable({ monitor }: { monitor: UptimeMonitor }) {
  const { org } = useOrg();
  const { project } = useProject();
  const state = useAsync(
    () => monitorsApi.uptimeIncidents(org.slug, project.slug, monitor.id),
    [org.slug, project.slug, monitor.id, monitor.status],
  );
  if (state.error && !state.data) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={3} />;
  if (!state.data.length) {
    return (
      <EmptyState icon="check" title="Sin caídas registradas">
        Abrimos un incidente tras {monitor.failureThreshold} comprobación{monitor.failureThreshold === 1 ? "" : "es"} fallida
        {monitor.failureThreshold === 1 ? "" : "s"} seguida{monitor.failureThreshold === 1 ? "" : "s"}.
      </EmptyState>
    );
  }
  const total = state.data.reduce((acc, i) => acc + i.downtimeSeconds, 0);
  return (
    <section className="panel">
      <p className="muted small">
        {state.data.length} incidente{state.data.length === 1 ? "" : "s"} · {formatDuration(total)} de caída en total
      </p>
      <div className="table-scroll">
        <table className="data-table mon-table">
          <thead>
            <tr>
              <th>Estado</th>
              <th>Inicio</th>
              <th>Fin</th>
              <th>Caída</th>
              <th>Error</th>
            </tr>
          </thead>
          <tbody>
            {state.data.map((i) => (
              <tr key={i.id}>
                <td>{i.resolvedAt ? <span className="mon-badge mon-ok">Resuelto</span> : <span className="mon-badge mon-error">En curso</span>}</td>
                <td title={absoluteTime(i.startedAt)}>{shortDateTime(i.startedAt)}</td>
                <td>{i.resolvedAt ? shortDateTime(i.resolvedAt) : "—"}</td>
                <td>{formatDuration(i.downtimeSeconds)}</td>
                <td className="small">
                  {i.statusCode ? `HTTP ${i.statusCode} · ` : ""}
                  {i.error ?? "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
