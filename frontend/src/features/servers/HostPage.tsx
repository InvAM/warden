// One server: current state, charts over time, mounts / devices / network tables and the projects running on it.
import { Term } from "../../components/Term";
import { SectionTabs } from "../../components/SectionTabs";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { PageHeader } from "../../layout/AppShell";
import { useOrg, useMe } from "../../session";
import { errorMessage } from "../../api";
import { ErrorState, KVTable, LoadingBlock, RelTime } from "../../components/ui";
import { useConfirm, useToast } from "../../components/feedback";
import { Icon } from "../../components/Icon";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { absoluteTime } from "../../lib/time";
import { serversApi, type HostDetail, type Incident, type Period, type ProjectOnHost, type SeriesData } from "./api";
import {
  ChartPanel,
  LineChart,
  Meter,
  PeriodTabs,
  StatusBadge,
  UnitState,
  formatBytes,
  formatMs,
  formatNumber,
  formatPct,
  formatRate,
  formatUptime,
  toChartSeries,
  unitFormatter,
} from "./shared";
import "./servers.css";
import { Button } from "../../components/ui/button";
import { DataCard, DataCardList } from "../../components/DataCard";

const HOST_METRICS = [
  "cpu.percent",
  "cpu.iowait",
  "cpu.steal",
  "mem.used_percent",
  "swap.used_percent",
  "load.1",
  "load.5",
  "load.15",
  "disk.used_percent",
  "diskio.read",
  "diskio.write",
  "net.rx",
  "net.tx",
];

/** The series of `metrics`, in that order (the first one gets the first color). */
export const pick = (series: SeriesData[], metrics: string[]) =>
  series.filter((s) => metrics.includes(s.metric)).sort((a, b) => metrics.indexOf(a.metric) - metrics.indexOf(b.metric));

export function IncidentList({ incidents, org }: { incidents: Incident[]; org: string }) {
  if (!incidents.length) return null;
  return (
    <section className="panel srv-incidents" aria-labelledby="srv-incidents-title">
      <h2 id="srv-incidents-title" className="panel-title">
        Alertas activas <span className="tab-count">{incidents.length}</span>
      </h2>
      <ul>
        {incidents.map((i) => (
          <li key={i.id} className={`srv-incident srv-incident-${i.severity}`}>
            <Icon name="alert" size={15} />
            <div>
              <strong>{i.title}</strong>
              <span className="muted small">
                {i.host.name}
                {i.project ? ` · ${i.project.name}` : ""}
                {" · desde "}
                <RelTime value={i.startedAt} />
                {i.lastValue !== null &&
                  i.kind !== "unit_down" &&
                  ` · ${i.kind === "silent" ? `${formatNumber(i.lastValue)} min` : formatPct(i.lastValue, 1)}`}
              </span>
            </div>
            <span className={`srv-sev srv-sev-${i.severity}`}>{i.severity === "critical" ? "Crítico" : "Advertencia"}</span>
          </li>
        ))}
      </ul>
      <p className="small mt-3">
        <Link className="link" to={`/${org}/servers/alerts`}>
          Configurar alertas
        </Link>
      </p>
    </section>
  );
}

