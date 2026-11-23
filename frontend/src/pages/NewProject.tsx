import { useMemo, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, errorMessage, isAdmin, type Platform, type Project } from "../api";
import { useOrg } from "../session";
import { PageHeader } from "../layout/AppShell";
import { FirstEventWatcher, SetupGuideView } from "../components/SetupGuide";
import { PlatformIcon, Spinner } from "../components/ui";
import { Icon } from "../components/Icon";
import { CreateBar, LiveSummary, SummaryTerm, useUnsavedChanges } from "../components/forms";
import { useToast } from "../components/feedback";
import { PLATFORMS, PLATFORM_GROUPS, platformInfo } from "../lib/platforms";
import { slugify } from "../lib/format";
import { useDocumentTitle } from "../lib/hooks";
import { prefersReducedMotion } from "../lib/motion";
import { Button, buttonVariants } from "../components/ui/button";
import { Input } from "../components/ui/input";

const SUFFIX: Record<string, string> = { browser: "web", server: "api", mobile: "app", other: "app" };

/** A9: a name that reads well and is free in this org: "django-api", "react-web-2"... */
function suggestName(platform: Platform, taken: Set<string>): string {
  const info = platformInfo(platform);
  const base = slugify(`${platform === "other" ? "mi" : info.label.split(/[\s.]/)[0]}-${SUFFIX[info.group] ?? "app"}`);
  if (!taken.has(base)) return base;
  for (let i = 2; i < 100; i++) if (!taken.has(`${base}-${i}`)) return `${base}-${i}`;
  return base;
}

