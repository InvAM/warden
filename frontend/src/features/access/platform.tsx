// UI of the platform access model: Pattern runs Warden (platform roles), clients own their organizations.
// See docs/ACCESS.md. Used by the organization settings, security, audit and login pages.
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { rememberLogin } from "../../lib/lastLogin";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  api,
  errorMessage,
  request,
  type Member,
  type MemberAccess,
  type PlatformPerson,
  type PlatformRole,
  type Role,
} from "../../api";
import { useMe, useOrg, useSession } from "../../session";
import { Avatar, ErrorState, Field, LoadingBlock, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Term } from "../../components/Term";
import { MoreActions } from "../../components/MoreActions";
import type { MenuItem } from "../../components/Menu";
import { useConfirm, useToast } from "../../components/feedback";
import { useAsync } from "../../lib/hooks";
import { absoluteTime } from "../../lib/time";
import { SettingsCard } from "../../pages/ProjectSettings";
import { PLATFORM_ROLE_LABEL } from "./people";

export { PLATFORM_ROLE_LABEL, PatternTag, pickableMembers } from "./people";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Checkbox } from "../../components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { NativeSelect } from "../../components/ui/native-select";
import { Switch } from "../../components/ui/switch";


const PATTERN_SEAT_TIP = "Acceso administrado por Pattern: solo un administrador de la plataforma puede cambiarlo o quitarlo.";

// --- API -----------------------------------------------------------------------------------

export interface AccessPolicy {
  allowedDomains: string[];
  domainDefaultRole: "viewer" | "member";
  managedByPattern: boolean;
  minRetentionDays: number | null;
  canEditDomains: boolean;
  canEditPlatform: boolean;
}

const orgPath = (org: string) => `/api/orgs/${encodeURIComponent(org)}`;

export const platformApi = {
  policy: (org: string) => request<AccessPolicy>("GET", `${orgPath(org)}/access-policy`),
  updatePolicy: (org: string, body: Partial<AccessPolicy>) =>
    request<AccessPolicy>("PUT", `${orgPath(org)}/access-policy`, { body }),
  requestMagicLink: (email: string) =>
    request<{ detail: string }>("POST", "/api/auth/magic-link", { body: { email }, allow401: true }),
  verifyMagicLink: (token: string) =>
    request<{ user: unknown }>("POST", "/api/auth/magic-link/verify", { body: { token }, allow401: true }),
};

/** The signed-in user's platform role (Pattern), if any. */
export function usePlatformRole(): PlatformRole | null {
  return useMe().user.platformRole ?? null;
}

// --- notes and tags ------------------------------------------------------------------------

/** Non-dismissible note shown in organizations run by Pattern (settings, members, audit). */
export function PlatformNote() {
  const { org } = useOrg();
  if (org.managedByPattern === false) return null;
  return (
    <p className="platform-note" role="note">
      <Icon name="shieldCheck" size={15} />
      <span>
        <strong>Plataforma administrada por Pattern.</strong> Pattern tiene acceso de supervisión.
      </span>
    </p>
  );
}

/** "Solo lectura" note for viewers and Pattern supervisors. */
export function ReadOnlyNote() {
  const { org, role } = useOrg();
  if (role !== "viewer") return null;
  const who = org.platform === "supervisor" ? "Entraste como supervisor de Pattern" : "Tu rol es de solo lectura";
  return (
    <p className="platform-note is-readonly" role="note">
      <Icon name="eye" size={15} />
      <span>{who}: puedes ver todo, pero no cambiar nada.</span>
    </p>
  );
}

function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString("es-PE", { day: "numeric", month: "short", year: "numeric" });
}

/** External / Pattern-seat / expiry badges of a member or an invitation. */
export function MemberAccessTags({ member }: { member: Pick<Member, "isExternal" | "provider" | "expiresAt" | "platformManaged" | "expired"> }) {
  const tags: ReactNode[] = [];
  if (member.platformManaged) {
    tags.push(
      <Term key="seat" tip={PATTERN_SEAT_TIP}>
        <Badge variant="outline" className="platform-tag">
          <Icon name="lock" size={12} /> Pattern
        </Badge>
      </Term>,
    );
  } else if (member.isExternal) {
    tags.push(
      <Badge key="ext" variant="secondary">
        Externo{member.provider ? ` · ${member.provider}` : ""}
      </Badge>,
    );
  }
  if (member.expired) {
    tags.push(
      <Badge key="exp" variant="destructive">
        Acceso vencido
      </Badge>,
    );
  } else if (member.expiresAt) {
    tags.push(
      <Badge key="exp" variant="warning" title={absoluteTime(member.expiresAt)}>
        <Icon name="clock" size={12} /> Acceso hasta {shortDate(member.expiresAt)}
      </Badge>,
    );
  }
  if (!tags.length) return null;
  return <span className="member-access-tags">{tags}</span>;
}

