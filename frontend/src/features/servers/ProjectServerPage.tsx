// Project tab "Servidor": the servers that run this project, the project's CPU / memory, its services, its website
// traffic (requests per minute, 5xx, response time), folders and databases.
import { Term } from "../../components/Term";
import { useEffect, useState } from "react";
import { Icon } from "../../components/Icon";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "../../components/ui/collapsible";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../../components/ui/tabs";
import { Link } from "react-router-dom";
import { PageHeader } from "../../layout/AppShell";
import { useOrg, useProject } from "../../session";
import { ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { AgentGuide } from "./AgentGuide";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { serversApi, type Host, type Period, type ProjectOnHost } from "./api";
import { IncidentList, UnitsTable, pick } from "./HostPage";
import {
  ChartPanel,
  LineChart,
  PeriodTabs,
  StatusBadge,
  formatBytes,
  formatMs,
  formatNumber,
  formatPct,
  toChartSeries,
  unitFormatter,
} from "./shared";
import "./servers.css";

const PROJECT_METRICS = ["project.cpu", "project.memory", "http.requests", "http.5xx", "http.4xx", "http.p50", "http.p95"];

function Tile({ label, value, hint, tone }: { label: string; value: string; hint?: string; tone?: "bad" | "" }) {
  return (
    <div className={`srv-tile${tone === "bad" ? " is-bad" : ""}`}>
      <span className="srv-tile-label">{label}</span>
      <span className="srv-tile-value">{value}</span>
      {hint && <span className="srv-tile-hint">{hint}</span>}
    </div>
  );
}

function ProjectCharts({ org, project, host }: { org: string; project: string; host: Host }) {
  const [period, setPeriod] = useState<Period>("24h");
  const state = useAsync(() => serversApi.projectSeries(org, project, host.id, PROJECT_METRICS, period), [org, project, host.id, period]);
  const series = state.data?.series ?? [];
  const range = state.data ? { start: Date.parse(state.data.start) / 1000, end: Date.parse(state.data.end) / 1000 } : {};
  const hasHttp = series.some((s) => s.metric.startsWith("http."));
  const statusNames: Record<string, string> = { "http.requests": "Todas", "http.5xx": "Errores 5xx", "http.4xx": "4xx" };
  return (
    <div className="srv-host-block">
      <div className="srv-panel-head">
        <h3 className="srv-subtitle">En el tiempo</h3>
        <PeriodTabs value={period} onChange={setPeriod} idPrefix={`srv-proj-${host.id}`} />
      </div>
      {state.error && <ErrorState message={state.error} onRetry={state.reload} />}
      {!state.data && state.loading && <LoadingBlock rows={2} />}
      {state.data && (
        <div className="srv-charts">
          <ChartPanel title="CPU del proyecto" hint="Suma de sus servicios, en % del servidor">
            <LineChart label="CPU del proyecto" {...range} format={unitFormatter("percent")} series={toChartSeries(pick(series, ["project.cpu"]), () => "CPU")} />
          </ChartPanel>
          <ChartPanel title="Memoria del proyecto">
            <LineChart label="Memoria del proyecto" {...range} format={unitFormatter("bytes")} series={toChartSeries(pick(series, ["project.memory"]), () => "Memoria")} />
          </ChartPanel>
          {hasHttp && (
            <>
              <ChartPanel title="Peticiones por minuto">
                <LineChart
                  label="Peticiones"
                  {...range}
                  format={unitFormatter("count", true)}
                  series={toChartSeries(pick(series, ["http.requests", "http.5xx", "http.4xx"]), (s) => `${statusNames[s.metric]}${s.target ? ` (${s.target})` : ""}`)}
                />
              </ChartPanel>
              <ChartPanel title="Tiempo de respuesta" hint="Mediana y p95 (el 5 % más lento)">
                <LineChart
                  label="Tiempo de respuesta"
                  {...range}
                  format={unitFormatter("ms")}
                  series={toChartSeries(pick(series, ["http.p50", "http.p95"]), (s) => (s.metric === "http.p50" ? "Mediana" : "p95"))}
                  emptyText="Sin tiempos: agrega $request_time al log_format de nginx (ver guía del agente)."
                />
              </ChartPanel>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function HostBlock({ entry, org, project }: { entry: ProjectOnHost & { host: Host }; org: string; project: string }) {
  const u = entry.usage;
  const vhosts = Object.entries(entry.vhosts);
  const silent = entry.host.status === "silent";
  const [open, setOpen] = useState(!silent);
  const [tab, setTab] = useState("servicios");
  const down = entry.units.filter((x) => x.load !== "not-found" && x.active && !["active", "reloading", "activating"].includes(x.active)).length;
  return (
    <section className="panel" aria-labelledby={`srv-host-${entry.host.id}`}>
      <Collapsible open={open} onOpenChange={setOpen}>
        <div className="srv-panel-head">
          <h2 id={`srv-host-${entry.host.id}`} className="panel-title flex items-center gap-2">
            <CollapsibleTrigger className="group grid size-7 place-items-center rounded-md hover:bg-muted" aria-label={open ? "Ocultar detalle" : "Ver detalle"}>
              <Icon name="chevronRight" size={16} className="transition-transform group-data-[state=open]:rotate-90" />
            </CollapsibleTrigger>
            <Link to={`/${org}/servers/${entry.host.id}`}>{entry.host.name}</Link> <StatusBadge status={entry.host.status} />
          </h2>
          <span className="muted small">
            Actualizado <RelTime value={entry.lastSeen} />
          </span>
        </div>
        {!open && (
          <p className="muted small">
            {silent ? "Este servidor dejó de enviar datos. " : ""}
            CPU {formatPct(u.cpu, 1)} · memoria {formatBytes(u.memory)} · {formatNumber(u.requestsPerMin, 1)} peticiones/min
            {down ? ` · ${down} servicio${down === 1 ? "" : "s"} caído${down === 1 ? "" : "s"}` : ""}
          </p>
        )}
        <CollapsibleContent>
          <div className="srv-tiles">
            <Tile label="CPU ahora" value={formatPct(u.cpu, 1)} hint={`promedio 1 h: ${formatPct(u.cpuAvg, 1)} del servidor`} />
            <Tile label="Memoria" value={formatBytes(u.memory)} hint={entry.host.memTotal ? `de ${formatBytes(entry.host.memTotal, 0)} del servidor` : undefined} />
            <Tile label="Peticiones/min" value={formatNumber(u.requestsPerMin, 1)} hint="promedio de la última hora" />
            <Tile label="Errores 5xx" value={formatNumber(u.errors5xx)} hint="última hora" tone={u.errors5xx ? "bad" : ""} />
          </div>
          <Tabs value={tab} onValueChange={setTab} className="mt-4 gap-4">
            <TabsList aria-label={`Detalle en ${entry.host.name}`}>
              <TabsTrigger value="servicios">
                Servicios <span className="tab-count">{entry.units.length}</span>
              </TabsTrigger>
              <TabsTrigger value="tiempo">En el tiempo</TabsTrigger>
              {vhosts.length > 0 && <TabsTrigger value="web">Sitio web</TabsTrigger>}
              {(entry.paths.length > 0 || entry.databases.length > 0) && <TabsTrigger value="disco">Carpetas y bases</TabsTrigger>}
            </TabsList>
            <TabsContent value="servicios">
              <UnitsTable project={entry} />
            </TabsContent>
            <TabsContent value="tiempo">
              <ProjectCharts org={org} project={project} host={entry.host} />
            </TabsContent>
            {vhosts.length > 0 && (
              <TabsContent value="web">
                <p className="muted small">
                  Último minuto completo · tiempo de respuesta p95 de la última hora: <strong>{formatMs(u.p95)}</strong>
                </p>
                <div className="table-scroll">
                  <table className="data-table srv-table">
                    <thead>
                      <tr>
                        <th scope="col">Sitio</th>
                        <th scope="col" className="num">Peticiones</th>
                        <th scope="col" className="num">2xx</th>
                        <th scope="col" className="num">4xx</th>
                        <th scope="col" className="num"><Term k="5xx">5xx</Term></th>
                        <th scope="col" className="num">Mediana</th>
                        <th scope="col" className="num"><Term k="p95">p95</Term></th>
                      </tr>
                    </thead>
                    <tbody>
                      {vhosts.map(([name, v]) => (
                        <tr key={name}>
                          <td className="mono">{name}</td>
                          <td className="num">{formatNumber(v.requests)}</td>
                          <td className="num">{formatNumber(v.status["2xx"])}</td>
                          <td className="num">{formatNumber(v.status["4xx"])}</td>
                          <td className={`num${v.status["5xx"] ? " srv-text-bad" : ""}`}>{formatNumber(v.status["5xx"])}</td>
                          <td className="num">{formatMs(v.latency?.p50)}</td>
                          <td className="num">{formatMs(v.latency?.p95)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </TabsContent>
            )}
            {(entry.paths.length > 0 || entry.databases.length > 0) && (
              <TabsContent value="disco">
                <p className="muted small">
                  Disco del proyecto: <strong>{formatBytes(u.diskBytes)}</strong>
                  {entry.paths.length ? ` en ${entry.paths.length} carpeta(s)` : ""}
                </p>
                <div className="table-scroll">
                  <table className="data-table srv-table">
                    <thead>
                      <tr>
                        <th scope="col">Qué</th>
                        <th scope="col" className="num">Tamaño</th>
                        <th scope="col">Detalle</th>
                      </tr>
                    </thead>
                    <tbody>
                      {entry.paths.map((p) => (
                        <tr key={p.path}>
                          <td className="mono">{p.path}</td>
                          <td className="num">{formatBytes(p.bytes)}</td>
                          <td className="muted">
                            {p.error ? p.error : `${formatNumber(p.files)} archivos${p.partial ? " (conteo parcial: carpeta muy grande o sin permiso)" : ""}`}
                          </td>
                        </tr>
                      ))}
                      {entry.databases.map((d) => (
                        <tr key={d.name}>
                          <td className="mono">Base {d.name}</td>
                          <td className="num">{formatBytes(d.size)}</td>
                          <td className="muted">
                            {formatNumber(d.connections)} conexiones · {formatNumber(d.commitsPerSec, 1)} transacciones/s
                            {d.deadlocks ? ` · ${d.deadlocks} deadlocks` : ""}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </TabsContent>
            )}
          </Tabs>
        </CollapsibleContent>
      </Collapsible>
    </section>
  );
}

export function ProjectServerPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Servidor · ${project.name}`);
  const state = useAsync(() => serversApi.project(org.slug, project.slug), [org.slug, project.slug]);
  const { reload } = state;
  useEffect(() => {
    const t = setInterval(reload, 30_000);
    return () => clearInterval(t);
  }, [reload]);
  const hosts = state.data?.hosts ?? [];
  return (
    <div className="page page-wide srv-page">
      <PageHeader
        title="Servidor"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: project.name, to: `/${org.slug}/${project.slug}` }, { label: "Servidor" }]}
        description="Cuánto usa este proyecto de cada servidor donde corre. Abre un servidor para ver sus servicios, el tráfico web y el disco."
      />
      {state.error && !state.data && <ErrorState message={state.error} onRetry={reload} />}
      {!state.data && state.loading && <LoadingBlock rows={4} />}
      {state.data && <IncidentList incidents={state.data.incidents} org={org.slug} />}
      {state.data && hosts.length === 0 && (
        <AgentGuide project={{ slug: project.slug, name: project.name }} title="Este proyecto aún no envía métricas de servidor" />
      )}
      {hosts.map((entry) => (
        <HostBlock key={entry.host.id} entry={entry} org={org.slug} project={project.slug} />
      ))}
    </div>
  );
}
