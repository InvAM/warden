import { Link } from "react-router-dom";
import { isAdmin, type ProjectSummary } from "../api";
import { useOrg } from "../session";
import { PageHeader } from "../layout/AppShell";
import { Sparkline } from "../components/Charts";
import { EmptyState, ErrorState, PlatformIcon, RelTime } from "../components/ui";
import { Icon } from "../components/Icon";
import { formatCount } from "../lib/format";
import { platformInfo } from "../lib/platforms";
import { useDocumentTitle } from "../lib/hooks";
import { buttonVariants } from "../components/ui/button";
import { Kpi, KpiRow } from "../components/Kpi";

export function OrgProjectsPage() {
  const { org, role, projects } = useOrg();
  useDocumentTitle(org.name);
  const admin = isAdmin(role);
  const list = projects.data ?? [];
  const totals = list.reduce(
    (acc, p) => ({ unresolved: acc.unresolved + p.unresolvedCount, events: acc.events + p.events24h }),
    { unresolved: 0, events: 0 },
  );

  return (
    <div className="page">
      <PageHeader
        title="Proyectos"
        crumbs={[{ label: org.name }]}
        actions={
          admin && (
            <Link to={`/${org.slug}/projects/new`} className={buttonVariants({ variant: "default" })}>
              <Icon name="plus" size={16} /> Nuevo proyecto
            </Link>
          )
        }
      />
      {list.length > 0 && (
        <KpiRow>
          <Kpi label="Proyectos" value={list.length} />
          <Kpi label="Issues pendientes" value={formatCount(totals.unresolved)} tone={totals.unresolved > 0 ? "bad" : "good"} />
          <Kpi label="Eventos en 24 h" value={formatCount(totals.events)} />
          <Kpi label="Con actividad en 24 h" value={list.filter((p) => p.events24h > 0).length} hint="proyectos que recibieron eventos" />
        </KpiRow>
      )}

      {projects.error && !projects.data && <ErrorState message={projects.error} onRetry={projects.reload} />}

      {projects.loading && !projects.data && (
        <div className="project-grid" aria-busy="true">
          {Array.from({ length: 3 }, (_, i) => (
            <div key={i} className="project-card is-skeleton">
              <div className="skeleton" style={{ width: "50%" }} />
              <div className="skeleton" style={{ width: "30%" }} />
              <div className="skeleton skeleton-chart" />
            </div>
          ))}
        </div>
      )}

      {projects.data && list.length === 0 && (
        <EmptyState
          icon="folder"
          title="Aún no hay proyectos"
          action={
            admin ? (
              <Link to={`/${org.slug}/projects/new`} className={buttonVariants({ variant: "default" })}>
                <Icon name="plus" size={16} /> Crear el primer proyecto
              </Link>
            ) : undefined
          }
        >
          {admin
            ? "Crea un proyecto por aplicación o servicio. Te daremos un DSN para configurar el SDK de Sentry."
            : "Pide a un administrador de la organización que cree el primer proyecto."}
        </EmptyState>
      )}

      {list.length > 0 && (
        <ul className="project-grid">
          {list.map((p) => (
            <li key={p.id}>
              <ProjectCard orgSlug={org.slug} project={p} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ProjectCard({ orgSlug, project: p }: { orgSlug: string; project: ProjectSummary }) {
  const quiet = p.events24h === 0;
  return (
    <Link to={`/${orgSlug}/${p.slug}`} className="project-card">
      <div className="project-card-head">
        <PlatformIcon platform={p.platform} size={36} />
        <div className="project-card-title">
          <h2>{p.name}</h2>
          <span className="muted small">{platformInfo(p.platform).label}</span>
        </div>
      </div>
      <div className="project-card-stats">
        <div className={`stat${p.unresolvedCount > 0 ? " stat-hot" : ""}`}>
          <span className="stat-value">{formatCount(p.unresolvedCount)}</span>
          <span className="stat-label">pendientes</span>
        </div>
        <div className="stat">
          <span className="stat-value">{formatCount(p.events24h)}</span>
          <span className="stat-label">eventos 24 h</span>
        </div>
      </div>
      <div className="project-card-chart">
        <Sparkline data={p.series24h} width={280} height={44} className="sparkline-fluid" />
      </div>
      <div className="project-card-foot muted small">
        {quiet ? "Sin eventos en las últimas 24 horas" : "Últimas 24 horas"}
        <span className="project-card-created">
          Creado <RelTime value={p.createdAt} />
        </span>
      </div>
    </Link>
  );
}
