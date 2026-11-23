import { Term } from "../../components/Term";
import { SectionTabs } from "../../components/SectionTabs";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { canSeeAdminPages, errorMessage } from "../../api";
import { useOrg } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { CopyButton, ErrorState, Field, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useConfirm, useToast } from "../../components/feedback";
import { LoadSwap } from "../../components/motion";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { absoluteTime } from "../../lib/time";
import { SettingsCard } from "../../pages/ProjectSettings";
import { accessApi, type Security, type SsoInput } from "./api";
import { OrgSettingsNav } from "./OrgSettingsNav";
import { AccessPolicyCard, PlatformNote } from "./platform";
import { AdminOnlyState } from "./shared";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import { NativeSelect } from "../../components/ui/native-select";
import { Switch } from "../../components/ui/switch";
import { Label } from "../../components/ui/label";
import { CheckboxInput } from "../../components/ui/checkbox";

export function SecurityPage() {
  const { org, role } = useOrg();
  useDocumentTitle(`Seguridad · ${org.name}`);
  const allowed = canSeeAdminPages(role, org.platform);
  const security = useAsync(() => (allowed ? accessApi.security(org.slug) : Promise.resolve(null)), [org.slug, allowed]);

  return (
    <div className="page page-narrow">
      <PageHeader
        title="Seguridad"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: "Organización", to: `/${org.slug}/settings` }, { label: "Seguridad" }]}
        description={
          <>
            Quién ve qué proyecto, cómo se entra (<Term k="sso">SSO</Term>) y el alta automática de usuarios desde tu directorio (SCIM).
          </>
        }
      />
      <OrgSettingsNav />
      <PlatformNote />
      {!allowed ? (
        <AdminOnlyState what="la configuración de seguridad" />
      ) : security.error && !security.data ? (
        <ErrorState message={security.error} onRetry={security.reload} />
      ) : (
        <LoadSwap loading={!security.data} skeleton={<LoadingBlock rows={8} />}>
          {security.data && (
            <SectionTabs
              nested
              label="Secciones de seguridad"
              tabs={[
                {
                  id: "acceso",
                  label: "Acceso a proyectos",
                  icon: "lock",
                  content: <AccessCard security={security.data} onChange={(s) => security.setData(s)} />,
                },
                { id: "dominios", label: "Dominios y Pattern", icon: "building", content: <AccessPolicyCard /> },
                {
                  id: "sso",
                  label: "Inicio de sesión (SSO)",
                  icon: "key",
                  content: <SsoCard security={security.data} onChange={(s) => security.setData(s)} />,
                },
                { id: "scim", label: "Alta automática (SCIM)", icon: "users", content: <ScimCard security={security.data} reload={security.reload} /> },
              ]}
            />
          )}
        </LoadSwap>
      )}
    </div>
  );
}