function HostCharts({ org, hostId }: { org: string; hostId: number }) {
  const [period, setPeriod] = useState<Period>("24h");
  const state = useAsync(() => serversApi.series(org, hostId, HOST_METRICS, period), [org, hostId, period]);
  const series = state.data?.series ?? [];
  const start = state.data ? Date.parse(state.data.start) / 1000 : undefined;
  const end = state.data ? Date.parse(state.data.end) / 1000 : undefined;
  const range = { start, end };
  const cpuNames: Record<string, string> = { "cpu.percent": "Uso", "cpu.iowait": "Espera de disco", "cpu.steal": "Robada (steal)" };
  return (
    <section className="panel" aria-labelledby="srv-charts-title">
      <div className="srv-panel-head">
        <h2 id="srv-charts-title" className="panel-title">
          En el tiempo
        </h2>
        <PeriodTabs value={period} onChange={setPeriod} idPrefix="srv-host-period" />
      </div>
      {state.error && <ErrorState message={state.error} onRetry={state.reload} />}
      {!state.data && state.loading && <LoadingBlock rows={3} />}
      {state.data && (
        <div className="srv-charts">
          <ChartPanel title="CPU" hint="% de toda la capacidad del servidor">
            <LineChart
              label="CPU"
              max={100}
              {...range}
              format={unitFormatter("percent")}
              series={toChartSeries(pick(series, ["cpu.percent", "cpu.iowait", "cpu.steal"]), (s) => cpuNames[s.metric] ?? s.label)}
            />
          </ChartPanel>
          <ChartPanel title="Memoria" hint="% en uso (sin contar la caché que el sistema libera)">
            <LineChart
              label="Memoria"
              max={100}
              {...range}
              format={unitFormatter("percent")}
              series={toChartSeries(pick(series, ["mem.used_percent", "swap.used_percent"]), (s) =>
                s.metric === "mem.used_percent" ? "RAM" : "Swap",
              )}
            />
          </ChartPanel>
          <ChartPanel title="Carga" hint="Procesos esperando CPU; por encima del número de CPU hay cola">
            <LineChart
              label="Carga"
              {...range}
              format={unitFormatter("load")}
              series={toChartSeries(pick(series, ["load.1", "load.5", "load.15"]), (s) => s.label.replace(/^Carga \((.*)\)$/, "$1"))}
            />
          </ChartPanel>
          <ChartPanel title="Disco en uso" hint="% de cada disco montado">
            <LineChart
              label="Disco en uso"
              max={100}
              {...range}
              format={unitFormatter("percent")}
              series={toChartSeries(pick(series, ["disk.used_percent"]), (s) => s.target)}
            />
          </ChartPanel>
          <ChartPanel title="Lectura y escritura de disco">
            <LineChart
              label="Disco"
              {...range}
              format={unitFormatter("bytes_per_second")}
              series={toChartSeries(
                pick(series, ["diskio.read", "diskio.write"]),
                (s) => `${s.metric === "diskio.read" ? "Lectura" : "Escritura"} ${s.target}`,
              )}
            />
          </ChartPanel>
          <ChartPanel title="Red">
            <LineChart
              label="Red"
              {...range}
              format={unitFormatter("bytes_per_second")}
              series={toChartSeries(
                pick(series, ["net.rx", "net.tx"]),
                (s) => `${s.metric === "net.rx" ? "Recibido" : "Enviado"} ${s.target}`,
              )}
            />
          </ChartPanel>
        </div>
      )}
    </section>
  );
}