/** Whether the signed-in user may change this member at all (Pattern seats: only Pattern admins). */
export function canTouchSeat(member: Pick<Member, "platformManaged">, platformRole: PlatformRole | null): boolean {
  return !member.platformManaged || platformRole === "admin";
}

/** Owners that belong to the client (not external, not Pattern seats, not expired). */
export function clientOwnerCount(members: Member[]): number {
  return members.filter((m) => m.role === "owner" && !m.isExternal && !m.platformManaged && !m.expired).length;
}

// --- external access of a member ------------------------------------------------------------

function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function fromLocalInput(value: string): string | null {
  if (!value) return null;
  // End of that day, local time.
  return new Date(`${value}T23:59:59`).toISOString();
}

/** Fields of an invitation / membership for people from outside the client. */
export function ExternalAccessFields({
  value,
  onChange,
  idPrefix,
}: {
  value: MemberAccess;
  onChange: (next: MemberAccess) => void;
  idPrefix: string;
}) {
  const platformRole = usePlatformRole();
  const set = (patch: MemberAccess) => onChange({ ...value, ...patch });
  return (
    <div className="external-access-fields">
      <div className="flex items-center gap-2">
        <Checkbox
          id={`${idPrefix}-external`}
          checked={!!value.isExternal}
          onCheckedChange={(v) => set({ isExternal: v === true })}
        />
        <Label htmlFor={`${idPrefix}-external`}>Persona externa (proveedor, agencia, consultor)</Label>
      </div>
      {value.isExternal && (
        <div className="form-grid-2">
          <Field label="Empresa" htmlFor={`${idPrefix}-provider`}>
            <Input
              id={`${idPrefix}-provider`}
              placeholder="Pattern"
              maxLength={64}
              value={value.provider ?? ""}
              onChange={(e) => set({ provider: e.target.value })}
            />
          </Field>
          <Field label="Acceso hasta" htmlFor={`${idPrefix}-expires`} hint="Vacío = sin vencimiento.">
            <Input
              id={`${idPrefix}-expires`}
              type="date"
              value={toLocalInput(value.expiresAt)}
              min={toLocalInput(new Date(Date.now() + 86_400_000).toISOString())}
              onChange={(e) => set({ expiresAt: fromLocalInput(e.target.value) })}
            />
          </Field>
        </div>
      )}
      {(platformRole === "admin" || platformRole === "manager") && (
        <div className="flex items-center gap-2">
          <Checkbox
            id={`${idPrefix}-seat`}
            checked={!!value.platformManaged}
            onCheckedChange={(v) => set({ platformManaged: v === true, isExternal: v === true ? true : value.isExternal })}
          />
          <Label htmlFor={`${idPrefix}-seat`}>Puesto de Pattern (el cliente no puede cambiarlo ni quitarlo)</Label>
        </div>
      )}
    </div>
  );
}

/**
 * "…" menu of a member row: external access (company, expiry) and, for owners, transferring the ownership.
 * Keeps the row to one visible action (Quitar / Salir).
 */