export function NewProjectPage() {
  useDocumentTitle("Nuevo proyecto");
  const { org, role, projects } = useOrg();
  const toast = useToast();
  const [platform, setPlatform] = useState<Platform | null>(null);
  const [name, setName] = useState("");
  const [nameTouched, setNameTouched] = useState(false);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<Project | null>(null);
  const admin = isAdmin(role);
  const step2Ref = useRef<HTMLFieldSetElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const taken = useMemo(() => new Set((projects.data ?? []).map((p) => p.slug)), [projects.data]);
  const { release } = useUnsavedChanges(!created && nameTouched && !!name.trim(), { what: "el proyecto nuevo" });

  const visible = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return q ? PLATFORMS.filter((p) => p.label.toLowerCase().includes(q) || p.id.includes(q)) : PLATFORMS;
  }, [filter]);

  const pick = (p: Platform) => {
    const firstPick = platform === null;
    setPlatform(p);
    if (!nameTouched) setName(suggestName(p, taken));
    if (firstPick) {
      // Step 2 unfolds: bring it into view and put the caret in the (pre-filled, selected) name.
      requestAnimationFrame(() => {
        step2Ref.current?.scrollIntoView({ block: "center", behavior: prefersReducedMotion() ? "auto" : "smooth" });
        window.setTimeout(
          () => {
            nameRef.current?.focus({ preventScroll: true });
            nameRef.current?.select();
          },
          prefersReducedMotion() ? 0 : 260,
        );
      });
    }
  };

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!platform || !name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const p = await api.createProject(org.slug, name.trim(), platform);
      release();
      setCreated(p);
      projects.reload();
      toast.success(`Proyecto ${p.name} creado`);
      window.scrollTo({ top: 0 });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const crumbs = [{ label: org.name, to: `/${org.slug}` }, { label: "Nuevo proyecto" }];

  if (created) {
    return (
      <div className="page page-narrow">
        <PageHeader
          title={
            <span className="title-with-icon">
              <PlatformIcon platform={created.platform} size={32} /> {created.name}
            </span>
          }
          crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: created.name }]}
          actions={
            <Link to={`/${org.slug}/${created.slug}`} className={buttonVariants({ variant: "outline" })}>
              Ir a los issues <Icon name="chevronRight" size={16} />
            </Link>
          }
        >
          <p className="page-sub">
            Proyecto creado. Configura el SDK con este DSN y los errores aparecerán en Warden en cuanto ocurran.
          </p>
        </PageHeader>
        <FirstEventWatcher org={org.slug} project={created.slug} onArrive={() => projects.reload()} />
        <section className="panel">
          <SetupGuideView platform={created.platform} dsn={created.dsn} />
        </section>
        <p className="muted small next-steps">
          Después puedes{" "}
          <Link className="link" to={`/${org.slug}/${created.slug}/settings#alertas`}>
            configurar las alertas por correo o Slack
          </Link>
          .
        </p>
      </div>
    );
  }

  if (!admin) {
    return (
      <div className="page page-narrow">
        <PageHeader title="Nuevo proyecto" crumbs={crumbs} />
        <div className="callout">
          Sólo los administradores y propietarios de <strong>{org.name}</strong> pueden crear proyectos.
        </div>
      </div>
    );
  }

  const slug = slugify(name);
  const prefix = (slug || "proyecto").toUpperCase();
  const clash = !!slug && taken.has(slug);
  const missing = !platform ? "elige una plataforma" : !name.trim() ? "ponle un nombre" : clash ? "elige un nombre libre" : null;

  return (
    <div className="page page-narrow">
      <PageHeader title="Nuevo proyecto" crumbs={crumbs}>
        <p className="page-sub">Elige la plataforma de tu aplicación y ponle un nombre. Te mostraremos cómo conectar el SDK.</p>
      </PageHeader>

      <form id="new-project-form" onSubmit={onSubmit} className="new-project">
        <fieldset className="panel">
          <legend className="panel-title">
            <span className="step-n" aria-hidden="true">
              1
            </span>{" "}
            Plataforma
          </legend>
          <div className="platform-filter">
            <Icon name="search" size={16} />
            <label htmlFor="platform-filter" className="sr-only">
              Buscar plataforma
            </label>
            <Input
              id="platform-filter"
              className="h-[34px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0"
              placeholder="Buscar: django, react, go…"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </div>
          {PLATFORM_GROUPS.map((g) => {
            const items = visible.filter((p) => p.group === g.id);
            if (!items.length) return null;
            return (
              <div key={g.id} className="platform-group" role="radiogroup" aria-label={g.label}>
                <h3 className="platform-group-title">{g.label}</h3>
                <div className="platform-grid">
                  {items.map((p) => (
                    <label key={p.id} className={`platform-option${platform === p.id ? " is-selected" : ""}`}>
                      <input
                        type="radio"
                        name="platform"
                        value={p.id}
                        checked={platform === p.id}
                        onChange={() => pick(p.id)}
                        className="sr-only"
                      />
                      <PlatformIcon platform={p.id} size={36} />
                      <span>{p.label}</span>
                    </label>
                  ))}
                </div>
              </div>
            );
          })}
          {visible.length === 0 && (
            <p className="muted small">
              Ninguna plataforma coincide. Usa <strong>Otra plataforma</strong>: cualquier SDK de Sentry funciona.
            </p>
          )}
        </fieldset>

        <fieldset className={`panel step-reveal${platform ? " is-open" : ""}`} ref={step2Ref} disabled={!platform}>
          <legend className="panel-title">
            <span className="step-n" aria-hidden="true">
              2
            </span>{" "}
            Nombre
          </legend>
          {!platform ? (
            <p className="field-hint step-wait">Elige una plataforma arriba y te sugerimos un nombre.</p>
          ) : (
            <div className="step-body">
              <div className="field">
                <label className="field-label" htmlFor="project-name">
                  Nombre del proyecto
                </label>
                <Input
                  ref={nameRef}
                  id="project-name"
                  value={name}
                  onChange={(e) => {
                    setName(e.target.value);
                    setNameTouched(true);
                  }}
                  required
                  maxLength={80}
                  aria-invalid={clash ? true : undefined}
                  aria-describedby="project-name-hint"
                />
                <p className="field-hint" id="project-name-hint">
                  {clash ? (
                    <span className="text-warn">Ya existe un proyecto con ese identificador en {org.name}: elige otro nombre.</span>
                  ) : nameTouched ? (
                    "Puedes cambiarlo después en la configuración del proyecto."
                  ) : (
                    "Te sugerimos uno según la plataforma. Escribe encima para cambiarlo."
                  )}
                </p>
              </div>
              <LiveSummary title="Vamos a crear">
                <p>
                  Un proyecto <SummaryTerm value={platform}>{platformInfo(platform).label}</SummaryTerm> llamado{" "}
                  <SummaryTerm value={name.trim()}>{name.trim() || "…"}</SummaryTerm> en <strong>{org.name}</strong>. Sus issues se verán
                  como <SummaryTerm value={prefix}>{prefix}-1</SummaryTerm>, <span className="muted">{prefix}-2…</span>
                </p>
              </LiveSummary>
              {error && (
                <p className="form-error" role="alert">
                  {error}
                </p>
              )}
              <div className="form-actions create-actions-wide">
                <Link to={`/${org.slug}`} className={buttonVariants({ variant: "ghost" })}>
                  Cancelar
                </Link>
                <Button type="submit" disabled={busy || !!missing}>
                  {busy && <Spinner size={14} />} Crear proyecto
                </Button>
              </div>
            </div>
          )}
        </fieldset>
      </form>
      <CreateBar
        formId="new-project-form"
        label="Crear proyecto"
        busy={busy}
        canSubmit={!missing}
        ready={!missing}
        message={missing ? `Falta: ${missing}` : "Listo para crear"}
        cancelTo={`/${org.slug}`}
        error={error}
      />
    </div>
  );
}
