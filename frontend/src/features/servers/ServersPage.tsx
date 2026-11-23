// "Servidores": every server of the organization with its health light, CPU / memory / disk and the projects on it.
import { Kpi, KpiRow } from "../../components/Kpi";
import { useEffect } from "react";
import { Link } from "react-router-dom";
import { PageHeader } from "../../layout/AppShell";
import { useOrg } from "../../session";
import { ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { staggerStyle } from "../../components/motion";
import { AgentGuide } from "./AgentGuide";
import { ResponseSparkline } from "../monitors/components";
import { Icon } from "../../components/Icon";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { serversApi, type HostListItem } from "./api";
import { Meter, StatusBadge, formatBytes, formatUptime } from "./shared";
import "./servers.css";
import { buttonVariants } from "../../components/ui/button";

/** Worst first (the API already sends them so; kept here so a refresh can never reshuffle the grid). */
const STATUS_ORDER: Record<HostListItem["status"], number> = { critical: 0, warning: 1, silent: 2, ok: 3 };

function HostCard({ host, org, index }: { host: HostListItem; org: string; index: number }) {
  const issues = host.incidents.critical + host.incidents.warning;
  return (
    <li className={`srv-card srv-card-${host.status} stagger-item`} style={staggerStyle(index)}>
      <Link className="srv-card-link" to={`/${org}/servers/${host.id}`}>
        <div className="srv-card-head">
          <span className="srv-card-icon" aria-hidden="true">
            <Icon name="cpu" size={18} />
          </span>
          <div className="srv-card-title">
            <h2>{host.name}</h2>
            <span className="muted small">
              {host.os || host.hostname || "Servidor"}
              {host.cpuCount ? ` · ${host.cpuCount} CPU` : ""}
              {host.memTotal ? ` · ${formatBytes(host.memTotal, 0)} RAM` : ""}
            </span>
          </div>
          <StatusBadge status={host.status} />
        </div>
        <div className="srv-card-meters">
          <Meter label="CPU" value={host.cpu} />
          <Meter label="Memoria" value={host.memory} warn={80} />
          <Meter label={host.disk ? `Disco ${host.disk.mount}` : "Disco"} value={host.disk?.usedPercent} crit={85} />
        </div>
        <div className="srv-card-spark">
          <span className="muted small">CPU, última hora</span>
          <ResponseSparkline data={host.sparkline} width={180} height={30} />
        </div>
        <div className="srv-card-foot small">
          {issues > 0 ? (
            <span className={host.incidents.critical ? "srv-text-bad" : "srv-text-warn"}>
              <Icon name="alert" size={13} /> {issues} alerta{issues === 1 ? "" : "s"} activa{issues === 1 ? "" : "s"}
              {host.incidents.critical > 0 && host.incidents.warning > 0 && (
                <span className="muted">
                  {" "}
                  ({host.incidents.critical} crítica{host.incidents.critical === 1 ? "" : "s"})
                </span>
              )}
            </span>
          ) : (
            <span className="muted">Encendido hace {formatUptime(host.uptime)}</span>
          )}
          <span className="muted">
            {host.status === "silent" ? "Último dato " : "Actualizado "}
            <RelTime value={host.lastSeen} />
          </span>
        </div>
        {host.projects.length > 0 && (
          <ul className="srv-card-projects" aria-label="Proyectos en este servidor">
            {host.projects.map((p) => (
              <li key={p.id}>{p.name}</li>
            ))}
          </ul>
        )}
      </Link>
    </li>
  );
}

export function ServersPage() {
  const { org } = useOrg();
  useDocumentTitle(`Servidores · ${org.name}`);
  const state = useAsync(() => serversApi.list(org.slug), [org.slug]);
  const { reload } = state;
  useEffect(() => {
    const t = setInterval(reload, 30_000);
    return () => clearInterval(t);
  }, [reload]);
  const hosts = [...(state.data?.hosts ?? [])].sort(
    // Worst first: status, then open alerts (critical, then warning) within the same status, then name.
    (a, b) =>
      STATUS_ORDER[a.status] - STATUS_ORDER[b.status] ||
      b.incidents.critical - a.incidents.critical ||
      b.incidents.warning - a.incidents.warning ||
      a.name.localeCompare(b.name, "es"),
  );
  const bad = hosts.filter((h) => h.status === "critical").length;
  const openAlerts = hosts.reduce((n, h) => n + h.incidents.critical + h.incidents.warning, 0);
  const criticalAlerts = hosts.reduce((n, h) => n + h.incidents.critical, 0);
  const silent = hosts.filter((h) => h.status === "silent").length;

  return (
    <div className="page page-wide srv-page">
      <PageHeader
        title="Servidores"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: "Servidores" }]}
        actions={
          <Link
            className={buttonVariants({ variant: "outline" })}
            to={`/${org.slug}/servers/alerts`}
            aria-label={openAlerts ? `Alertas: ${openAlerts} activa${openAlerts === 1 ? "" : "s"}` : "Alertas"}
          >
            <Icon name="bell" size={16} /> Alertas
            {openAlerts > 0 && (
              <span className={`srv-alert-count${criticalAlerts ? " is-bad" : ""}`} aria-hidden="true">
                {openAlerts}
              </span>
            )}
          </Link>
        }
      >
        <p className="page-sub">
          Cómo están tus servidores: uso de CPU, memoria y disco, y qué proyectos corren en cada uno. Los datos los envía el agente de Warden
          cada 15 segundos.
        </p>
      </PageHeader>

      {hosts.length > 0 && (
        <KpiRow>
          <Kpi label="Servidores" value={hosts.length} />
          <Kpi label="Con alertas críticas" value={bad} tone={bad > 0 ? "bad" : undefined} />
          <Kpi label="Sin datos" value={silent} tone={silent > 0 ? "warn" : undefined} hint={silent > 0 ? "El agente dejó de enviar" : undefined} />
          <Kpi label="En orden" value={hosts.length - bad - silent} tone={bad === 0 && silent === 0 ? "good" : undefined} />
        </KpiRow>
      )}

      {state.error && !state.data && <ErrorState message={state.error} onRetry={reload} />}
      {state.loading && !state.data && <LoadingBlock rows={4} />}
      {state.data && hosts.length === 0 && <AgentGuide title="Aún no hay servidores: conecta el primero" />}
      {hosts.length > 0 && (
        <ul className="srv-grid" aria-label="Servidores">
          {hosts.map((h, i) => (
            <HostCard key={h.id} host={h} org={org.slug} index={i} />
          ))}
        </ul>
      )}
    </div>
  );
}