export function MemberMenu({
  member,
  canEditAccess,
  canTransfer,
  onUpdated,
  onTransferred,
}: {
  member: Member;
  canEditAccess: boolean;
  canTransfer: boolean;
  onUpdated: (m: Member) => void;
  onTransferred: () => void;
}) {
  const { org } = useOrg();
  const { refresh } = useSession();
  const toast = useToast();
  const confirm = useConfirm();
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState<MemberAccess>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const who = member.name || member.email;
  if (!canEditAccess && !canTransfer) return null;

  const editAccess = () => {
    setValue({
      isExternal: !!member.isExternal,
      provider: member.provider ?? "",
      expiresAt: member.expiresAt ?? null,
      platformManaged: !!member.platformManaged,
    });
    setError(null);
    setOpen(true);
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body: MemberAccess = { ...value, provider: value.isExternal ? (value.provider ?? "").trim() : "" };
      if (!value.isExternal) body.expiresAt = null;
      onUpdated(await api.updateMemberAccess(org.slug, member.userId, body));
      toast.success("Acceso actualizado");
      setOpen(false);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const transfer = async () => {
    const ok = await confirm({
      title: `¿Transferir ${org.name} a ${who}?`,
      body: (
        <>
          {who} pasará a ser <strong>propietario</strong> y tú quedarás como administrador. Los accesos de Pattern no cambian.
        </>
      ),
      confirmLabel: "Transferir propiedad",
      requireText: org.slug,
    });
    if (!ok) return;
    try {
      await api.transferOwnership(org.slug, member.userId);
      await refresh();
      toast.success(`${who} ahora es propietario de ${org.name}`);
      onTransferred();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const items: MenuItem[] = [];
  if (canEditAccess) {
    items.push({ key: "access", label: "Acceso externo y vencimiento…", icon: <Icon name="calendarClock" size={15} />, onSelect: editAccess });
  }
  if (canTransfer) {
    items.push({ key: "transfer", label: "Transferir la propiedad…", icon: <Icon name="key" size={15} />, onSelect: transfer });
  }

  return (
    <>
      <MoreActions items={items} label={`Más acciones para ${who}`} />
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <form onSubmit={save} className="grid gap-4">
            <DialogHeader>
              <DialogTitle>Acceso de {who}</DialogTitle>
              <DialogDescription>
                Marca a las personas de otras empresas y, si quieres, hasta cuándo pueden entrar. Al vencer pierden el acceso solas.
              </DialogDescription>
            </DialogHeader>
            <ExternalAccessFields value={value} onChange={setValue} idPrefix={`acc-${member.userId}`} />
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setOpen(false)}>
                Cancelar
              </Button>
              <Button type="submit" disabled={busy}>
                {busy && <Spinner size={14} />} Guardar
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}

/** Pattern people with platform access, listed read-only under the members. */
export function PlatformPeopleSection({ people }: { people: PlatformPerson[] | undefined }) {
  if (!people || people.length === 0) return null;
  return (
    <div className="invitations platform-people">
      <h3 className="sub-title">
        Pattern (plataforma){" "}
        <Term tip="Pattern administra Warden y mantiene acceso a todas las organizaciones para darles seguimiento. No es una membresía: no se cambia ni se quita desde aquí.">
          <Icon name="info" size={14} />
        </Term>
      </h3>
      <ul className="member-list">
        {people.map((p) => (
          <li key={p.userId} className="member">
            <Avatar name={p.name} email={p.email} picture={p.picture ?? ""} size={36} />
            <div className="member-who">
              <span className="member-name">{p.name}</span>
              <span className="muted small">{p.email}</span>
            </div>
            <div className="member-role">
              <Badge variant="outline" className="platform-tag">
                <Icon name="lock" size={12} /> {PLATFORM_ROLE_LABEL[p.platformRole]}
              </Badge>
            </div>
            <div className="member-actions" />
          </li>
        ))}
      </ul>
    </div>
  );
}

// --- organization access policy (security page) ---------------------------------------------

/** Email domains that join the organization on login, and the settings only Pattern changes. */
export function AccessPolicyCard() {
  const { org } = useOrg();
  const toast = useToast();
  const policy = useAsync(() => platformApi.policy(org.slug), [org.slug]);
  const [domains, setDomains] = useState("");
  const [role, setRole] = useState<"viewer" | "member">("viewer");
  const [minDays, setMinDays] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const data = policy.data;

  useEffect(() => {
    if (!data) return;
    setDomains(data.allowedDomains.join(", "));
    setRole(data.domainDefaultRole);
    setMinDays(data.minRetentionDays ? String(data.minRetentionDays) : "");
  }, [data]);

  const save = async (body: Partial<AccessPolicy>, message: string) => {
    setBusy(true);
    setError(null);
    try {
      policy.setData(await platformApi.updatePolicy(org.slug, body));
      toast.success(message);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const list = parseDomains(domains);
  const bad = list.filter((d) => domainProblem(d));
  const domainsDirty =
    !!data && (list.join(",") !== data.allowedDomains.join(",") || role !== data.domainDefaultRole);

  const saveDomains = (e: FormEvent) => {
    e.preventDefault();
    if (bad.length) {
      setError(domainProblem(bad[0]));
      return;
    }
    save(
      { allowedDomains: list, domainDefaultRole: role },
      list.length ? `Dominios guardados: ${list.join(", ")}` : "Sin dominios: solo entran las personas invitadas",
    );
  };

  return (
    <>
      <SettingsCard
        id="dominios"
        title="Dominios de la organización"
        description="Las personas con un correo verificado de estos dominios entran solas al iniciar sesión, con el rol que elijas. A los demás, invítalos por correo."
      >
        {!data ? (
          policy.error ? (
            <ErrorState message={policy.error} onRetry={policy.reload} />
          ) : (
            <LoadingBlock rows={3} label="Cargando dominios…" />
          )
        ) : (
          <form className="form-grid" onSubmit={saveDomains}>
            <Field label="Dominios" htmlFor="org-domains" hint="Separados por coma, p. ej. pepitostore.com. Correos públicos (gmail.com, outlook.com…) no se aceptan.">
              <Input
                id="org-domains"
                placeholder="pepitostore.com"
                value={domains}
                onChange={(e) => {
                  setDomains(e.target.value);
                  setError(null);
                }}
                disabled={!data.canEditDomains}
                aria-invalid={bad.length ? true : undefined}
                aria-describedby="org-domains-preview"
              />
              <div id="org-domains-preview" aria-live="polite">
                {list.length > 0 ? (
                  <ul className="domain-chips" aria-label="Dominios que se guardarán">
                    {list.map((d) => (
                      <li key={d} className={`domain-chip${domainProblem(d) ? " is-bad" : ""}`} title={domainProblem(d) ?? undefined}>
                        {domainProblem(d) ? <Icon name="alert" size={11} /> : <Icon name="check" size={11} />} {d}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="muted small">Sin dominios: solo entran las personas que invites por correo.</p>
                )}
                {bad.length > 0 && <p className="field-error">{domainProblem(bad[0])}</p>}
              </div>
            </Field>
            <Field label="Rol al entrar por dominio" htmlFor="org-domain-role">
              <NativeSelect
                id="org-domain-role"
                value={role}
                onChange={(e) => setRole(e.target.value as "viewer" | "member")}
                disabled={!data.canEditDomains}
              >
                <option value="viewer">Solo lectura</option>
                <option value="member">Developer</option>
              </NativeSelect>
            </Field>
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
            {data.canEditDomains ? (
              <div className="form-actions">
                <Button type="submit" disabled={busy || !domainsDirty || bad.length > 0}>
                  {busy && <Spinner size={14} />} {domainsDirty ? "Guardar dominios" : "Sin cambios"}
                </Button>
              </div>
            ) : (
              <p className="muted small">
                <Icon name="lock" size={13} /> Solo administradores y propietarios cambian los dominios.
              </p>
            )}
          </form>
        )}
      </SettingsCard>
      {data && (
        <SettingsCard
          id="pattern"
          title="Administración de Pattern"
          description="Pattern administra Warden: mantiene acceso de supervisión y fija cuánto tiempo, como mínimo, se guardan los datos para poder revisarlos."
        >
          <div className="access-toggle-row">
            <div>
              <strong>Aviso «Plataforma administrada por Pattern»</strong>
              <p className="muted small">Se muestra en la configuración, los miembros y la auditoría de la organización.</p>
            </div>
            <div className="flex items-center gap-2">
              <Switch
                id="managed-by-pattern"
                checked={data.managedByPattern}
                disabled={!data.canEditPlatform || busy}
                onCheckedChange={(v) => save({ managedByPattern: v }, v ? "Aviso activado" : "Aviso desactivado")}
              />
              <Label htmlFor="managed-by-pattern">{data.managedByPattern ? "Visible" : "Oculto"}</Label>
            </div>
          </div>
          <form
            className="form-grid platform-retention"
            onSubmit={(e) => {
              e.preventDefault();
              save({ minRetentionDays: minDays ? Number(minDays) : null }, "Retención mínima guardada");
            }}
          >
            <Field
              label="Retención mínima (días)"
              htmlFor="min-retention"
              hint="Vacío = la retención por defecto de cada tipo de dato. La organización no puede bajar de este valor."
            >
              <Input
                id="min-retention"
                type="number"
                min={1}
                max={3650}
                value={minDays}
                onChange={(e) => setMinDays(e.target.value)}
                disabled={!data.canEditPlatform}
              />
            </Field>
            {data.canEditPlatform ? (
              <div className="form-actions">
                <Button type="submit" variant="outline" disabled={busy}>
                  Guardar retención mínima
                </Button>
              </div>
            ) : (
              <p className="muted small">
                <Icon name="lock" size={13} /> Solo un administrador de la plataforma (Pattern) cambia esta sección.
              </p>
            )}
          </form>
        </SettingsCard>
      )}
    </>
  );
}

const PUBLIC_MAIL = new Set([
  "gmail.com",
  "googlemail.com",
  "outlook.com",
  "hotmail.com",
  "live.com",
  "yahoo.com",
  "icloud.com",
  "me.com",
  "aol.com",
  "proton.me",
  "protonmail.com",
]);

function parseDomains(value: string): string[] {
  const out: string[] = [];
  for (const raw of value.split(/[\s,;]+/)) {
    const d = raw.trim().toLowerCase().replace(/^@/, "");
    if (d && !out.includes(d)) out.push(d);
  }
  return out;
}

/** Client-side check of one domain, mirroring what the API refuses. */
function domainProblem(d: string): string | null {
  if (PUBLIC_MAIL.has(d)) return `${d} es un correo público: cualquiera podría entrar. Invita a esas personas por correo.`;
  if (!/^[a-z0-9-]+(\.[a-z0-9-]+)+$/.test(d)) return `«${d}» no parece un dominio (p. ej. empresa.com).`;
  return null;
}

// --- sign-in links -------------------------------------------------------------------------

/** "Entrar con enlace al correo" block of the login page. */
export function MagicLinkLogin({ lastEmail }: { /** Address this browser asked a link for last time. */ lastEmail?: string }) {
  const { config } = useSession();
  const [open, setOpen] = useState(false);
  const [email, setEmail] = useState(lastEmail ?? "");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (!config?.magicLink) return null;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await platformApi.requestMagicLink(email.trim().toLowerCase());
      rememberLogin({ method: "magic", email: email.trim().toLowerCase() });
      setSent(res.detail);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (!open) {
    return (
      <div className="access-sso">
        <Button type="button" variant="outline" className="w-full" onClick={() => setOpen(true)}>
          <Icon name="mail" size={15} /> Entrar con enlace al correo
        </Button>
      </div>
    );
  }
  return (
    <form className="access-sso is-open" onSubmit={submit}>
      <div className="access-sso-divider">
        <span>o</span>
      </div>
      {sent ? (
        <p className="callout" role="status">
          <Icon name="mail" size={15} /> {sent}
        </p>
      ) : (
        <>
          <Field label="Tu correo" htmlFor="magic-email" hint="Te enviamos un enlace que sirve una vez y vence en 15 minutos. Sin contraseñas.">
            <Input
              id="magic-email"
              type="email"
              required
              autoComplete="email"
              autoFocus
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </Field>
          {error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
          <Button type="submit" className="w-full" disabled={busy || !email.trim()}>
            {busy ? <Spinner size={14} /> : <Icon name="mail" size={15} />} Enviarme el enlace
          </Button>
        </>
      )}
    </form>
  );
}

/** `/login/enlace?token=...`: the link from the email. Signing in needs a click (mail scanners open links). */
export function MagicLinkVerifyPage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { refresh } = useSession();
  const token = params.get("token") ?? "";
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(token ? null : "El enlace está incompleto. Pide uno nuevo.");

  const enter = async () => {
    setBusy(true);
    setError(null);
    try {
      await platformApi.verifyMagicLink(token);
      const me = await refresh();
      if (me) navigate("/", { replace: true });
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <div className="center-page">
      <div className="onboard-card">
        <Icon name="mail" size={32} />
        <h1 className="onboard-title">Entrar a Warden</h1>
        <p className="muted">Confirma para abrir tu sesión con el enlace que recibiste por correo.</p>
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        <Button type="button" size="lg" className="w-full" onClick={enter} disabled={busy || !token}>
          {busy && <Spinner size={14} />} Entrar
        </Button>
        <Button
          type="button"
          variant={error ? "outline" : "ghost"}
          className="w-full"
          onClick={() => navigate("/login", { replace: true })}
        >
          {error ? "Pedir un enlace nuevo" : "Volver al inicio de sesión"}
        </Button>
        {error && (
          <p className="muted small">
            Los enlaces sirven una sola vez y vencen a los 15 minutos. En el inicio de sesión elige «Entrar con enlace al correo».
          </p>
        )}
      </div>
    </div>
  );
}

/** Role options for invitations and role selects ("owner" only for owners). */
export function roleOptions(owner: boolean): Role[] {
  return (["viewer", "member", "admin", "owner"] as Role[]).filter((r) => r !== "owner" || owner);
}