function AccessCard({ security, onChange }: { security: Security; onChange: (s: Security) => void }) {
  const { org, projects } = useOrg();
  const toast = useToast();
  const confirm = useConfirm();
  const [busy, setBusy] = useState(false);

  const toggle = async (open: boolean) => {
    if (!open) {
      const ok = await confirm({
        title: "¿Restringir el acceso por equipos?",
        body: "Los miembros dejarán de ver los proyectos que no estén asignados a alguno de sus equipos. Administradores y propietarios siguen viendo todo.",
        confirmLabel: "Restringir acceso",
      });
      if (!ok) return;
    }
    setBusy(true);
    try {
      onChange(await accessApi.setOpenMembership(org.slug, open));
      projects.reload();
      toast.success(open ? "Todos los miembros ven todos los proyectos" : "Acceso restringido por equipos");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <SettingsCard id="acceso" title="Acceso a proyectos">
      <div className="access-toggle-row">
        <div>
          <strong>Acceso abierto</strong>
          <p className="muted small">
            Activado: cada miembro ve todos los proyectos. Desactivado: los miembros sólo ven los proyectos de sus equipos.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Switch id="open-membership" checked={security.openMembership} disabled={busy} onCheckedChange={(v) => toggle(v)} />
          <Label htmlFor="open-membership">{security.openMembership ? "Abierto" : "Por equipos"}</Label>
        </div>
      </div>
    </SettingsCard>
  );
}

function CopyRow({ label, value, hint }: { label: string; value: string; hint?: ReactNode }) {
  return (
    <div className="access-copy-row">
      <span className="access-copy-label">{label}</span>
      <code className="access-copy-value">{value}</code>
      <CopyButton text={value} compact label={`Copiar ${label}`} />
      {hint && <span className="field-hint access-copy-hint">{hint}</span>}
    </div>
  );
}

// ---------------------------------------------------------------- R3: SAML in three guided steps

type SourceMode = "url" | "xml" | "manual";
type StepState = "done" | "current" | "pending";

const STEP_TITLES = ["Copia los datos de Warden en tu IdP", "Dale a Warden los datos de tu IdP", "Activa y prueba el inicio de sesión"];
const copiedKey = (org: string) => `warden:sso-sp-copied:${org}`;

function readCopied(org: string): boolean {
  try {
    return localStorage.getItem(copiedKey(org)) === "1";
  } catch {
    return false;
  }
}

function isHttpsUrl(value: string): boolean {
  try {
    return new URL(value).protocol === "https:";
  } catch {
    return false;
  }
}

/**
 * Client-side check of the IdP source before anything is sent. With `enabled: false` the API accepts an empty or
 * broken IdP and would store an incomplete config (or wipe a complete one), so say what is wrong here instead.
 */
function sourceProblem(mode: SourceMode, form: SsoForm): string | null {
  if (mode === "url") {
    const url = form.idpMetadataUrl.trim();
    if (!url) return "Escribe la URL de metadatos del IdP.";
    if (!isHttpsUrl(url)) return "La URL de metadatos debe empezar con https:// (p. ej. https://idp.example.com/…/metadata).";
    return null;
  }
  if (mode === "xml") {
    const xml = form.idpMetadataXml.trim();
    if (!xml) return "Pega los metadatos XML del IdP.";
    if (!xml.startsWith("<") || !/EntityDescriptor/.test(xml)) {
      return "Eso no parece un XML de metadatos SAML: debe incluir un <EntityDescriptor>. Descárgalo de tu IdP y pégalo completo.";
    }
    if (!/X509Certificate/.test(xml)) return "El XML no trae el certificado de firma (<X509Certificate>). Descarga los metadatos completos del IdP.";
    return null;
  }
  if (!form.idpEntityId.trim() || !form.idpSsoUrl.trim() || !form.idpCertificate.trim()) {
    return "Completa el Entity ID, la URL de SSO y el certificado del IdP.";
  }
  if (!isHttpsUrl(form.idpSsoUrl.trim())) return "La URL de SSO del IdP debe empezar con https://.";
  const cert = form.idpCertificate.trim();
  if (!/BEGIN CERTIFICATE/.test(cert) && !/^[A-Za-z0-9+/=\s]{200,}$/.test(cert)) {
    return "El certificado debe estar en formato PEM (-----BEGIN CERTIFICATE----- …).";
  }
  return null;
}

/**
 * One step of the SAML stepper. The header is a disclosure button (aria-expanded); the body stays mounted while
 * closed so the form keeps its values. The rail segment under the marker lights up when the step is done.
 */
function SsoStep({
  n,
  state,
  open,
  onToggle,
  summary,
  headRef,
  children,
}: {
  n: number;
  state: StepState;
  open: boolean;
  onToggle: () => void;
  summary: ReactNode;
  headRef?: (el: HTMLButtonElement | null) => void;
  children: ReactNode;
}) {
  const id = `sso-step-${n}`;
  const stateLabel = state === "done" ? "Completado" : state === "current" ? "Siguiente paso" : "Pendiente";
  return (
    <li className={`sso-step is-${state}${open ? " is-open" : ""}`}>
      <span className="sso-step-rail" aria-hidden="true">
        <span className="sso-step-rail-fill" />
      </span>
      <span className="sso-step-marker" aria-hidden="true">
        {state === "done" ? <Icon name="check" size={14} /> : n}
      </span>
      <h3 className="sso-step-title">
        <button
          ref={headRef}
          type="button"
          id={`${id}-head`}
          className="sso-step-head"
          aria-expanded={open}
          aria-controls={`${id}-body`}
          onClick={onToggle}
        >
          <span className="sso-step-name">
            <span className="sr-only">Paso {n}: </span>
            {STEP_TITLES[n - 1]}
          </span>
          <span className={`sso-step-state is-${state}`}>{stateLabel}</span>
          <Icon name="chevronDown" size={16} className="sso-step-chevron" />
        </button>
      </h3>
      {!open && summary && <p className="sso-step-summary muted small">{summary}</p>}
      <div id={`${id}-body`} className="sso-step-body" role="region" aria-labelledby={`${id}-head`} hidden={!open}>
        {children}
      </div>
    </li>
  );
}

function SsoCard({ security, onChange }: { security: Security; onChange: (s: Security) => void }) {
  const { org } = useOrg();
  const toast = useToast();
  const confirm = useConfirm();
  const sso = security.sso;
  const canEdit = security.canManageIdentity;
  const initialMode: SourceMode = sso?.idpMetadataUrl ? "url" : sso?.configured ? "manual" : "url";
  const [mode, setMode] = useState<SourceMode>(initialMode);
  const [form, setForm] = useState(() => toForm(security));
  const [busy, setBusy] = useState<0 | 2 | 3>(0);
  const [error, setError] = useState<{ step: number; message: string } | null>(null);
  const [copied, setCopied] = useState(() => readCopied(org.slug));
  useEffect(() => {
    setForm(toForm(security));
    // The pasted XML is not stored, so after a save the "Pegar XML" box would be empty and the next save (step 3)
    // would send no IdP data at all. Switch to the mode that shows what is stored: its URL or the parsed fields.
    const saved = security.sso;
    if (saved?.configured) setMode((m) => (m === "xml" ? (saved.idpMetadataUrl ? "url" : "manual") : m));
  }, [security]);

  // Progress comes from the saved config: 1 is done once Warden's data was copied (or SSO exists at all),
  // 2 once the IdP data is stored, 3 once SSO is active.
  const done = [copied || !!sso, !!sso?.configured, !!sso?.configured && !!sso?.enabled];
  const current = done.findIndex((d) => !d); // -1 = all done
  const doneCount = done.filter(Boolean).length;
  const stateOf = (i: number): StepState => (done[i] ? "done" : i === current ? "current" : "pending");

  const [open, setOpen] = useState<Set<number>>(() => new Set(current >= 0 ? [current] : []));
  const heads = useRef<(HTMLButtonElement | null)[]>([]);
  const lastCurrent = useRef(current);
  // The next step reveals (and takes focus) as soon as the previous one completes. Going back (SSO deleted)
  // reopens the step that is pending again.
  useEffect(() => {
    const prev = lastCurrent.current;
    lastCurrent.current = current;
    if (prev === current) return;
    if (current === -1) {
      // Just activated: keep step 3 open, its "Prueba el inicio de sesión" is ready now.
      setOpen(new Set([2]));
      return;
    }
    setOpen(new Set([current]));
    window.setTimeout(() => heads.current[current]?.focus(), 0);
  }, [current]);
  const toggle = (i: number) =>
    setOpen((o) => {
      const next = new Set(o);
      if (next.has(i)) next.delete(i);
      else next.add(i);
      return next;
    });

  const markCopied = () => {
    try {
      localStorage.setItem(copiedKey(org.slug), "1");
    } catch {
      /* private mode: the step still completes for this visit */
    }
    setCopied(true);
  };

  const set = <K extends keyof SsoForm>(key: K, value: SsoForm[K]) => setForm((f) => ({ ...f, [key]: value }));

  const save = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const submitter = (e.nativeEvent as SubmitEvent).submitter as HTMLElement | null;
    const step: 2 | 3 = submitter?.dataset.step === "3" ? 3 : 2;
    setError(null);
    // "Pegar XML" with an empty box but a stored config (e.g. step 3 after a reload): re-send what is stored
    // instead of nothing, so activating SSO never wipes the IdP data.
    const effective: SourceMode =
      mode === "xml" && !form.idpMetadataXml.trim() && sso?.configured ? (sso.idpMetadataUrl ? "url" : "manual") : mode;
    const problem = sourceProblem(effective, form);
    if (problem) {
      setError({ step: 2, message: problem });
      setOpen((o) => new Set(o).add(1));
      return;
    }
    setBusy(step);
    const body: SsoInput = {
      // Step 2 only stores the IdP data; switching SSO on (and requiring it) happens in step 3.
      enabled: step === 3 ? form.enabled : (sso?.enabled ?? false),
      requireSso: step === 3 ? form.requireSso : (sso?.requireSso ?? false),
      attributeEmail: form.attributeEmail.trim(),
      attributeName: form.attributeName.trim(),
      defaultRole: form.defaultRole,
    };
    if (effective === "url") body.idpMetadataUrl = form.idpMetadataUrl.trim();
    if (effective === "xml") body.idpMetadataXml = form.idpMetadataXml.trim();
    if (effective === "manual") {
      body.idpEntityId = form.idpEntityId.trim();
      body.idpSsoUrl = form.idpSsoUrl.trim();
      body.idpCertificate = form.idpCertificate.trim();
    }
    try {
      const saved = await accessApi.saveSso(org.slug, body);
      onChange(saved);
      if (!saved.sso?.configured) {
        // Stored, but not usable: never report that as "guardado".
        setError({ step: 2, message: "Se guardó, pero faltan datos del IdP (Entity ID, URL de SSO o certificado). Revisa el origen y vuelve a guardar." });
        setOpen((o) => new Set(o).add(1));
      } else if (step === 3) {
        toast.success(body.enabled ? "SSO activo. Pruébalo en una ventana privada." : "SSO guardado, todavía desactivado");
      } else {
        toast.success("Datos del IdP guardados. Falta activarlo (paso 3).");
      }
    } catch (err) {
      setError({ step, message: errorMessage(err) });
    } finally {
      setBusy(0);
    }
  };

  const remove = async () => {
    const ok = await confirm({
      title: "¿Eliminar la configuración de SSO?",
      body: "Nadie podrá entrar con el proveedor de identidad hasta que se configure de nuevo. Las cuentas existentes no se borran.",
      confirmLabel: "Eliminar SSO",
      danger: true,
    });
    if (!ok) return;
    setBusy(3);
    try {
      await accessApi.deleteSso(org.slug);
      onChange({ ...security, sso: null });
      toast.success("SSO eliminado");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(0);
    }
  };

  const status = !sso ? "Sin configurar" : sso.enabled ? "Activo" : sso.configured ? "Configurado, desactivado" : "Incompleto";
  const errorFor = (step: number) =>
    error?.step === step ? (
      <p className="form-error" role="alert">
        {error.message}
      </p>
    ) : null;

  return (
    <SettingsCard
      id="sso"
      title="Inicio de sesión único (SAML 2.0)"
      description="Conecta tu proveedor de identidad (Google Workspace, Okta, Microsoft Entra ID…) en tres pasos."
    >
      <div className="access-status-line">
        <span className={`status-dot${sso?.enabled ? " is-on" : ""}`}>{status}</span>
        <span className="muted small" role="status">
          {doneCount === 3 ? "Los 3 pasos están completos" : `${doneCount} de 3 pasos completados`}
        </span>
        {sso?.updatedAt && (
          <span className="muted small">
            Actualizado <RelTime value={sso.updatedAt} />
          </span>
        )}
      </div>
      {!canEdit && (
        <p className="callout callout-sm sso-readonly">
          <Icon name="shield" size={14} /> Sólo los propietarios pueden cambiar el SSO. Puedes revisar los pasos y copiar los datos de
          Warden.
        </p>
      )}

      <form onSubmit={save} noValidate>
        <ol className="sso-steps" aria-label="Pasos para configurar SSO">
          <SsoStep
            n={1}
            state={stateOf(0)}
            open={open.has(0)}
            onToggle={() => toggle(0)}
            headRef={(el) => {
              heads.current[0] = el;
            }}
            summary="Entity ID, ACS URL, metadatos y URL de inicio de Warden."
          >
            <p className="sso-step-lead">
              Crea una aplicación SAML en tu proveedor de identidad y pega estos valores. Si admite metadatos, basta con la URL de metadatos
              del SP.
            </p>
            <div className="access-copy-list">
              <CopyRow label="Entity ID (Audience)" value={security.sp.entityId} />
              <CopyRow label="ACS URL (Reply URL)" value={security.sp.acsUrl} hint="Binding HTTP-POST. Name ID: correo (emailAddress)." />
              <CopyRow label="Metadatos del SP" value={security.sp.metadataUrl} />
              <CopyRow label="URL de inicio" value={security.sp.loginUrl} hint="Úsala como Sign-on URL o en el mosaico de la aplicación." />
            </div>
            {!done[0] && (
              <div className="form-actions sso-step-actions">
                <Button type="button" onClick={markCopied}>
                  Ya los copié, siguiente paso <Icon name="arrowRight" size={15} />
                </Button>
              </div>
            )}
          </SsoStep>

          <SsoStep
            n={2}
            state={stateOf(1)}
            open={open.has(1)}
            onToggle={() => toggle(1)}
            headRef={(el) => {
              heads.current[1] = el;
            }}
            summary={
              sso?.configured ? (
                <>
                  IdP <code>{sso.idpEntityId}</code>
                  {sso.certificates[0] && <> · certificado vence {absoluteTime(sso.certificates[0].notAfter)}</>}
                </>
              ) : (
                "URL de metadatos, XML pegado o datos manuales del IdP."
              )
            }
          >
            <fieldset disabled={!canEdit || busy !== 0} className="access-fieldset">
              <legend className="sr-only">Datos del proveedor de identidad</legend>
              <div className="tabs tabs-segmented access-mode" role="radiogroup" aria-label="Origen de la configuración">
                {(
                  [
                    ["url", "URL de metadatos"],
                    ["xml", "Pegar XML"],
                    ["manual", "Manual"],
                  ] as [SourceMode, string][]
                ).map(([id, label]) => (
                  <button
                    key={id}
                    type="button"
                    role="radio"
                    aria-checked={mode === id}
                    className={`tab${mode === id ? " is-selected" : ""}`}
                    onClick={() => {
                      setMode(id);
                      if (error?.step === 2) setError(null);
                    }}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {mode === "url" && (
                <Field label="URL de metadatos del IdP" htmlFor="sso-url" hint="Se descarga una vez al guardar (https, máx. 1 MB).">
                  <Input
                    id="sso-url"
                    className="font-mono text-[13px]"
                    type="url"
                    placeholder="https://idp.example.com/app/xyz/sso/saml/metadata"
                    value={form.idpMetadataUrl}
                    onChange={(e) => set("idpMetadataUrl", e.target.value)}
                    aria-invalid={error?.step === 2 ? true : undefined}
                  />
                </Field>
              )}
              {mode === "xml" && (
                <Field
                  label="Metadatos XML del IdP"
                  htmlFor="sso-xml"
                  hint={sso?.configured ? "No guardamos el XML pegado: si lo dejas vacío, se mantienen los datos actuales del IdP." : undefined}
                >
                  <Textarea
                    id="sso-xml"
                    className="font-mono text-[12.5px]"
                    rows={8}
                    placeholder={'<md:EntityDescriptor entityID="…">…</md:EntityDescriptor>'}
                    value={form.idpMetadataXml}
                    onChange={(e) => set("idpMetadataXml", e.target.value)}
                    aria-invalid={error?.step === 2 ? true : undefined}
                  />
                </Field>
              )}
              {mode === "manual" && (
                <div className="form-grid access-wide">
                  <Field label="Entity ID del IdP (Issuer)" htmlFor="sso-entity">
                    <Input id="sso-entity" className="font-mono text-[13px]" value={form.idpEntityId} onChange={(e) => set("idpEntityId", e.target.value)} />
                  </Field>
                  <Field label="URL de SSO del IdP (HTTP-Redirect)" htmlFor="sso-sso">
                    <Input id="sso-sso" className="font-mono text-[13px]" type="url" value={form.idpSsoUrl} onChange={(e) => set("idpSsoUrl", e.target.value)} />
                  </Field>
                  <Field label="Certificado X.509 de firma" htmlFor="sso-cert" hint="PEM. Puedes pegar dos certificados mientras el IdP los rota.">
                    <Textarea
                      id="sso-cert"
                      className="font-mono text-[12.5px]"
                      rows={6}
                      placeholder={"-----BEGIN CERTIFICATE-----\n…\n-----END CERTIFICATE-----"}
                      value={form.idpCertificate}
                      onChange={(e) => set("idpCertificate", e.target.value)}
                    />
                  </Field>
                </div>
              )}

              {sso?.configured && (
                <div className="access-idp-summary">
                  <span className="muted small">IdP actual:</span> <code>{sso.idpEntityId}</code>
                  {sso.certificates.map((c) => (
                    <span key={c.fingerprintSha256} className="muted small access-cert" title={`SHA-256 ${c.fingerprintSha256}`}>
                      <Icon name="key" size={13} /> {c.subject} · vence {absoluteTime(c.notAfter)}
                    </span>
                  ))}
                </div>
              )}

              <h4 className="sso-sub">Usuarios</h4>
              <div className="access-grid-2">
                <Field label="Atributo de correo" htmlFor="sso-attr-email" hint="Vacío = usar el Name ID.">
                  <Input
                    id="sso-attr-email"
                    className="font-mono text-[13px]"
                    placeholder="email"
                    value={form.attributeEmail}
                    onChange={(e) => set("attributeEmail", e.target.value)}
                  />
                </Field>
                <Field label="Atributo de nombre" htmlFor="sso-attr-name" hint="Vacío = name, displayName o nombre + apellido.">
                  <Input
                    id="sso-attr-name"
                    className="font-mono text-[13px]"
                    placeholder="displayName"
                    value={form.attributeName}
                    onChange={(e) => set("attributeName", e.target.value)}
                  />
                </Field>
                <Field label="Rol para usuarios nuevos" htmlFor="sso-role" hint="Se crea la cuenta en el primer inicio de sesión (JIT).">
                  <NativeSelect
                    id="sso-role"
                    value={form.defaultRole}
                    onChange={(e) => set("defaultRole", e.target.value as "viewer" | "member" | "admin")}
                  >
                    <option value="viewer">Solo lectura</option>
                    <option value="member">Developer</option>
                    <option value="admin">Administrador</option>
                  </NativeSelect>
                </Field>
              </div>
              {errorFor(2)}
              {canEdit && (
                <div className="form-actions access-actions">
                  <Button type="submit" data-step="2">
                    {busy === 2 && <Spinner size={14} />} {done[1] ? "Guardar datos del IdP" : "Guardar y continuar"}
                  </Button>
                </div>
              )}
            </fieldset>
          </SsoStep>

          <SsoStep
            n={3}
            state={stateOf(2)}
            open={open.has(2)}
            onToggle={() => toggle(2)}
            headRef={(el) => {
              heads.current[2] = el;
            }}
            summary={
              sso?.enabled
                ? sso.requireSso
                  ? "SSO activo y exigido a miembros y administradores."
                  : "SSO activo. Aún no es obligatorio."
                : "Activa «Entrar con SSO», pruébalo y, si quieres, hazlo obligatorio."
            }
          >
            <fieldset disabled={!canEdit || busy !== 0} className="access-fieldset">
              <legend className="sr-only">Activar y probar</legend>
              {!done[1] && (
                <p className="callout callout-sm sso-callout">
                  <Icon name="alert" size={14} /> Primero guarda los datos de tu IdP (paso 2).
                </p>
              )}
              <div className="check-group">
                <label className="check-row" htmlFor="sso-enabled">
                  <CheckboxInput id="sso-enabled" checked={form.enabled} onChange={(e) => set("enabled", e.target.checked)} />
                  <span>
                    <span className="check-row-title">Activar SSO</span>
                    <span className="check-row-hint">Muestra «Entrar con SSO» para esta organización.</span>
                  </span>
                </label>
              </div>
              <div className={`sso-test${sso?.enabled ? " is-ready" : ""}`}>
                <span className="sso-test-icon" aria-hidden="true">
                  <Icon name="external" size={15} />
                </span>
                <div className="sso-test-text">
                  <strong>Prueba el inicio de sesión</strong>
                  {sso?.enabled ? (
                    <span className="muted small">Abre la URL de inicio en una ventana privada y entra con tu IdP. Si llegas a Warden, funciona.</span>
                  ) : (
                    <span className="muted small">Disponible cuando el SSO esté activo y guardado.</span>
                  )}
                </div>
                {sso?.enabled && <CopyButton text={security.sp.loginUrl} compact label="Copiar URL de inicio" />}
              </div>
              <div className="check-group">
                <label className="check-row" htmlFor="sso-require">
                  <CheckboxInput id="sso-require" checked={form.requireSso} onChange={(e) => set("requireSso", e.target.checked)} />
                  <span>
                    <span className="check-row-title">Exigir SSO</span>
                    <span className="check-row-hint">
                      Miembros y administradores deben entrar con el IdP para usar la organización. Los propietarios pueden seguir entrando con
                      Google como acceso de emergencia.
                    </span>
                  </span>
                </label>
                {form.requireSso && !sso?.requireSso && (
                  <p className="small sso-require-warn text-[var(--lv-warning)]">
                    <Icon name="alert" size={13} /> Prueba el inicio de sesión antes de exigirlo: si algo falla, sólo los propietarios podrán entrar.
                  </p>
                )}
              </div>
              {errorFor(3)}
              {canEdit && (
                <div className="form-actions access-actions">
                  {sso && (
                    <Button type="button" variant="ghost" className="text-destructive hover:bg-danger-soft hover:text-destructive" onClick={remove}>
                      <Icon name="trash" size={15} /> Eliminar configuración
                    </Button>
                  )}
                  <Button type="submit" data-step="3">
                    {busy === 3 && <Spinner size={14} />} {form.enabled && !sso?.enabled ? "Guardar y activar" : "Guardar SSO"}
                  </Button>
                </div>
              )}
            </fieldset>
          </SsoStep>
        </ol>
      </form>
    </SettingsCard>
  );
}

interface SsoForm {
  enabled: boolean;
  idpMetadataUrl: string;
  idpMetadataXml: string;
  idpEntityId: string;
  idpSsoUrl: string;
  idpCertificate: string;
  attributeEmail: string;
  attributeName: string;
  defaultRole: "viewer" | "member" | "admin";
  requireSso: boolean;
}

function toForm(security: Security): SsoForm {
  const sso = security.sso;
  return {
    // R3: a new configuration is saved inactive; step 3 is where it gets switched on.
    enabled: sso?.enabled ?? false,
    idpMetadataUrl: sso?.idpMetadataUrl ?? "",
    idpMetadataXml: "",
    idpEntityId: sso?.idpEntityId ?? "",
    idpSsoUrl: sso?.idpSsoUrl ?? "",
    idpCertificate: sso?.idpCertificate ?? "",
    attributeEmail: sso?.attributeEmail ?? "",
    attributeName: sso?.attributeName ?? "",
    defaultRole: sso?.defaultRole ?? "member",
    requireSso: sso?.requireSso ?? false,
  };
}

function ScimCard({ security, reload }: { security: Security; reload: () => void }) {
  const { org } = useOrg();
  const toast = useToast();
  const confirm = useConfirm();
  const scim = security.scim;
  const canEdit = security.canManageIdentity;
  const [token, setToken] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const rotate = async () => {
    if (scim.enabled) {
      const ok = await confirm({
        title: "¿Generar un token nuevo?",
        body: "El token actual deja de funcionar de inmediato. Tendrás que pegar el nuevo en tu proveedor de identidad.",
        confirmLabel: "Generar token nuevo",
      });
      if (!ok) return;
    }
    setBusy(true);
    try {
      const res = await accessApi.rotateScimToken(org.slug);
      setToken(res.token);
      reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const revoke = async () => {
    const ok = await confirm({
      title: "¿Revocar el token SCIM?",
      body: "El proveedor de identidad dejará de sincronizar usuarios y equipos.",
      confirmLabel: "Revocar token",
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await accessApi.revokeScimToken(org.slug);
      setToken(null);
      reload();
      toast.success("Token revocado");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <SettingsCard
      id="scim"
      title="Aprovisionamiento SCIM 2.0"
      description="Tu proveedor de identidad crea, desactiva y agrupa usuarios en equipos automáticamente."
    >
      <div className="access-copy-list">
        <CopyRow label="URL base SCIM" value={scim.baseUrl} hint="Autenticación: token Bearer (HTTP Header)." />
      </div>
      <div className="access-status-line">
        <span className={`status-dot${scim.enabled ? " is-on" : ""}`}>{scim.enabled ? "Token activo" : "Sin token"}</span>
        {scim.enabled && (
          <span className="muted small">
            <code>{scim.tokenHint}</code> · creado <RelTime value={scim.tokenCreatedAt} /> · último uso{" "}
            {scim.lastUsedAt ? <RelTime value={scim.lastUsedAt} /> : "nunca"}
          </span>
        )}
      </div>
      {token && (
        <div className="access-token" role="status">
          <p>
            <strong>Copia el token ahora.</strong> Por seguridad sólo guardamos su huella y no lo volveremos a mostrar.
          </p>
          <div className="dsn-box">
            <code className="dsn-value mono">{token}</code>
            <CopyButton text={token} />
          </div>
        </div>
      )}
      {canEdit ? (
        <div className="form-actions access-actions">
          {scim.enabled && (
            <Button type="button" variant="ghost" className="text-destructive hover:bg-danger-soft hover:text-destructive" onClick={revoke} disabled={busy}>
              Revocar
            </Button>
          )}
          <Button type="button" onClick={rotate} disabled={busy}>
            {busy ? <Spinner size={14} /> : <Icon name="key" size={15} />} {scim.enabled ? "Generar token nuevo" : "Generar token"}
          </Button>
        </div>
      ) : (
        <p className="muted small">Sólo los propietarios pueden generar o revocar el token. Pídeselo a un propietario de la organización.</p>
      )}
    </SettingsCard>
  );
}
