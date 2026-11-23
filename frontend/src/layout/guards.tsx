import { useEffect, useState } from "react";
import { Link, Navigate, Outlet, useLocation, useNavigate, useParams } from "react-router-dom";
import { ApiError, api, type Project } from "../api";
import { OrgContext, ProjectContext, rememberOrg, useSession } from "../session";
import { useAsync, useDocumentTitle } from "../lib/hooks";
import { LogoMark } from "../components/Logo";
import { ErrorState, LoadingBlock, Spinner } from "../components/ui";
import { AppShell } from "./AppShell";
import { Button, buttonVariants } from "../components/ui/button";

export function Splash({ label = "Cargando Warden…" }: { label?: string }) {
  return (
    <div className="splash" role="status" aria-live="polite">
      <div className="splash-mark">
        <LogoMark size={56} />
      </div>
      <Spinner size={18} />
      <span className="sr-only">{label}</span>
    </div>
  );
}

export function RequireAuth() {
  const { status, me, error, retry } = useSession();
  const location = useLocation();
  if (status === "loading") return <Splash />;
  if (status === "error") {
    return (
      <div className="center-page">
        <ErrorState title="No pudimos conectar con Warden" message={error ?? ""} onRetry={retry} />
      </div>
    );
  }
  if (!me) {
    const next = location.pathname + location.search;
    return <Navigate to={next && next !== "/" ? `/login?next=${encodeURIComponent(next)}` : "/login"} replace />;
  }
  return <Outlet />;
}

/** R4: a 404 that names itself in the tab title and always offers a way back. */
export function NotFoundPanel({ title, body, home }: { title: string; body: string; home?: { to: string; label: string } }) {
  const navigate = useNavigate();
  useDocumentTitle(title);
  // React Router keeps its position in the history state: offer "Volver atrás" only when there is somewhere to go.
  const canGoBack = typeof window !== "undefined" && ((window.history.state as { idx?: number } | null)?.idx ?? 0) > 0;
  return (
    <div className="notfound">
      <div className="notfound-beam" aria-hidden="true" />
      <p className="notfound-code">404</p>
      <h1>{title}</h1>
      <p className="muted">{body}</p>
      <div className="notfound-actions">
        {canGoBack && (
          <Button type="button" onClick={() => navigate(-1)}>
            Volver atrás
          </Button>
        )}
        <Link className={buttonVariants({ variant: canGoBack ? "outline" : "default" })} to={home?.to ?? "/"}>
          {home?.label ?? "Ir al inicio"}
        </Link>
      </div>
    </div>
  );
}

/** R4: `/:org/:project/issues` (no id) lands on the project's issue list. Keeps the query string. */
export function ToIssueList() {
  const { search } = useLocation();
  return <Navigate to={{ pathname: "..", search }} relative="path" replace />;
}

/** The org-level 404: offers the way back to the org's projects. */
export function OrgNotFound() {
  const { org = "" } = useParams();
  return (
    <NotFoundPanel
      title="Página no encontrada"
      body="La dirección no corresponde a ninguna sección de Warden."
      home={{ to: `/${org}`, label: "Ir a los proyectos" }}
    />
  );
}

export function OrgLayout() {
  const { org: slug = "" } = useParams();
  const { me, refresh } = useSession();
  const org = me?.organizations.find((o) => o.slug === slug);
  const [refreshed, setRefreshed] = useState(false);

  // The org may have just been created/joined: refresh the session once.
  useEffect(() => {
    if (!org && !refreshed) {
      setRefreshed(true);
      refresh().catch(() => undefined);
    }
  }, [org, refreshed, refresh]);

  useEffect(() => {
    if (org) rememberOrg(org.slug);
  }, [org]);

  const projects = useAsync(() => (org ? api.projects(org.slug) : Promise.resolve([])), [org?.slug]);

  if (!org) {
    if (!refreshed) return <Splash />;
    if (me?.user.platformRole === "manager") {
      // A platform manager is data-blind: organizations exist for them only in the administration panel.
      return (
        <div className="center-page">
          <NotFoundPanel
            title="Sin acceso a los datos"
            body="Tu cuenta es de administración de la plataforma: gestiona organizaciones, personas y proyectos, pero no ve issues, logs ni otros datos de los proyectos."
            home={{ to: "/admin", label: "Ir a Administración" }}
          />
        </div>
      );
    }
    return (
      <div className="center-page">
        <NotFoundPanel
          title="Organización no encontrada"
          body="No existe o no eres miembro. Pide a un administrador que te invite."
        />
      </div>
    );
  }

  return (
    <OrgContext.Provider value={{ org, role: org.role, projects }}>
      <AppShell>
        <Outlet />
      </AppShell>
    </OrgContext.Provider>
  );
}

export function ProjectLayout() {
  const { org = "", project: slug = "" } = useParams();
  const [project, setProject] = useState<Project | null>(null);
  const [error, setError] = useState<{ status: number; message: string } | null>(null);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    setProject((p) => (p && p.slug === slug ? p : null));
    api.project(org, slug).then(
      (p) => !cancelled && setProject(p),
      (err: unknown) => {
        if (cancelled) return;
        setError({
          status: err instanceof ApiError ? err.status : 0,
          message: err instanceof Error ? err.message : "Error",
        });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [org, slug, tick]);

  if (error) {
    if (error.status === 404) {
      return (
        <NotFoundPanel
          title="Proyecto no encontrado"
          body="Puede que lo hayan eliminado o renombrado."
          home={{ to: `/${org}`, label: "Ir a los proyectos" }}
        />
      );
    }
    return (
      <div className="page">
        <ErrorState message={error.message} onRetry={() => setTick((t) => t + 1)} />
      </div>
    );
  }
  if (!project) {
    return (
      <div className="page">
        <LoadingBlock rows={6} />
      </div>
    );
  }
  return (
    <ProjectContext.Provider value={{ project, setProject, reload: () => setTick((t) => t + 1) }}>
      <Outlet />
    </ProjectContext.Provider>
  );
}
