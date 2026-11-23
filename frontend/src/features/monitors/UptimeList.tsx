import { Kpi, KpiRow } from "../../components/Kpi";
import { Term } from "../../components/Term";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { isAdmin } from "../../api";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { EmptyState, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { LoadSwap, staggerStyle } from "../../components/motion";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { monitorsApi, type UptimeMonitor } from "./api";
import { ResponseSparkline, StatusBars, UptimeBadge, formatMs, formatPercent, uptimeBarsFromHourly, uptimeGist, uptimeLabel } from "./components";
import "./monitors.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Input } from "../../components/ui/input";

function pctTone(v: number | null): string {
  if (v === null) return "";
  if (v >= 99.9) return "is-good";
  if (v >= 99) return "is-warn";
  return "is-bad";
}

export function UptimeListPage() {
  const { org, role } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Uptime · ${project.name}`);
  const state = useAsync(() => monitorsApi.uptimes(org.slug, project.slug), [org.slug, project.slug]);
  const { reload } = state;
  useEffect(() => {
    const t = setInterval(reload, 30_000);
    return () => clearInterval(t);
  }, [reload]);
  const admin = isAdmin(role);
  const base = `/${org.slug}/${project.slug}/uptime`;
  const all = state.data ?? [];
  const down = all.filter((m) => m.status === "down").length;
  const nothingYet = !!state.data && all.length === 0;

  return (
    <div className="page page-wide mon-page">
      <PageHeader
        title="Uptime"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Uptime" },
        ]}
        actions={
          // Always in the header, also while the list is empty (the empty state offers a quicker start too).
          admin && (
            <Link className={buttonVariants({ variant: "default" })} to={`${base}/new`}>
              <Icon name="plus" size={16} /> Nuevo monitor
            </Link>
          )
        }
      >
        <p className="page-sub">
          <Term k="uptime">Uptime</Term>: comprobamos tus URLs cada pocos minutos y avisamos cuando dejan de responder como esperas.
        </p>
      </PageHeader>

      {state.error && !state.data && <ErrorState message={state.error} onRetry={reload} />}

      {nothingYet ? (
        <UptimeEmptyState admin={admin} newHref={`${base}/new`} />
      ) : (
        <LoadSwap loading={state.loading && !state.data && !state.error} skeleton={<LoadingBlock rows={5} label="Cargando monitores…" />}>
          {all.length > 0 && (
            <KpiRow>
              <Kpi label="Monitores" value={all.length} />
              <Kpi label="Caídos ahora" value={down} tone={down > 0 ? "bad" : "good"} hint={down === 0 ? "Todo operativo" : undefined} />
              <Kpi label="Pausados" value={all.filter((m) => m.status === "paused").length} />
            </KpiRow>
          )}
          {all.length > 0 && (
            <section className="panel mon-list mon-list-uptime" aria-label="Monitores de uptime">
              <div className="mon-list-head" aria-hidden="true">
                <span>Monitor</span>
                <span>Estado</span>
                <span>24 h</span>
                <span>7 días</span>
                <span>30 días</span>
                <span>Últimas 24 h</span>
              </div>
              <ul>
                {all.map((m, i) => (
                  <UptimeRow key={m.id} monitor={m} to={`${base}/${m.id}`} index={i} />
                ))}
              </ul>
            </section>
          )}
        </LoadSwap>
      )}
    </div>
  );
}

function UptimeRow({ monitor: m, to, index }: { monitor: UptimeMonitor; to: string; index: number }) {
  const bars = uptimeBarsFromHourly(m);
  const gist = uptimeGist(bars);
  const label = `Últimas 24 horas: ${uptimeLabel(bars, ["hora", "horas"])}`;
  return (
    <li className={`mon-row stagger-item mon-row-${m.status}`} style={staggerStyle(index)}>
      <div className="mon-row-main">
        <Link to={to} className="mon-row-title">
          {m.name}
        </Link>
        <span className="muted small mon-row-sub">
          <span className="mono">
            {m.method !== "GET" && `${m.method} `}
            {m.url}
          </span>
          {m.environment && <span className="mon-flag">{m.environment}</span>}
          {m.sslDaysLeft !== null && m.sslDaysLeft <= m.sslWarningDays && <span className="mon-flag is-warn">certificado: {m.sslDaysLeft} días</span>}
        </span>
      </div>
      <div>
        <UptimeBadge status={m.status} />
        <div className="muted small">
          {m.openIncident ? (
            <>
              caído <RelTime value={m.openIncident.startedAt} />
            </>
          ) : (
            <RelTime value={m.lastCheckedAt} />
          )}
        </div>
      </div>
      {(["24h", "7d", "30d"] as const).map((w) => (
        <div key={w} className={`mon-pct ${pctTone(m.uptime[w])}`} data-label={w === "24h" ? "24 h" : w === "7d" ? "7 días" : "30 días"}>
          {formatPercent(m.uptime[w])}
        </div>
      ))}
      <div className="mon-uptime-cell">
        <StatusBars
          bars={bars}
          compact
          label={label}
          caption={
            gist.ok + gist.bad + gist.partial === 0 ? (
              <span>Aún sin comprobaciones</span>
            ) : (
              <>
                <span className={gist.bad || gist.partial ? "mon-cap-bad" : "mon-cap-ok"}>
                  {gist.ok}/{gist.ok + gist.bad + gist.partial} h operativas
                </span>
                <span className="mon-cap-spark">
                  <ResponseSparkline data={m.series24h} width={56} height={14} /> {formatMs(m.avgResponseMs24h)}
                </span>
              </>
            )
          }
        />
      </div>
    </li>
  );
}

/** No monitors yet: start from the URL right here; everything else has sensible defaults. */
function UptimeEmptyState({ admin, newHref }: { admin: boolean; newHref: string }) {
  const navigate = useNavigate();
  const [url, setUrl] = useState("https://");
  const start = (e: FormEvent) => {
    e.preventDefault();
    const v = url.trim();
    navigate(v && v !== "https://" ? `${newHref}?url=${encodeURIComponent(v)}` : newHref);
  };
  return (
    <EmptyState
      icon="pulse"
      beam
      title="Entérate antes que tus usuarios cuando algo se cae"
      steps={[
        <>
          <strong>Pega la URL de salud</strong> de tu servicio, por ejemplo <code>https://api.tu-dominio.com/health</code>.
        </>,
        <>
          <strong>Elige cada cuánto la revisamos</strong> (cada 5 minutos por defecto) y qué respuesta esperas.
        </>,
        <>
          <strong>Te avisamos</strong> por correo a todo el equipo (o a quien elijas), Slack o webhook si deja de responder, y antes de que
          venza el certificado.
        </>,
      ]}
      action={
        admin ? (
          <form className="mon-quickstart" onSubmit={start}>
            <label htmlFor="mon-quick-url" className="sr-only">
              URL a vigilar
            </label>
            <Input
              id="mon-quick-url"
              className="font-mono"
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://api.tu-dominio.com/health"
              spellCheck={false}
            />
            <Button type="submit">
              Empezar a vigilar <Icon name="arrowRight" size={15} />
            </Button>
          </form>
        ) : (
          <p className="muted small">Pide a un administrador del proyecto que cree el primer monitor.</p>
        )
      }
    >
      No hace falta instalar nada: comprobamos tu URL desde fuera, como lo haría un usuario.
    </EmptyState>
  );
}
