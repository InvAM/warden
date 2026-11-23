// Warden · Administración (`/admin`): the platform administration panel, outside the organization shell.
// Pattern admins and data-blind platform managers manage organizations, people, projects, policies and transfers;
// supervisors read. It only calls `/api/platform/...` (adminApi): no issues, logs, DSN or other project data here.
// See docs/ACCESS.md.
import { useMemo, useState, type FormEvent, type ReactNode } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { errorMessage, type MemberAccess, type Platform, type Role } from "../../api";
import { useMe, useSession } from "../../session";
import { useTheme } from "../../lib/theme";
import { PageHeader } from "../../layout/AppShell";
import { Avatar, CopyButton, EmptyState, ErrorState, Field, LoadingBlock, PlatformIcon, RelTime, ROLE_LABEL, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { LogoMark } from "../../components/Logo";
import { Kpi, KpiRow } from "../../components/Kpi";
import { SectionTabs } from "../../components/SectionTabs";
import { useConfirm, useToast } from "../../components/feedback";
import { useAsync, useDocumentTitle, type AsyncState } from "../../lib/hooks";
import { formatCount, initials } from "../../lib/format";
import { PLATFORMS, platformInfo } from "../../lib/platforms";
import { absoluteTime } from "../../lib/time";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../../components/ui/dropdown-menu";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";
import { NativeSelect } from "../../components/ui/native-select";
import { Switch } from "../../components/ui/switch";
import { adminApi, type PlatformOrg } from "./api";
import { ExternalAccessFields, PLATFORM_ROLE_LABEL } from "./platform";
import { TransferProjectDialog } from "./TransferProjectDialog";
import "./console.css";

/** Platform roles that can open the panel, and those that change things in it. */
const PANEL_ROLES = ["admin", "manager", "supervisor"];
const WRITE_ROLES = ["admin", "manager"];

export function AdminPanelPage() {
  const me = useMe();
  const role = me.user.platformRole ?? null;
  const [params, setParams] = useSearchParams();
  const selected = params.get("org");
  useDocumentTitle("Administración");
  if (!role || !PANEL_ROLES.includes(role)) return <Navigate to="/" replace />;
  const canWrite = WRITE_ROLES.includes(role);
  const open = (slug: string | null) => {
    const next = new URLSearchParams(params);
    if (slug) next.set("org", slug);
    else next.delete("org");
    next.delete("tab");
    setParams(next);
  };
  return (
    <AdminLayout>
      {selected ? <OrgDetail slug={selected} canWrite={canWrite} onBack={() => open(null)} /> : <AdminHome canWrite={canWrite} onOpen={open} />}
    </AdminLayout>
  );
}

/** Redirect for the old console address (`/{org}/plataforma`). */
export function ToAdminPanel() {
  const [params] = useSearchParams();
  const org = params.get("org");
  return <Navigate to={org ? `/admin?org=${encodeURIComponent(org)}` : "/admin"} replace />;
}

// --- layout -----------------------------------------------------------------------------------

function AdminLayout({ children }: { children: ReactNode }) {
  const me = useMe();
  return (
    <div className="admin-shell">
      <header className="admin-topbar">
        <Link to="/admin" className="admin-brand">
          <LogoMark size={26} />
          <span>
            Warden <span className="admin-brand-sep">·</span> Administración
          </span>
        </Link>
        <div className="admin-topbar-right">
          {me.organizations.length > 0 && (
            <Link to="/" className="admin-topbar-link">
              <Icon name="grid" size={15} /> <span className="max-sm:sr-only">Ir a Warden</span>
            </Link>
          )}
          <AdminUserMenu />
        </div>
      </header>
      <main className="admin-main">{children}</main>
    </div>
  );
}

function AdminUserMenu() {
  const me = useMe();
  const { logout } = useSession();
  const { resolved, setMode } = useTheme();
  const navigate = useNavigate();
  const role = me.user.platformRole;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" className="admin-user" aria-label="Menú de usuario">
          <span className="admin-user-avatar">{me.user.picture ? <img src={me.user.picture} alt="" /> : initials(me.user.name || me.user.email)}</span>
          <span className="admin-user-name max-sm:sr-only">{me.user.name || me.user.email}</span>
          <Icon name="chevronDown" size={14} />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-56">
        <DropdownMenuLabel>
          <span className="block">{me.user.name || me.user.email}</span>
          <span className="block text-xs font-normal text-muted-foreground">{me.user.email}</span>
          {role && <span className="mt-1 block text-xs font-normal text-muted-foreground">{PLATFORM_ROLE_LABEL[role]}</span>}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => setMode(resolved === "dark" ? "light" : "dark")}>
          <Icon name={resolved === "dark" ? "sun" : "moon"} size={15} /> {resolved === "dark" ? "Tema claro" : "Tema oscuro"}
        </DropdownMenuItem>
        <DropdownMenuItem
          onSelect={async () => {
            await logout().catch(() => undefined);
            navigate("/login", { replace: true });
          }}
        >
          <Icon name="logout" size={15} /> Cerrar sesión
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

// --- home: organizations, Pattern people, audit -----------------------------------------------

function AdminHome({ canWrite, onOpen }: { canWrite: boolean; onOpen: (slug: string) => void }) {
  const me = useMe();
  const orgs = useAsync(() => adminApi.organizations(), []);
  const list = orgs.data ?? [];
  const manager = me.user.platformRole === "manager";
  return (
    <div className="page page-wide">
      <PageHeader
        title="Administración de la plataforma"
        description={
          manager
            ? "Organizaciones de clientes, sus personas y proyectos. Esta cuenta administra sin ver datos: ni issues, ni logs, ni claves."
            : canWrite
              ? "Organizaciones de clientes, sus personas y proyectos, y transferencias entre ellas."
              : "Organizaciones de clientes, en solo lectura (supervisión)."
        }
        actions={canWrite ? <NewOrgButton onCreated={orgs.reload} /> : undefined}
      />
      {orgs.data && (
        <KpiRow>
          <Kpi label="Organizaciones" value={formatCount(list.length)} />
          <Kpi label="Proyectos" value={formatCount(list.reduce((n, o) => n + o.projectCount, 0))} />
          <Kpi label="Personas" value={formatCount(list.reduce((n, o) => n + o.memberCount, 0))} hint="miembros de todas las organizaciones" />
          <Kpi
            label="Sin owner del cliente"
            value={formatCount(list.filter((o) => o.owners.length === 0).length)}
            tone={list.some((o) => o.owners.length === 0) ? "warn" : undefined}
            hint="invita a su owner"
          />
        </KpiRow>
      )}
      <SectionTabs
        label="Administración"
        tabs={[
          { id: "organizaciones", label: "Organizaciones", icon: "building", count: orgs.data?.length, content: <OrgList state={orgs} onOpen={onOpen} /> },
          { id: "plataforma", label: "Personas de la plataforma", icon: "shieldCheck", content: <PlatformPeople /> },
          { id: "auditoria", label: "Auditoría de administración", icon: "history", content: <AdminAudit /> },
        ]}
      />
    </div>
  );
}

function OrgList({ state, onOpen }: { state: AsyncState<PlatformOrg[]>; onOpen: (slug: string) => void }) {
  const [q, setQ] = useState("");
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const all = state.data ?? [];
    return needle ? all.filter((o) => [o.name, o.slug, ...o.owners.map((w) => w.email)].some((t) => t.toLowerCase().includes(needle))) : all;
  }, [state.data, q]);
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={6} />;
  if (state.data.length === 0) {
    return (
      <EmptyState icon="building" title="Todavía no hay organizaciones">
        Crea la primera con «Nueva organización»: su owner recibe la invitación por correo.
      </EmptyState>
    );
  }
  const showActivity = state.data.some((o) => o.lastActivity !== null);
  return (
    <section className="panel console-panel" aria-label="Organizaciones">
      <div className="console-toolbar">
        <div className="search-box search-box-sm">
          <Icon name="search" size={15} />
          <label htmlFor="admin-q" className="sr-only">
            Buscar organización
          </label>
          <Input
            id="admin-q"
            type="search"
            className="h-7 border-0 bg-transparent px-0 text-[13px] shadow-none focus-visible:ring-0"
            placeholder="Nombre, identificador o correo del owner"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        </div>
      </div>
      {rows.length === 0 ? (
        <p className="muted small console-empty">Ninguna organización coincide.</p>
      ) : (
        <div className="table-scroll">
          <table className="data-table console-table">
            <colgroup>
              <col className="console-col-name" />
              <col />
              <col />
              <col />
              <col />
              <col className="console-col-action" />
            </colgroup>
            <thead>
              <tr>
                <th>Organización</th>
                <th>Owner del cliente</th>
                <th>Personas</th>
                <th>Proyectos</th>
                <th>{showActivity ? "Última actividad" : "Creada"}</th>
                <th>
                  <span className="sr-only">Abrir</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((o) => (
                <tr key={o.slug} className="console-row" onClick={() => onOpen(o.slug)}>
                  <td>
                    <div className="console-name">
                      <button type="button" className="console-link" onClick={() => onOpen(o.slug)}>
                        {o.name}
                      </button>
                      <span className="muted small mono">{o.slug}</span>
                      <span className="console-badges">
                        {!o.managedByPattern && <Badge variant="outline">Sin aviso de Pattern</Badge>}
                        {o.minRetentionDays !== null && <Badge variant="outline">Retención mín. {o.minRetentionDays} d</Badge>}
                        {o.allowedDomains.length > 0 && <Badge variant="outline">Dominio: {o.allowedDomains.join(", ")}</Badge>}
                      </span>
                    </div>
                  </td>
                  <td className="console-owner">
                    {o.owners.length === 0 ? (
                      <span className="console-warn">Sin owner</span>
                    ) : (
                      <>
                        {o.owners[0].email}
                        {o.owners.length > 1 && <span className="muted small"> +{o.owners.length - 1}</span>}
                      </>
                    )}
                  </td>
                  <td>
                    {formatCount(o.memberCount)}
                    {o.invitationCount > 0 && <span className="muted small"> · {o.invitationCount} invitadas</span>}
                  </td>
                  <td>{formatCount(o.projectCount)}</td>
                  <td>{showActivity ? o.lastActivity ? <RelTime value={o.lastActivity} /> : <span className="muted">—</span> : <RelTime value={o.createdAt} />}</td>
                  <td>
                    <Icon name="chevronRight" size={16} className="text-muted-foreground" />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function NewOrgButton({ onCreated }: { onCreated: () => void }) {
  const { refresh } = useSession();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [owner, setOwner] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const created = await adminApi.createOrganization(name.trim(), owner.trim() || undefined);
      onCreated();
      void refresh();
      toast.success(`Organización «${created.name}» creada${owner.trim() ? `; ${owner.trim()} recibió la invitación como owner` : ""}`);
      setOpen(false);
      setName("");
      setOwner("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Button type="button" onClick={() => setOpen(true)}>
        <Icon name="plus" size={15} /> Nueva organización
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <form onSubmit={submit} className="grid gap-4">
            <DialogHeader>
              <DialogTitle>Nueva organización de cliente</DialogTitle>
              <DialogDescription>
                Quien la crea no queda como miembro. El owner recibe la invitación por correo y entra con Google, SSO o un enlace al correo,
                sea cual sea su dominio.
              </DialogDescription>
            </DialogHeader>
            <Field label="Nombre" htmlFor="new-org-name">
              <Input id="new-org-name" required maxLength={100} placeholder="PepitoStore" value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
            <Field label="Correo del owner (del cliente)" htmlFor="new-org-owner" hint="Opcional: puedes invitarlo después.">
              <Input id="new-org-owner" type="email" placeholder="juan@pepitostore.com" value={owner} onChange={(e) => setOwner(e.target.value)} />
            </Field>
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setOpen(false)}>
                Cancelar
              </Button>
              <Button type="submit" disabled={busy || !name.trim()}>
                {busy && <Spinner size={14} />} Crear organización
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}

// --- one organization ------------------------------------------------------------------------

function OrgDetail({ slug, canWrite, onBack }: { slug: string; canWrite: boolean; onBack: () => void }) {
  const state = useAsync(() => adminApi.organization(slug), [slug]);
  if (state.error) {
    return (
      <div className="page">
        <ErrorState message={state.error} onRetry={state.reload} />
      </div>
    );
  }
  if (!state.data) {
    return (
      <div className="page">
        <LoadingBlock rows={6} />
      </div>
    );
  }
  const o = state.data;
  return (
    <div className="page page-wide">
      <PageHeader
        title={o.name}
        description={
          <>
            <span className="mono">{o.slug}</span> · creada <RelTime value={o.createdAt} />
          </>
        }
        actions={
          <Button type="button" variant="outline" onClick={onBack}>
            <Icon name="chevronLeft" size={15} /> Todas las organizaciones
          </Button>
        }
      />
      <KpiRow>
        <Kpi label="Owner del cliente" value={o.owners.length ? o.owners[0].name || o.owners[0].email : "Sin owner"} tone={o.owners.length ? undefined : "warn"} />
        <Kpi label="Personas" value={formatCount(o.memberCount)} hint={o.invitationCount ? `${o.invitationCount} invitaciones pendientes` : undefined} />
        <Kpi label="Proyectos" value={formatCount(o.projectCount)} />
        <Kpi label="Dominios propios" value={o.allowedDomains.length ? o.allowedDomains.join(", ") : "—"} />
      </KpiRow>
      <SectionTabs
        label={`Organización ${o.name}`}
        tabs={[
          { id: "personas", label: "Personas", icon: "users", content: <OrgPeople slug={slug} canWrite={canWrite} onChanged={state.reload} /> },
          { id: "proyectos", label: "Proyectos", icon: "folder", content: <OrgProjects slug={slug} canWrite={canWrite} onChanged={state.reload} /> },
          { id: "politica", label: "Política", icon: "shieldCheck", content: <OrgPolicy slug={slug} canWrite={canWrite} onChanged={state.reload} /> },
        ]}
      />
    </div>
  );
}

const ROLES: Role[] = ["owner", "admin", "member", "viewer"];

function OrgPeople({ slug, canWrite, onChanged }: { slug: string; canWrite: boolean; onChanged: () => void }) {
  const state = useAsync(() => adminApi.members(slug), [slug]);
  const toast = useToast();
  const confirm = useConfirm();
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [access, setAccess] = useState<MemberAccess>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reload = () => {
    state.reload();
    onChanged();
  };
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    try {
      await fn();
      toast.success(ok);
      reload();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
  const invite = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const who = email.trim().toLowerCase();
      const res = await adminApi.invite(slug, who, role, access.isExternal || access.platformManaged ? access : {});
      toast.success("member" in res ? `${who} ya tenía cuenta: quedó como miembro` : `Invitación enviada a ${who}`);
      setEmail("");
      setAccess({});
      reload();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const remove = async (userId: number, who: string) => {
    const ok = await confirm({ title: `¿Quitar a ${who}?`, body: "Pierde el acceso a esta organización de inmediato.", confirmLabel: "Quitar", danger: true });
    if (ok) await run(() => adminApi.removeMember(slug, userId), `${who} ya no es miembro`);
  };

  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={5} />;
  const { members, invitations } = state.data;
  return (
    <div className="grid gap-4">
      {canWrite && (
        <section className="panel console-panel" aria-labelledby="admin-invite">
          <h2 id="admin-invite" className="console-title">
            Agregar una persona
          </h2>
          <form className="console-invite" onSubmit={invite}>
            <Field label="Correo (cualquier dominio)" htmlFor="admin-invite-email">
              <Input id="admin-invite-email" type="email" required placeholder="persona@gmail.com" value={email} onChange={(e) => setEmail(e.target.value)} />
            </Field>
            <Field label="Rol" htmlFor="admin-invite-role">
              <NativeSelect id="admin-invite-role" value={role} onChange={(e) => setRole(e.target.value as Role)}>
                {ROLES.map((r) => (
                  <option key={r} value={r}>
                    {ROLE_LABEL[r]}
                  </option>
                ))}
              </NativeSelect>
            </Field>
            <div className="console-invite-access">
              <ExternalAccessFields value={access} onChange={setAccess} idPrefix="admin-inv" />
            </div>
            <div className="console-invite-actions">
              <Button type="submit" disabled={busy || !email.trim()}>
                {busy ? <Spinner size={14} /> : <Icon name="mail" size={15} />} Agregar
              </Button>
              <span className="muted small">La invitación le deja entrar con ese correo aunque no sea de un dominio permitido.</span>
            </div>
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
          </form>
        </section>
      )}
      <section className="panel console-panel" aria-label="Miembros">
        {members.length === 0 ? (
          <p className="muted small console-empty">Todavía no hay miembros.</p>
        ) : (
          <ul className="console-people">
            {members.map((m) => {
              const who = m.name || m.email;
              return (
                <li key={m.userId}>
                  <Avatar name={m.name} email={m.email} picture={m.picture} size={34} />
                  <div className="console-who">
                    <span className="console-who-name">{who}</span>
                    <span className="muted small">
                      {m.email}
                      {m.isExternal && ` · externo${m.provider ? ` (${m.provider})` : ""}`}
                      {m.platformManaged && " · puesto de Pattern"}
                      {m.expiresAt && ` · hasta ${absoluteTime(m.expiresAt)}`}
                    </span>
                  </div>
                  {canWrite ? (
                    <NativeSelect
                      aria-label={`Rol de ${who}`}
                      size="sm"
                      className="console-role"
                      value={m.role}
                      onChange={(e) => void run(() => adminApi.updateMember(slug, m.userId, { role: e.target.value as Role }), "Rol actualizado")}
                    >
                      {ROLES.map((r) => (
                        <option key={r} value={r}>
                          {ROLE_LABEL[r]}
                        </option>
                      ))}
                    </NativeSelect>
                  ) : (
                    <Badge variant="outline">{ROLE_LABEL[m.role]}</Badge>
                  )}
                  {canWrite && (
                    <Button type="button" variant="ghost" size="icon-sm" aria-label={`Quitar a ${who}`} title="Quitar" onClick={() => void remove(m.userId, who)}>
                      <Icon name="x" size={15} />
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {invitations.length > 0 && (
          <>
            <h3 className="sub-title console-subtitle">Invitaciones pendientes</h3>
            <ul className="console-people">
              {invitations.map((inv) => (
                <li key={inv.email}>
                  <Avatar email={inv.email} size={34} />
                  <div className="console-who">
                    <span className="console-who-name">{inv.email}</span>
                    <span className="muted small">
                      invitada <RelTime value={inv.createdAt} />
                      {inv.isExternal && ` · externa${inv.provider ? ` (${inv.provider})` : ""}`}
                    </span>
                  </div>
                  <Badge variant="outline">{ROLE_LABEL[inv.role]}</Badge>
                  {canWrite && (
                    <>
                      <Button type="button" variant="ghost" size="sm" onClick={() => void run(() => adminApi.resendInvitation(slug, inv.email), `Invitación reenviada a ${inv.email}`)}>
                        Reenviar
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Cancelar la invitación de ${inv.email}`}
                        title="Cancelar"
                        onClick={() => void run(() => adminApi.cancelInvitation(slug, inv.email), `Invitación de ${inv.email} cancelada`)}
                      >
                        <Icon name="x" size={15} />
                      </Button>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
      </section>
    </div>
  );
}

function OrgProjects({ slug, canWrite, onChanged }: { slug: string; canWrite: boolean; onChanged: () => void }) {
  const state = useAsync(() => adminApi.projects(slug), [slug]);
  const toast = useToast();
  const [moving, setMoving] = useState<{ slug: string; name: string } | null>(null);
  const [name, setName] = useState("");
  const [platform, setPlatform] = useState<Platform>("python");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const project = await adminApi.createProject(slug, name.trim(), platform);
      toast.success(`Proyecto «${project.name}» creado. Su DSN lo ven las personas de la organización en los ajustes del proyecto.`);
      setName("");
      state.reload();
      onChanged();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={4} />;
  return (
    <div className="grid gap-4">
      <section className="panel console-panel" aria-label="Proyectos">
        {state.data.length === 0 ? (
          <p className="muted small console-empty">Esta organización todavía no tiene proyectos.</p>
        ) : (
          <ul className="console-projects">
            {state.data.map((p) => (
              <li key={p.slug}>
                <PlatformIcon platform={p.platform} size={30} />
                <div className="console-who">
                  <span className="console-who-name">{p.name}</span>
                  <span className="muted small">
                    <span className="mono">{p.slug}</span> · {platformInfo(p.platform).label} · creado <RelTime value={p.createdAt} />
                  </span>
                </div>
                {canWrite && (
                  <div className="console-project-actions">
                    <Button type="button" variant="outline" size="sm" onClick={() => setMoving(p)}>
                      <Icon name="arrowRightLeft" size={14} /> Transferir…
                    </Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
      {canWrite && (
        <section className="panel console-panel" aria-labelledby="admin-new-project">
          <h2 id="admin-new-project" className="console-title">
            Crear un proyecto en esta organización
          </h2>
          <form className="console-new-project" onSubmit={create}>
            <Field label="Nombre" htmlFor="admin-project-name">
              <Input id="admin-project-name" required maxLength={100} placeholder="Tienda" value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
            <Field label="Plataforma" htmlFor="admin-project-platform">
              <NativeSelect id="admin-project-platform" value={platform} onChange={(e) => setPlatform(e.target.value as Platform)}>
                {PLATFORMS.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}
                  </option>
                ))}
              </NativeSelect>
            </Field>
            <Button type="submit" disabled={busy || !name.trim()}>
              {busy ? <Spinner size={14} /> : <Icon name="plus" size={15} />} Crear proyecto
            </Button>
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
          </form>
        </section>
      )}
      {moving && (
        <TransferProjectDialog
          open={!!moving}
          onOpenChange={(o) => !o && setMoving(null)}
          org={slug}
          project={moving}
          onDone={() => {
            state.reload();
            onChanged();
          }}
        />
      )}
    </div>
  );
}

function OrgPolicy({ slug, canWrite, onChanged }: { slug: string; canWrite: boolean; onChanged: () => void }) {
  const state = useAsync(() => adminApi.policy(slug), [slug]);
  const toast = useToast();
  const [days, setDays] = useState<string | null>(null);
  const [domains, setDomains] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={3} />;
  const policy = state.data;
  const daysValue = days ?? (policy.minRetentionDays === null ? "" : String(policy.minRetentionDays));
  const domainsValue = domains ?? policy.allowedDomains.join(", ");
  const save = async (body: Parameters<typeof adminApi.updatePolicy>[1]) => {
    setBusy(true);
    try {
      await adminApi.updatePolicy(slug, body);
      toast.success("Política guardada");
      setDays(null);
      setDomains(null);
      state.reload();
      onChanged();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="panel console-panel console-policy" aria-label="Política">
      <div className="console-policy-row">
        <div>
          <Label htmlFor="admin-managed" className="console-who-name">
            Aviso «Plataforma administrada por Pattern»
          </Label>
          <p className="muted small">Se muestra al cliente en configuración, miembros, seguridad y auditoría.</p>
        </div>
        <Switch id="admin-managed" checked={policy.managedByPattern} disabled={!canWrite || busy} onCheckedChange={(v) => void save({ managedByPattern: v })} />
      </div>
      <form
        className="console-policy-row"
        onSubmit={(e) => {
          e.preventDefault();
          void save({ minRetentionDays: daysValue.trim() ? Number(daysValue) : null });
        }}
      >
        <div>
          <Label htmlFor="admin-min-retention" className="console-who-name">
            Retención mínima (días)
          </Label>
          <p className="muted small">El cliente puede subir la retención de sus datos, nunca bajarla de este mínimo. Vacío = la de cada tipo de dato.</p>
        </div>
        <div className="flex items-center gap-2">
          <Input id="admin-min-retention" type="number" min={1} max={3650} className="w-28" disabled={!canWrite} value={daysValue} onChange={(e) => setDays(e.target.value)} />
          {canWrite && (
            <Button type="submit" variant="outline" disabled={busy || days === null}>
              Guardar
            </Button>
          )}
        </div>
      </form>
      <form
        className="console-policy-row"
        onSubmit={(e) => {
          e.preventDefault();
          const list = domainsValue
            .split(/[\s,;]+/)
            .map((d) => d.trim())
            .filter(Boolean);
          void save({ allowedDomains: list });
        }}
      >
        <div>
          <Label htmlFor="admin-domains" className="console-who-name">
            Dominios propios de la organización
          </Label>
          <p className="muted small">
            Quien entra con un correo verificado de estos dominios se une solo, con el rol de abajo. No se aceptan correos públicos (gmail.com,
            outlook.com…): a esas personas invítalas.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Input id="admin-domains" className="w-64" placeholder="pepitostore.com" disabled={!canWrite} value={domainsValue} onChange={(e) => setDomains(e.target.value)} />
          <NativeSelect
            aria-label="Rol al unirse por dominio"
            className="w-40"
            disabled={!canWrite || busy}
            value={policy.domainDefaultRole}
            onChange={(e) => void save({ domainDefaultRole: e.target.value as "viewer" | "member" })}
          >
            <option value="viewer">Solo lectura</option>
            <option value="member">Developer</option>
          </NativeSelect>
          {canWrite && (
            <Button type="submit" variant="outline" disabled={busy || domains === null}>
              Guardar
            </Button>
          )}
        </div>
      </form>
    </section>
  );
}

// --- platform people, administration audit ----------------------------------------------------

function PlatformPeople() {
  const state = useAsync(() => adminApi.people(), []);
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={3} />;
  const command = `cd /var/www/html/warden/backend && set -a && . ./.env && set +a && venv/bin/python ${state.data.grantCommand}`;
  return (
    <div className="grid gap-4">
      <section className="panel console-panel" aria-label="Personas de la plataforma">
        <ul className="console-people">
          {state.data.people.map((p) => (
            <li key={p.userId}>
              <Avatar name={p.name} email={p.email} picture={p.picture ?? ""} size={34} />
              <div className="console-who">
                <span className="console-who-name">{p.name || p.email}</span>
                <span className="muted small">{p.email}</span>
              </div>
              <Badge variant="outline" className="platform-tag">
                <Icon name="lock" size={12} /> {PLATFORM_ROLE_LABEL[p.platformRole]}
              </Badge>
            </li>
          ))}
        </ul>
      </section>
      <section className="panel console-panel" aria-labelledby="admin-grant">
        <h2 id="admin-grant" className="console-title">
          Dar o quitar un rol de plataforma
        </h2>
        <p className="muted small">
          No se hace desde la web: se corre en el servidor, como <code>admin</code>, y queda en esta auditoría. <strong>admin</strong> ve y cambia
          todo; <strong>supervisor</strong> solo lee; <strong>manager</strong> administra organizaciones y personas sin ver datos. Para quitarlo:{" "}
          <code>revoke &lt;correo&gt;</code>.
        </p>
        <div className="console-command">
          <code>{command}</code>
          <CopyButton text={command} label="Copiar comando" compact />
        </div>
      </section>
    </div>
  );
}

function AdminAudit() {
  const [page, setPage] = useState(1);
  const state = useAsync(() => adminApi.audit(page), [page]);
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={5} />;
  const { results, pages } = state.data;
  return (
    <section className="panel console-panel" aria-label="Auditoría de administración">
      <p className="muted small console-audit-note">Solo acciones de administración: organizaciones, personas, proyectos, políticas y roles de plataforma.</p>
      {results.length === 0 ? (
        <p className="muted small console-empty">Todavía no hay acciones de administración.</p>
      ) : (
        <ul className="console-audit">
          {results.map((e) => (
            <li key={e.id}>
              <span className="console-who-name">{e.actionLabel}</span>
              <span className="muted small">
                {e.organization ? `${e.organization.name} · ` : "Plataforma · "}
                {e.targetLabel || "—"}
                {typeof e.data?.from === "string" && typeof e.data?.to === "string" ? ` · ${e.data.from} → ${e.data.to}` : ""}
              </span>
              <span className="small">
                {e.actor?.email ?? e.actorLabel ?? "Sistema"}
                {e.actorPlatform && <span className="muted"> · {PLATFORM_ROLE_LABEL[e.actorPlatform as keyof typeof PLATFORM_ROLE_LABEL] ?? e.actorPlatform}</span>}
              </span>
              <RelTime value={e.createdAt} className="muted small" />
            </li>
          ))}
        </ul>
      )}
      {pages > 1 && (
        <nav className="pager" aria-label="Paginación">
          <span className="muted small">
            Página {page} de {pages}
          </span>
          <div className="pager-btns">
            <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
              Anterior
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={page >= pages} onClick={() => setPage(page + 1)}>
              Siguiente
            </Button>
          </div>
        </nav>
      )}
    </section>
  );
}