export function UnitsTable({ project }: { project: ProjectOnHost }) {
  if (!project.units.length) return <p className="muted small">Sin servicios systemd configurados para este proyecto.</p>;
  return (
    <>
      <DataCardList label="Servicios">
        {project.units.map((u) => (
          <DataCard
            key={u.name}
            title={<span className="mono">{u.name}</span>}
            aside={u.load === "not-found" ? <span className="muted">No existe</span> : <UnitState active={u.active} sub={u.sub} />}
            fields={[
              ["CPU", formatPct(u.cpu, 1)],
              ["Memoria", formatBytes(u.memory)],
              ["Reinicios", formatNumber(u.restarts)],
              ["En marcha desde", u.startedAt ? <RelTime value={new Date(u.startedAt * 1000).toISOString()} /> : "–"],
            ]}
          />
        ))}
      </DataCardList>
      <div className="table-scroll hidden sm:block">
        <table className="data-table srv-table">
          <thead>
            <tr>
              <th scope="col">Servicio</th>
              <th scope="col">Estado</th>
              <th scope="col" className="num">
                CPU
              </th>
              <th scope="col" className="num">
                Memoria
              </th>
              <th scope="col" className="num">
                Disco (lect./escr.)
              </th>
              <th scope="col" className="num">
                Procesos
              </th>
              <th scope="col" className="num">
                Reinicios
              </th>
              <th scope="col">En marcha desde</th>
            </tr>
          </thead>
          <tbody>
            {project.units.map((u) => (
              <tr key={u.name}>
                <td className="mono">{u.name}</td>
                <td>{u.load === "not-found" ? <span className="muted">No existe</span> : <UnitState active={u.active} sub={u.sub} />}</td>
                <td className="num">{formatPct(u.cpu, 1)}</td>
                <td className="num">{formatBytes(u.memory)}</td>
                <td className="num">
                  {formatRate(u.ioReadBps)} / {formatRate(u.ioWriteBps)}
                </td>
                <td className="num">{formatNumber(u.pids)}</td>
                <td className="num">{formatNumber(u.restarts)}</td>
                <td>{u.startedAt ? <RelTime value={new Date(u.startedAt * 1000).toISOString()} /> : "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function unitsDown(p: ProjectOnHost): number {
  return p.units.filter((u) => u.load !== "not-found" && u.active && !["active", "reloading", "activating"].includes(u.active)).length;
}

function UnitsState({ total, down }: { total: number; down: number }) {
  if (total === 0) return <span className="muted">–</span>;
  if (down)
    return (
      <span className="srv-text-bad">
        {down} de {total} caído{down === 1 ? "" : "s"}
      </span>
    );
  return (
    <span className="srv-text-ok">
      {total} activo{total === 1 ? "" : "s"}
    </span>
  );
}

function ProjectsOnHost({ detail, org }: { detail: HostDetail; org: string }) {
  if (!detail.projects.length) {
    return (
      <section className="panel" aria-labelledby="srv-projects-title">
        <h2 id="srv-projects-title" className="panel-title">
          Proyectos en este servidor
        </h2>
        <p className="muted small">Ningún proyecto que puedas ver envía métricas desde este servidor.</p>
      </section>
    );
  }
  return (
    <section className="panel" aria-labelledby="srv-projects-title">
      <h2 id="srv-projects-title" className="panel-title">
        Proyectos en este servidor
      </h2>
      <p className="muted small srv-panel-intro">
        Uso de cada proyecto en la última hora: CPU y memoria de sus servicios, y tráfico de su sitio web.
      </p>
      <DataCardList label="Proyectos en este servidor">
        {detail.projects.map((p) => {
          const down = unitsDown(p);
          return (
            <DataCard
              key={p.project.id}
              title={<Link to={`/${org}/${p.project.slug}/server`}>{p.project.name}</Link>}
              aside={<UnitsState total={p.units.length} down={down} />}
              fields={[
                ["CPU ahora", formatPct(p.usage.cpu, 1)],
                ["Memoria", formatBytes(p.usage.memory)],
                ["Peticiones/min", formatNumber(p.usage.requestsPerMin, 1)],
                ["Errores 5xx", <span className={p.usage.errors5xx ? "srv-text-bad" : undefined}>{formatNumber(p.usage.errors5xx)}</span>],
                ["p95", formatMs(p.usage.p95)],
                ["Disco", formatBytes(p.usage.diskBytes)],
              ]}
            />
          );
        })}
      </DataCardList>
      <div className="table-scroll hidden sm:block">
        <table className="data-table srv-table">
          <thead>
            <tr>
              <th scope="col">Proyecto</th>
              <th scope="col" className="num">
                CPU ahora
              </th>
              <th scope="col" className="num">
                CPU promedio
              </th>
              <th scope="col" className="num">
                Memoria
              </th>
              <th scope="col" className="num">
                Peticiones/min
              </th>
              <th scope="col" className="num">
                <Term k="5xx">Errores 5xx</Term>
              </th>
              <th scope="col" className="num">
                <Term k="p95">p95</Term>
              </th>
              <th scope="col" className="num">
                Disco
              </th>
              <th scope="col">Servicios</th>
            </tr>
          </thead>
          <tbody>
            {detail.projects.map((p) => {
              const down = unitsDown(p);
              return (
                <tr key={p.project.id}>
                  <td>
                    <Link to={`/${org}/${p.project.slug}/server`}>{p.project.name}</Link>
                  </td>
                  <td className="num">{formatPct(p.usage.cpu, 1)}</td>
                  <td className="num">{formatPct(p.usage.cpuAvg, 1)}</td>
                  <td className="num">{formatBytes(p.usage.memory)}</td>
                  <td className="num">{formatNumber(p.usage.requestsPerMin, 1)}</td>
                  <td className={`num${p.usage.errors5xx ? " srv-text-bad" : ""}`}>{formatNumber(p.usage.errors5xx)}</td>
                  <td className="num">{formatMs(p.usage.p95)}</td>
                  <td className="num">{formatBytes(p.usage.diskBytes)}</td>
                  <td>
                    <UnitsState total={p.units.length} down={down} />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function DeviceTables({ detail }: { detail: HostDetail }) {
  const current = detail.host.current;
  const mounts = current.mounts ?? [];
  const disks = current.disks ?? [];
  const net = current.net ?? [];
  return (
    <section className="panel" aria-labelledby="srv-devices-title">
      <h2 id="srv-devices-title" className="panel-title">
        Discos y red (ahora)
      </h2>
      <h3 className="srv-subtitle">Discos montados</h3>
      {mounts.length ? (
        <div className="table-scroll">
          <table className="data-table srv-table">
            <thead>
              <tr>
                <th scope="col">Montaje</th>
                <th scope="col">Tipo</th>
                <th scope="col" className="num">
                  Usado
                </th>
                <th scope="col" className="num">
                  Libre
                </th>
                <th scope="col" className="num">
                  Total
                </th>
                <th scope="col">Uso</th>
                <th scope="col" className="num">
                  Inodos
                </th>
              </tr>
            </thead>
            <tbody>
              {mounts.map((m) => (
                <tr key={m.mount}>
                  <td className="mono">{m.mount}</td>
                  <td className="muted">{m.fstype}</td>
                  <td className="num">{formatBytes(m.used)}</td>
                  <td className="num">{formatBytes(m.free)}</td>
                  <td className="num">{formatBytes(m.total)}</td>
                  <td className="srv-meter-cell">
                    <Meter label={`Uso de ${m.mount}`} value={m.usedPercent} crit={85} />
                  </td>
                  <td className="num">{formatPct(m.inodesUsedPercent, 1)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted small">Sin datos de discos.</p>
      )}
      <h3 className="srv-subtitle">Dispositivos</h3>
      {disks.length ? (
        <div className="table-scroll">
          <table className="data-table srv-table">
            <thead>
              <tr>
                <th scope="col">Dispositivo</th>
                <th scope="col" className="num">
                  Lectura
                </th>
                <th scope="col" className="num">
                  Escritura
                </th>
                <th scope="col" className="num">
                  Ocupado
                </th>
              </tr>
            </thead>
            <tbody>
              {disks.map((d) => (
                <tr key={d.device}>
                  <td className="mono">{d.device}</td>
                  <td className="num">{formatRate(d.readBps)}</td>
                  <td className="num">{formatRate(d.writeBps)}</td>
                  <td className="num">{formatPct(d.util, 1)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted small">Sin datos de dispositivos.</p>
      )}
      <h3 className="srv-subtitle">Red</h3>
      {net.length ? (
        <div className="table-scroll">
          <table className="data-table srv-table">
            <thead>
              <tr>
                <th scope="col">Interfaz</th>
                <th scope="col" className="num">
                  Recibido
                </th>
                <th scope="col" className="num">
                  Enviado
                </th>
                <th scope="col" className="num">
                  Errores
                </th>
                <th scope="col" className="num">
                  Descartes
                </th>
              </tr>
            </thead>
            <tbody>
              {net.map((n) => (
                <tr key={n.iface}>
                  <td className="mono">{n.iface}</td>
                  <td className="num">{formatRate(n.rxBps)}</td>
                  <td className="num">{formatRate(n.txBps)}</td>
                  <td className={`num${n.errors ? " srv-text-bad" : ""}`}>{formatNumber(n.errors)}</td>
                  <td className="num">{formatNumber(n.drops)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted small">Sin datos de red.</p>
      )}
    </section>
  );
}

export function HostPage() {
  // Removing a server deletes its metrics: reserved to Pattern admins.
  const platformAdmin = useMe().user.platformRole === "admin";
  const { org } = useOrg();
  const { hostId = "" } = useParams();
  const navigate = useNavigate();
  const confirm = useConfirm();
  const toast = useToast();
  const state = useAsync(() => serversApi.host(org.slug, hostId), [org.slug, hostId]);
  const { reload } = state;
  useEffect(() => {
    const t = setInterval(reload, 30_000);
    return () => clearInterval(t);
  }, [reload]);
  const detail = state.data;
  useDocumentTitle(detail ? `${detail.host.name} · Servidores` : "Servidor");

  if (state.error && !detail)
    return (
      <div className="page page-wide">
        <ErrorState message={state.error} onRetry={reload} />
      </div>
    );
  if (!detail)
    return (
      <div className="page page-wide">
        <LoadingBlock rows={6} />
      </div>
    );
  const host = detail.host;
  const current = host.current;
  const memory = current.memory;

  const remove = async () => {
    const ok = await confirm({
      title: `Quitar «${host.name}»`,
      body: (
        <>
          Se borran sus métricas y alertas. Si su agente sigue enviando datos, el servidor vuelve a aparecer.{" "}
          <strong>Las métricas borradas no se recuperan.</strong>
        </>
      ),
      confirmLabel: "Quitar servidor",
      danger: true,
      requireText: host.name,
    });
    if (!ok) return;
    try {
      await serversApi.deleteHost(org.slug, host.id);
      toast.success("Servidor quitado");
      navigate(`/${org.slug}/servers`);
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <div className="page page-wide srv-page">
      <PageHeader
        title={
          <span className="title-with-icon">
            {host.name} <StatusBadge status={host.status} />
          </span>
        }
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: "Servidores", to: `/${org.slug}/servers` }, { label: host.name }]}
        actions={
          platformAdmin && (
            <Button type="button" variant="ghost" onClick={remove}>
              <Icon name="trash" size={16} /> Quitar
            </Button>
          )
        }
      >
        <p className="page-sub">
          {[host.os, host.cpuCount ? `${host.cpuCount} CPU` : null, host.memTotal ? `${formatBytes(host.memTotal, 0)} de RAM` : null]
            .filter(Boolean)
            .join(" · ")}
          {" · actualizado "}
          <RelTime value={host.lastSeen} />
        </p>
      </PageHeader>

      <section className="srv-now" aria-label="Ahora">
        <div className="srv-now-meters">
          <Meter
            label="CPU"
            value={host.cpu}
            hint={
              current.cpu
                ? `aplicaciones ${formatPct(current.cpu.user)} · sistema ${formatPct(current.cpu.system)} · espera de disco ${formatPct(current.cpu.iowait, 1)}`
                : undefined
            }
          />
          <Meter
            label="Memoria"
            value={host.memory}
            warn={80}
            hint={memory ? `${formatBytes(memory.used)} de ${formatBytes(memory.total)} · swap ${formatBytes(memory.swapUsed)}` : undefined}
          />
          <Meter
            label={host.disk ? `Disco más lleno (${host.disk.mount})` : "Disco"}
            value={host.disk?.usedPercent}
            crit={85}
            hint={host.disk?.free !== undefined && host.disk?.free !== null ? `${formatBytes(host.disk.free)} libres` : undefined}
          />
        </div>
        <dl className="srv-facts">
          <div>
            <dt>Carga (1 / 5 / 15 min)</dt>
            <dd>{current.load ? current.load.map((v) => formatNumber(v, 2)).join(" / ") : "–"}</dd>
          </div>
          <div>
            <dt>Encendido hace</dt>
            <dd>{formatUptime(host.uptime)}</dd>
          </div>
          <div>
            <dt>Procesos</dt>
            <dd>{formatNumber(current.processes?.total)}</dd>
          </div>
          <div>
            <dt>Archivos abiertos</dt>
            <dd>{formatNumber(current.fds?.used)}</dd>
          </div>
        </dl>
      </section>

      <IncidentList incidents={detail.incidents} org={org.slug} />
      <SectionTabs
        label="Detalle del servidor"
        tabs={[
          { id: "graficos", label: "En el tiempo", icon: "chart", content: <HostCharts org={org.slug} hostId={host.id} /> },
          { id: "proyectos", label: "Proyectos", icon: "box", content: <ProjectsOnHost detail={detail} org={org.slug} /> },
          { id: "discos", label: "Discos y red", icon: "database", content: <DeviceTables detail={detail} /> },
          {
            id: "datos",
            label: "Datos del servidor",
            icon: "info",
            content: (
              <section className="panel" aria-labelledby="srv-info-title">
                <h2 id="srv-info-title" className="panel-title">
                  Datos del servidor
                </h2>
                <KVTable
                  rows={[
                    ["Nombre en el servidor", host.hostname || "–"],
                    ["Sistema", host.os || "–"],
                    ["Kernel", host.kernel || "–"],
                    ["Versión del agente", host.agentVersion || "–"],
                    ["Arrancó", host.bootTime ? absoluteTime(host.bootTime) : "–"],
                    ["Visto por primera vez", absoluteTime(host.firstSeen)],
                    ...Object.entries(host.labels).map(([k, v]) => [`Etiqueta ${k}`, v] as [string, string]),
                  ]}
                />
              </section>
            ),
          },
        ]}
      />
    </div>
  );
}
