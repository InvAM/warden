import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { SectionTabs } from "../components/SectionTabs";
import { Link, useNavigate } from "react-router-dom";
import { api, errorMessage, isAdmin, type Key, type Platform, type ProjectUpdate } from "../api";
import { useOrg, useProject, useMe, useSession } from "../session";
import { PageHeader } from "../layout/AppShell";
import { DsnCopyButton, SetupGuideView } from "../components/SetupGuide";
import { ErrorState, Field, LoadingBlock, PlatformIcon, RelTime, Spinner } from "../components/ui";
import { Icon } from "../components/Icon";
import { useConfirm, useToast } from "../components/feedback";
import { LiveSummary, SaveBar, SummaryTerm, useUnsavedChanges } from "../components/forms";
import { LoadSwap } from "../components/motion";
import { PLATFORMS, platformInfo } from "../lib/platforms";
import { useAsync, useDocumentTitle } from "../lib/hooks";
import { InboundFiltersSection } from "../features/alerting";
import { ProjectTeamsSection } from "../features/access/ProjectTeamsSection";
import { TransferProjectDialog } from "../features/access/TransferProjectDialog";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { NativeSelect } from "../components/ui/native-select";

export function ProjectSettingsPage() {
  const { org, role } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Configuración · ${project.name}`);
  const admin = isAdmin(role);
  // InboundFiltersSection reports its own unsaved edits; the page keeps the single navigation guard.
  const [filtersDirty, setFiltersDirty] = useState(false);
  const general = useGeneralDraft(admin, filtersDirty);

  return (
    <div className="page settings-page">
      <PageHeader
        title="Configuración del proyecto"
        description="Nombre, claves para conectar tu app, instrucciones de instalación, filtros y quién tiene acceso."
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Configuración" },
        ]}
      >
        {!admin && (
          <p className="callout callout-sm">
            <Icon name="shield" size={14} /> Tienes acceso de lectura. Sólo administradores y propietarios pueden cambiar esta
            configuración.
          </p>
        )}
        <HeaderDsn dsn={project.dsn} keysHref="#claves" />
      </PageHeader>
      <SectionTabs
        label="Secciones de la configuración"
        tabs={[
          {
            id: "general",
            label: "General",
            icon: "settings",
            aliases: ["peligro"],
            content: (
              <>
                <GeneralSection admin={admin} draft={general} />
                {admin && <DangerSection />}
              </>
            ),
          },
          { id: "claves", label: "Claves y DSN", icon: "key", content: <KeysSection admin={admin} /> },
          {
            id: "instalacion",
            label: "Instalación",
            icon: "terminal",
            content: (
              <SettingsCard
                id="instalacion"
                title="Instalación"
                description="Instrucciones para conectar el SDK con la primera clave activa."
              >
                <SetupGuideView platform={project.platform} dsn={project.dsn} switchable />
              </SettingsCard>
            ),
          },
          { id: "filtros", label: "Filtros de entrada", icon: "filter", content: <InboundFiltersSection admin={admin} onDirtyChange={setFiltersDirty} /> },
          { id: "equipos", label: "Acceso", icon: "users", content: <ProjectTeamsSection admin={admin} /> },
        ]}
      />
      {/* Page-level, so the edits of General survive a tab switch and can be saved from any tab. */}
      {admin && (
        <SaveBar
          dirty={general.dirty}
          onSave={() => void general.save()}
          busy={general.busy}
          canSave={general.canSave}
          error={general.error}
          saveLabel="Guardar cambios"
          onDiscard={general.reset}
        />
      )}
    </div>
  );
}

/** A10: the DSN is what people come here for: first thing on the page, one click to copy. */
function HeaderDsn({ dsn, keysHref }: { dsn: string | null; keysHref: string }) {
  if (!dsn) {
    return (
      <p className="header-dsn is-missing">
        <Icon name="key" size={15} /> Este proyecto no tiene claves activas.{" "}
        <Link className="link" to={{ hash: keysHref }}>
          Crea o activa una
        </Link>{" "}
        para obtener un DSN.
      </p>
    );
  }
  return (
    <div className="header-dsn">
      <span className="header-dsn-label">DSN</span>
      <code className="header-dsn-value" title={dsn}>
        {dsn}
      </code>
      <DsnCopyButton text={dsn} />
    </div>
  );
}

type GeneralDraft = ReturnType<typeof useGeneralDraft>;

/** The General form's state, kept by the page: SectionTabs unmounts hidden tabs, which would drop the edits. */
function useGeneralDraft(admin: boolean, otherDirty = false) {
  const { org, projects } = useOrg();
  const { project, setProject } = useProject();
  const navigate = useNavigate();
  const toast = useToast();
  const [name, setName] = useState(project.name);
  const [platform, setPlatform] = useState<Platform>(project.platform);
  // Empty input = server default.
  const [rateLimit, setRateLimit] = useState(project.rateLimitPerMinute?.toString() ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [touched, setTouched] = useState<{ name?: boolean; rate?: boolean }>({});
  const rateLimitValue = rateLimit.trim() === "" ? null : Number(rateLimit);
  const rateLimitValid = rateLimitValue === null || (Number.isInteger(rateLimitValue) && rateLimitValue >= 0);
  // An invalid number still counts as a change (so Descartar is offered), but Guardar stays disabled.
  const dirty =
    admin &&
    (name.trim() !== project.name || platform !== project.platform || !rateLimitValid || rateLimitValue !== project.rateLimitPerMinute);
  const canSave = !!name.trim() && rateLimitValid;
  const { release } = useUnsavedChanges(dirty || otherDirty, { what: "la configuración del proyecto" });

  const reset = () => {
    setName(project.name);
    setPlatform(project.platform);
    setRateLimit(project.rateLimitPerMinute?.toString() ?? "");
    setTouched({});
    setError(null);
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(reset, [project.name, project.platform, project.rateLimitPerMinute]);

  const save = async () => {
    if (!dirty || !canSave || busy) return;
    setBusy(true);
    setError(null);
    try {
      const body: ProjectUpdate = {};
      if (name.trim() !== project.name) body.name = name.trim();
      if (platform !== project.platform) body.platform = platform;
      if (rateLimitValue !== project.rateLimitPerMinute) body.rateLimitPerMinute = rateLimitValue;
      const updated = await api.updateProject(org.slug, project.slug, body);
      release();
      setProject(updated);
      projects.reload();
      toast.success("Cambios guardados");
      if (updated.slug !== project.slug) navigate(`/${org.slug}/${updated.slug}/settings`, { replace: true });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return {
    name,
    setName,
    platform,
    setPlatform,
    rateLimit,
    setRateLimit,
    rateLimitValue,
    rateLimitValid,
    touched,
    setTouched,
    busy,
    error,
    dirty,
    canSave,
    reset,
    save,
  };
}

export function SettingsCard({
  id,
  title,
  description,
  children,
  tone,
}: {
  id: string;
  title: string;
  description?: ReactNode;
  children: ReactNode;
  tone?: "danger";
}) {
  return (
    <section id={id} className={`settings-card${tone === "danger" ? " is-danger" : ""}`} aria-labelledby={`${id}-title`}>
      <header>
        <h2 id={`${id}-title`}>{title}</h2>
        {description && <p className="muted">{description}</p>}
      </header>
      {children}
    </section>
  );
}

function GeneralSection({ admin, draft: d }: { admin: boolean; draft: GeneralDraft }) {
  const { project } = useProject();
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void d.save();
  };
  const effectiveLimit = d.rateLimitValue ?? project.defaultRateLimitPerMinute;
  const nameError = d.touched.name && !d.name.trim() ? "El proyecto necesita un nombre." : null;
  const rateError = d.touched.rate && !d.rateLimitValid ? "Usa un número entero: 0 o más." : null;

  return (
    <SettingsCard id="general" title="General">
      <form id="project-general-form" onSubmit={onSubmit} className="form-grid general-form">
        <Field
          label="Nombre"
          htmlFor="p-name"
          hint={
            <>
              Identificador: <code>{project.slug}</code>
            </>
          }
        >
          <Input
            id="p-name"
            value={d.name}
            onChange={(e) => d.setName(e.target.value)}
            onBlur={() => d.setTouched((t) => ({ ...t, name: true }))}
            disabled={!admin}
            required
            maxLength={80}
            aria-invalid={nameError ? true : undefined}
            aria-describedby={nameError ? "p-name-err" : undefined}
          />
          {nameError && (
            <p className="field-error" id="p-name-err">
              <Icon name="alert" size={14} /> {nameError}
            </p>
          )}
        </Field>
        <Field label="Plataforma" htmlFor="p-platform" hint="Define qué instrucciones de instalación mostramos.">
          <div className="flex items-center gap-2.5">
            <PlatformIcon platform={d.platform} size={22} />
            <NativeSelect id="p-platform" value={d.platform} onChange={(e) => d.setPlatform(e.target.value as Platform)} disabled={!admin}>
              {PLATFORMS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </NativeSelect>
          </div>
        </Field>
        <Field
          label="Límite de eventos por minuto"
          htmlFor="p-rate"
          hint={
            <>
              Vacío = valor del servidor ({project.defaultRateLimitPerMinute || "sin límite"}). <code>0</code> = sin límite.
            </>
          }
        >
          <Input
            id="p-rate"
            type="number"
            min={0}
            step={1}
            inputMode="numeric"
            placeholder={String(project.defaultRateLimitPerMinute)}
            value={d.rateLimit}
            onChange={(e) => d.setRateLimit(e.target.value)}
            onBlur={() => d.setTouched((t) => ({ ...t, rate: true }))}
            disabled={!admin}
            aria-invalid={rateError ? true : undefined}
            aria-describedby={rateError ? "p-rate-err" : undefined}
          />
          {rateError && (
            <p className="field-error" id="p-rate-err">
              <Icon name="alert" size={14} /> {rateError}
            </p>
          )}
        </Field>
        <LiveSummary title="Así queda" className="general-summary">
          <p>
            <SummaryTerm value={d.name.trim() || project.name} /> es un proyecto{" "}
            <SummaryTerm value={d.platform}>{platformInfo(d.platform).label}</SummaryTerm>.{" "}
            {!d.rateLimitValid ? (
              <>El límite de eventos todavía no es un número válido.</>
            ) : effectiveLimit === 0 ? (
              <>
                Acepta <SummaryTerm value="unlimited">todos los eventos</SummaryTerm>, sin límite por minuto.
              </>
            ) : (
              <>
                Acepta hasta <SummaryTerm value={effectiveLimit}>{effectiveLimit.toLocaleString("es")} eventos por minuto</SummaryTerm>
                {d.rateLimitValue === null ? " (valor del servidor)" : ""}; lo que pase de ahí se descarta y el SDK espera antes de
                reintentar.
              </>
            )}
          </p>
        </LiveSummary>
        {/* Saving lives in the page's SaveBar (shown only while there are changes; Ctrl/⌘+S). */}
        <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
      </form>
    </SettingsCard>
  );
}

function KeysSection({ admin }: { admin: boolean }) {
  const { org } = useOrg();
  const { project, reload: reloadProject } = useProject();
  const toast = useToast();
  const confirm = useConfirm();
  const keys = useAsync(() => api.keys(org.slug, project.slug), [org.slug, project.slug]);
  const [label, setLabel] = useState("");
  const [adding, setAdding] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);

  const add = async (e: FormEvent) => {
    e.preventDefault();
    if (!label.trim()) return;
    setAdding(true);
    try {
      const k = await api.createKey(org.slug, project.slug, label.trim());
      keys.setData((prev) => [...(prev ?? []), k]);
      setLabel("");
      reloadProject();
      toast.success(`Clave "${k.label}" creada`);
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setAdding(false);
    }
  };

  const toggle = async (k: Key) => {
    if (k.active) {
      const ok = await confirm({
        title: `¿Desactivar "${k.label}"?`,
        body: "Las aplicaciones que usan este DSN dejarán de enviar eventos (recibirán 401) hasta que la vuelvas a activar.",
        confirmLabel: "Desactivar clave",
        danger: true,
      });
      if (!ok) return;
    }
    setBusyId(k.id);
    try {
      const updated = await api.updateKey(org.slug, project.slug, k.id, { active: !k.active });
      keys.setData((prev) => (prev ?? []).map((x) => (x.id === k.id ? updated : x)));
      reloadProject();
      toast.success(updated.active ? "Clave activada" : "Clave desactivada");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  };

  const remove = async (k: Key) => {
    const ok = await confirm({
      title: `¿Eliminar "${k.label}"?`,
      body: (
        <>
          Los eventos enviados con este DSN serán rechazados para siempre.{" "}
          {k.active && (
            <>
              Si sólo quieres pausarla, usa <strong>Desactivar</strong>.{" "}
            </>
          )}
          <strong>No se puede deshacer.</strong>
        </>
      ),
      confirmLabel: "Eliminar clave",
      danger: true,
      requireText: k.label,
    });
    if (!ok) return;
    setBusyId(k.id);
    try {
      await api.deleteKey(org.slug, project.slug, k.id);
      keys.setData((prev) => (prev ?? []).filter((x) => x.id !== k.id));
      reloadProject();
      toast.success("Clave eliminada");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  };

  const [editing, setEditing] = useState<{ id: number; label: string } | null>(null);
  const saveRename = async (e: FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    const k = keys.data?.find((x) => x.id === editing.id);
    if (!k || !editing.label.trim() || editing.label.trim() === k.label) {
      setEditing(null);
      return;
    }
    setBusyId(k.id);
    try {
      const updated = await api.updateKey(org.slug, project.slug, k.id, { label: editing.label.trim() });
      keys.setData((prev) => (prev ?? []).map((x) => (x.id === k.id ? updated : x)));
      setEditing(null);
      toast.success("Clave renombrada");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <SettingsCard
      id="claves"
      title="Claves y DSN"
      description="Cada clave genera un DSN. Usa una por aplicación o entorno para poder revocarlas por separado."
    >
      {keys.error && !keys.data && <ErrorState message={keys.error} onRetry={keys.reload} />}
      <LoadSwap loading={!keys.data && !keys.error} skeleton={<LoadingBlock rows={3} />}>
      {keys.data && keys.data.length === 0 && (
        <p className="muted">Este proyecto no tiene claves. {admin ? "Crea una para obtener un DSN." : ""}</p>
      )}
      {keys.data && keys.data.length > 0 && (
        <ul className="key-list">
          {keys.data.map((k) => (
            <li key={k.id} className={`key-item${k.active ? "" : " is-inactive"}`}>
              <div className="key-head">
                <div className="key-title">
                  <Icon name="key" size={16} />
                  {editing?.id === k.id ? (
                    <form className="key-rename" onSubmit={saveRename}>
                      <label htmlFor={`rename-${k.id}`} className="sr-only">
                        Nombre de la clave
                      </label>
                      <Input
                        id={`rename-${k.id}`}
                        className="h-8 px-2 text-[13px]"
                        value={editing.label}
                        autoFocus
                        maxLength={64}
                        onChange={(e) => setEditing({ id: k.id, label: e.target.value })}
                        onKeyDown={(e) => e.key === "Escape" && setEditing(null)}
                      />
                      <Button type="submit" size="sm">
                        Guardar
                      </Button>
                      <Button type="button" variant="ghost" size="sm" onClick={() => setEditing(null)}>
                        Cancelar
                      </Button>
                    </form>
                  ) : (
                    <strong>{k.label}</strong>
                  )}
                  <span className={`status-dot ${k.active ? "is-on" : "is-off"}`}>{k.active ? "Activa" : "Desactivada"}</span>
                </div>
                <span className="muted small">
                  Creada <RelTime value={k.createdAt} />
                </span>
              </div>
              <div className="key-dsn">
                <code>{k.dsn}</code>
                <DsnCopyButton text={k.dsn} variant={k.active ? "outline" : "ghost"} />
              </div>
              <div className="key-foot">
                <span className="muted small">
                  Clave pública <code>{k.publicKey}</code>
                </span>
                {admin && (
                  <div className="key-actions">
                    {busyId === k.id && <Spinner size={14} />}
                    <Button
                      type="button"
                      variant="ghost" size="sm"
                      onClick={() => setEditing({ id: k.id, label: k.label })}
                      disabled={busyId === k.id}
                    >
                      Renombrar
                    </Button>
                    <Button type="button" variant="ghost" size="sm" onClick={() => toggle(k)} disabled={busyId === k.id}>
                      <Icon name={k.active ? "eyeOff" : "check"} size={14} /> {k.active ? "Desactivar" : "Activar"}
                    </Button>
                    {/* A10: the irreversible action sits apart from the reversible ones. */}
                    <span className="key-actions-sep" aria-hidden="true" />
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="text-destructive hover:bg-danger-soft hover:text-destructive"
                      onClick={() => remove(k)}
                      disabled={busyId === k.id}
                      aria-label={`Eliminar la clave ${k.label}`}
                    >
                      <Icon name="trash" size={14} /> Eliminar
                    </Button>
                  </div>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      </LoadSwap>
      {admin && (
        <form className="inline-form" onSubmit={add}>
          <label htmlFor="key-label" className="sr-only">
            Nombre de la nueva clave
          </label>
          <Input
            id="key-label"
            
            placeholder="Nombre de la clave, p. ej. Producción"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            maxLength={64}
          />
          <Button type="submit" variant="outline" disabled={adding || !label.trim()}>
            {adding ? <Spinner size={14} /> : <Icon name="plus" size={16} />} Crear clave
          </Button>
        </form>
      )}
    </SettingsCard>
  );
}

function DangerSection() {
  const { org, projects } = useOrg();
  const { project } = useProject();
  const navigate = useNavigate();
  const confirm = useConfirm();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [moving, setMoving] = useState(false);
  const [movedTo, setMovedTo] = useState<string | null>(null);
  const { refresh } = useSession();
  const platformAdmin = useMe().user.platformRole === "admin";

  const onDelete = async () => {
    const ok = await confirm({
      title: `¿Eliminar el proyecto ${project.name}?`,
      body: (
        <>
          Se borrarán todos sus issues, eventos, claves y alertas. Las aplicaciones que usan su DSN empezarán a recibir errores 404.{" "}
          <strong>No se puede deshacer.</strong>
        </>
      ),
      confirmLabel: "Eliminar proyecto",
      danger: true,
      requireText: project.slug,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await api.deleteProject(org.slug, project.slug);
      projects.reload();
      toast.success(`Proyecto ${project.name} eliminado`);
      navigate(`/${org.slug}`, { replace: true });
    } catch (err) {
      toast.error(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <SettingsCard id="peligro" title="Zona de peligro" tone="danger">
      {/* Only a Pattern admin can move a project between organizations: clients never see this row. */}
      {platformAdmin && (
        <div className="danger-row">
          <div>
            <strong>Transferir a otra organización</strong>
            <p className="muted small">
              Se lleva todos sus datos y conserva su DSN. Antes de confirmar verás qué se mueve y qué se desvincula (equipos, personas,
              integraciones).
            </p>
          </div>
          <Button type="button" variant="outline" onClick={() => setMoving(true)}>
            <Icon name="arrowRightLeft" size={15} /> Transferir…
          </Button>
          <TransferProjectDialog
            open={moving}
            onOpenChange={(open) => {
              setMoving(open);
              // After a transfer this page no longer exists here: follow the project to its new organization.
              if (!open && movedTo) navigate(movedTo, { replace: true });
            }}
            org={org.slug}
            project={project}
            onDone={(result) => {
              setMovedTo(`/${result.to.slug}/${result.project.slug}/settings`);
              void refresh();
            }}
          />
        </div>
      )}
      <div className="danger-row">
        <div>
          <strong>Eliminar este proyecto</strong>
          <p className="muted small">
            {platformInfo(project.platform).label} · {project.slug}
            {!platformAdmin && " · Solo Pattern (administrador de la plataforma) puede eliminarlo, para que los datos sigan siendo verificables."}
          </p>
        </div>
        <Button type="button" variant="destructive" onClick={onDelete} disabled={busy || !platformAdmin}>
          {busy ? <Spinner size={14} /> : <Icon name="trash" size={15} />} Eliminar proyecto
        </Button>
      </div>
    </SettingsCard>
  );
}
