import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { api, errorMessage, isAdmin, isOwner, type Invitation, type Member, type MembersResponse, type Role } from "../api";
import { useMe, useOrg, useSession } from "../session";
import { PageHeader } from "../layout/AppShell";
import { Avatar, CopyButton, EmptyState, ErrorState, Field, LoadingBlock, RelTime, RoleBadge, ROLE_LABEL, Spinner } from "../components/ui";
import { Icon } from "../components/Icon";
import { useConfirm, useToast } from "../components/feedback";
import { SaveBar, useUnsavedChanges } from "../components/forms";
import { LoadSwap, Stagger } from "../components/motion";
import { useAsync, useDocumentTitle, type AsyncState } from "../lib/hooks";
import { SettingsCard } from "./ProjectSettings";
import { OrgSettingsNav } from "../features/access/OrgSettingsNav";
import { RolePicker, roleSentence } from "../features/access/shared";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { NativeSelect } from "../components/ui/native-select";
import { SectionTabs } from "../components/SectionTabs";
import {
  ExternalAccessFields,
  MemberAccessTags,
  MemberMenu,
  PlatformNote,
  PlatformPeopleSection,
  ReadOnlyNote,
  canTouchSeat,
  clientOwnerCount,
  roleOptions,
  usePlatformRole,
} from "../features/access/platform";
import type { MemberAccess } from "../api";

const ROLE_HINT: Record<Role, string> = {
  viewer: "Solo lectura: ve proyectos, errores, logs y paneles, pero no cambia nada.",
  member: "Developer: ve todo y trabaja los issues (marcar corregidos, asignar, comentar).",
  admin: "Además gestiona proyectos, claves, alertas y miembros.",
  owner: "Control total de la organización, incluidos otros propietarios.",
};

export function OrgSettingsPage() {
  const { org, role } = useOrg();
  const { refresh } = useSession();
  const toast = useToast();
  useDocumentTitle(`Configuración · ${org.name}`);
  const admin = isAdmin(role);
  const members = useAsync(() => api.members(org.slug), [org.slug]);

  // The name form lives at page level so an edit survives switching tabs, and the SaveBar (fixed to the
  // bottom of the viewport) stays reachable from any tab.
  const [name, setName] = useState(org.name);
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => setName(org.name), [org.name]);
  const dirty = admin && name.trim() !== org.name;
  const invalid = !name.trim();
  const { release } = useUnsavedChanges(dirty, { what: "el nombre de la organización" });

  const save = async () => {
    if (!dirty || invalid || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.updateOrg(org.slug, name.trim());
      release();
      await refresh();
      setTouched(false);
      toast.success("Nombre actualizado");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page page-narrow">
      <PageHeader
        title="Organización"
        description="Nombre, miembros y permisos de la organización. Equipos, seguridad, tokens e integraciones están en las pestañas."
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: "Organización" }]}
      />
      <OrgSettingsNav />
      <PlatformNote />
      <ReadOnlyNote />
      <SectionTabs
        nested
        label="Secciones de la organización"
        tabs={[
          { id: "miembros", label: "Miembros e invitaciones", icon: "users", content: <MembersCard members={members} /> },
          {
            id: "general",
            label: "General",
            icon: "settings",
            aliases: ["peligro"],
            content: (
              <>
                <GeneralCard
                  admin={admin}
                  name={name}
                  setName={setName}
                  touched={touched}
                  setTouched={setTouched}
                  onSubmit={(e) => {
                    e.preventDefault();
                    void save();
                  }}
                />
                <DangerCard members={members.data?.members} />
              </>
            ),
          },
        ]}
      />
      {admin && (
        <SaveBar
          dirty={dirty}
          onSave={() => void save()}
          busy={busy}
          canSave={!invalid}
          error={error}
          message="Cambiaste el nombre de la organización"
          onDiscard={() => {
            setName(org.name);
            setError(null);
            setTouched(false);
          }}
        />
      )}
    </div>
  );
}

function GeneralCard({
  admin,
  name,
  setName,
  touched,
  setTouched,
  onSubmit,
}: {
  admin: boolean;
  name: string;
  setName: (v: string) => void;
  touched: boolean;
  setTouched: (v: boolean) => void;
  onSubmit: (e: FormEvent) => void;
}) {
  const { org } = useOrg();
  const invalid = !name.trim();
  return (
    <SettingsCard id="general" title="General">
      <form onSubmit={onSubmit} className="form-grid" noValidate>
        <Field label="Nombre de la organización" htmlFor="o-name" hint={<>Dirección: <code>/{org.slug}</code></>}>
          <Input
            id="o-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            onBlur={() => setTouched(true)}
            disabled={!admin}
            required
            maxLength={80}
            aria-invalid={touched && invalid ? true : undefined}
            aria-describedby={touched && invalid ? "o-name-err" : undefined}
          />
          {touched && invalid && (
            <p className="field-error" id="o-name-err">
              <Icon name="alert" size={14} /> La organización necesita un nombre.
            </p>
          )}
        </Field>
        {!admin && <p className="muted small">Solo administradores y propietarios cambian el nombre.</p>}
      </form>
    </SettingsCard>
  );
}

function MembersCard({ members }: { members: AsyncState<MembersResponse> }) {
  const { org, role } = useOrg();
  const me = useMe();
  const { refresh } = useSession();
  const navigate = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const admin = isAdmin(role);
  const owner = isOwner(role);
  const platformRole = usePlatformRole();
  const [email, setEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<Role>("member");
  const [inviteAccess, setInviteAccess] = useState<MemberAccess>({});
  const [inviting, setInviting] = useState(false);
  const [inviteError, setInviteError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const list = members.data?.members ?? [];
  const invitations = members.data?.invitations ?? [];
  const ownerCount = clientOwnerCount(list);
  const isClientOwner = (m: Member) => m.role === "owner" && !m.isExternal && !m.platformManaged;
  const replaceMember = (updated: Member) =>
    members.setData((prev) => (prev ? { ...prev, members: prev.members.map((x) => (x.userId === updated.userId ? updated : x)) } : prev!));
  const inviteMessage = (inv: Invitation) =>
    `Te di acceso a ${org.name} en Warden como ${ROLE_LABEL[inv.role].toLowerCase()}. Entra con ${inv.email} en ${window.location.origin}/login`;

  const canEditRole = (m: Member) => {
    if (!admin || !canTouchSeat(m, platformRole)) return false;
    if (m.role === "owner" && !owner) return false;
    if (isClientOwner(m) && ownerCount <= 1) return false;
    return true;
  };
  const canRemove = (m: Member) => {
    if (!canTouchSeat(m, platformRole)) return false;
    const self = m.userId === me.user.id;
    if (self) return !(isClientOwner(m) && ownerCount <= 1);
    if (!admin) return false;
    if (m.role === "owner" && !owner) return false;
    return true;
  };

  const changeRole = async (m: Member, next: Role, { undoable = true }: { undoable?: boolean } = {}) => {
    if (next === m.role) return;
    const prevRole = m.role;
    const self = m.userId === me.user.id;
    if (self && next !== "owner") {
      const ok = await confirm({
        title: "¿Cambiar tu propio rol?",
        body: `Pasarás a ser ${ROLE_LABEL[next].toLowerCase()} y podrías perder acceso a algunas acciones.`,
        confirmLabel: "Cambiar mi rol",
      });
      if (!ok) return;
    }
    setBusy(`m${m.userId}`);
    try {
      const updated = await api.updateMember(org.slug, m.userId, next);
      replaceMember(updated);
      // A8: say what the new role means, and let a mis-click be undone (not for your own role: you may have
      // just lost the right to change it back).
      toast.success(
        `${updated.name || updated.email} ahora es ${ROLE_LABEL[updated.role].toLowerCase()}. ${roleSentence(updated.role)}`,
        undoable && !self ? { action: { label: "Deshacer", onClick: () => void changeRole(updated, prevRole, { undoable: false }) } } : undefined,
      );
      if (self) await refresh();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (m: Member) => {
    const self = m.userId === me.user.id;
    const ok = await confirm(
      self
        ? {
            title: `¿Salir de ${org.name}?`,
            body: "Perderás acceso a sus proyectos. Para volver tendrán que invitarte otra vez.",
            confirmLabel: "Salir de la organización",
            danger: true,
          }
        : {
            title: `¿Quitar a ${m.name || m.email}?`,
            body: "Perderá acceso a todos los proyectos de la organización.",
            confirmLabel: "Quitar miembro",
            danger: true,
          },
    );
    if (!ok) return;
    setBusy(`m${m.userId}`);
    try {
      await api.removeMember(org.slug, m.userId);
      if (self) {
        await refresh();
        toast.success(`Saliste de ${org.name}`);
        navigate("/", { replace: true });
        return;
      }
      members.setData((prev) => (prev ? { ...prev, members: prev.members.filter((x) => x.userId !== m.userId) } : prev!));
      toast.success(`${m.name || m.email} ya no es parte de ${org.name}`);
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const invite = async (e: FormEvent) => {
    e.preventDefault();
    setInviting(true);
    setInviteError(null);
    try {
      const access = inviteAccess.isExternal || inviteAccess.platformManaged ? inviteAccess : {};
      const res = await api.invite(org.slug, email.trim().toLowerCase(), inviteRole, access);
      if ("member" in res) {
        members.setData((prev) => (prev ? { ...prev, members: [...prev.members, res.member] } : prev!));
        toast.success(`${res.member.name || res.member.email} ya es parte de ${org.name}`);
      } else {
        members.setData((prev) =>
          prev ? { ...prev, invitations: [...prev.invitations.filter((i) => i.email !== res.invitation.email), res.invitation] } : prev!,
        );
        toast.success(`Invitación creada. ${res.invitation.email} tendrá acceso al iniciar sesión.`);
      }
      setEmail("");
      setInviteRole("member");
      setInviteAccess({});
    } catch (err) {
      setInviteError(errorMessage(err));
    } finally {
      setInviting(false);
    }
  };

  const reinvite = async (inv: Invitation) => {
    try {
      const access: MemberAccess =
        inv.isExternal || inv.platformManaged
          ? { isExternal: inv.isExternal, provider: inv.provider, expiresAt: inv.expiresAt, platformManaged: inv.platformManaged }
          : {};
      const res = await api.invite(org.slug, inv.email, inv.role, access);
      if ("invitation" in res) {
        members.setData((prev) =>
          prev ? { ...prev, invitations: [...prev.invitations.filter((i) => i.email !== res.invitation.email), res.invitation] } : prev!,
        );
      } else {
        members.setData((prev) => (prev ? { ...prev, members: [...prev.members, res.member] } : prev!));
      }
      toast.info(`Invitación de ${inv.email} restaurada`);
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  // Reversible, so no confirm dialog: cancel at once and offer Deshacer (re-creates the invitation).
  const revoke = async (inv: Invitation) => {
    setBusy(`i${inv.email}`);
    try {
      await api.deleteInvitation(org.slug, inv.email);
      members.setData((prev) => (prev ? { ...prev, invitations: prev.invitations.filter((i) => i.email !== inv.email) } : prev!));
      toast.success(`Invitación de ${inv.email} cancelada`, { action: { label: "Deshacer", onClick: () => void reinvite(inv) } });
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <SettingsCard
      id="miembros"
      title="Miembros"
      description={admin ? "Invita por correo. Si la persona ya usa Warden, entra de inmediato; si no, al iniciar sesión por primera vez." : undefined}
    >
      {members.error && !members.data && <ErrorState message={members.error} onRetry={members.reload} />}

      {admin && members.data && (
        <form className="invite-form" onSubmit={invite}>
          <Field label="Correo" htmlFor="inv-email">
            <Input
              id="inv-email"
              type="email"
              required
              autoComplete="off"
              placeholder="nombre@empresa.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </Field>
          <Button type="submit" disabled={inviting || !email.trim()}>
            {inviting ? <Spinner size={14} /> : <Icon name="mail" size={15} />} Invitar como {ROLE_LABEL[inviteRole].toLowerCase()}
          </Button>
          <div className="invite-hint">
            <RolePicker name="inv-role" value={inviteRole} onChange={setInviteRole} roles={roleOptions(owner)} />
          </div>
          <div className="invite-hint">
            <ExternalAccessFields value={inviteAccess} onChange={setInviteAccess} idPrefix="inv" />
          </div>
          {inviteError && (
            <p className="form-error invite-hint" role="alert">
              {inviteError}
            </p>
          )}
        </form>
      )}

      <LoadSwap loading={!members.data && !members.error} skeleton={<LoadingBlock rows={4} />}>
        {members.data && (
          <Stagger as="ul" className="member-list">
            {list.map((m) => {
              const self = m.userId === me.user.id;
              const rowBusy = busy === `m${m.userId}`;
              return (
                <li key={m.userId} className="member">
                  <Avatar name={m.name} email={m.email} picture={m.picture} size={36} />
                  <div className="member-who">
                    <span className="member-name">
                      {m.name || m.email.split("@")[0]} {self && <span className="you-tag">tú</span>}
                    </span>
                    <span className="muted small">
                      {m.email} · se unió <RelTime value={m.joinedAt} />
                    </span>
                    <MemberAccessTags member={m} />
                  </div>
                  <div className="member-role">
                    {canEditRole(m) ? (
                      <>
                        <label htmlFor={`role-${m.userId}`} className="sr-only">
                          Rol de {m.name || m.email}
                        </label>
                        <NativeSelect
                          id={`role-${m.userId}`}
                          size="sm"
                          value={m.role}
                          disabled={rowBusy}
                          onChange={(e) => changeRole(m, e.target.value as Role)}
                          aria-describedby={`role-hint-${m.userId}`}
                        >
                          {roleOptions(owner).map((r) => (
                            <option key={r} value={r}>
                              {ROLE_LABEL[r]}
                            </option>
                          ))}
                        </NativeSelect>
                        <span id={`role-hint-${m.userId}`} className="sr-only">
                          {ROLE_HINT[m.role]}
                        </span>
                      </>
                    ) : (
                      <span title={ROLE_HINT[m.role]}>
                        <RoleBadge role={m.role} />
                      </span>
                    )}
                  </div>
                  <div className="member-actions">
                    {rowBusy && <Spinner size={14} />}
                    {!self && (
                      <MemberMenu
                        member={m}
                        canEditAccess={admin && canTouchSeat(m, platformRole)}
                        canTransfer={owner && m.role !== "owner" && !m.isExternal && !m.platformManaged && !m.expired}
                        onUpdated={replaceMember}
                        onTransferred={members.reload}
                      />
                    )}
                    {canRemove(m) ? (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        className="text-destructive hover:bg-danger-soft hover:text-destructive"
                        disabled={rowBusy}
                        onClick={() => remove(m)}
                        aria-label={self ? undefined : `Quitar a ${m.name || m.email}`}
                      >
                        {self ? "Salir" : "Quitar"}
                      </Button>
                    ) : (
                      self &&
                      isClientOwner(m) && (
                        <span className="muted small" title="Nombra a otro propietario antes de salir.">
                          Único propietario
                        </span>
                      )
                    )}
                  </div>
                </li>
              );
            })}
          </Stagger>
        )}

        {members.data && (
          <div className="invitations">
            <h3 className="sub-title">Invitaciones pendientes</h3>
            {invitations.length > 0 && (
              <p className="muted small invitations-note">
                Warden no envía correos de invitación: la persona obtiene acceso en cuanto inicia sesión con ese correo. Copia el mensaje
                para avisarle.
              </p>
            )}
            {invitations.length === 0 ? (
              <p className="muted small">
                No hay invitaciones pendientes.{admin ? " Las que crees aparecen aquí hasta que la persona entre por primera vez." : ""}
              </p>
            ) : (
              <Stagger as="ul" className="member-list">
                {invitations.map((inv) => (
                  <li key={inv.email} className="member is-pending">
                    <span className="avatar avatar-fallback avatar-pending" style={{ width: 36, height: 36 }} aria-hidden="true">
                      <Icon name="mail" size={16} />
                    </span>
                    <div className="member-who">
                      <span className="member-name">{inv.email}</span>
                      <span className="muted small">
                        Invitado <RelTime value={inv.createdAt} /> · aún no ha iniciado sesión
                      </span>
                      <MemberAccessTags member={inv} />
                    </div>
                    <div className="member-role">
                      <RoleBadge role={inv.role} />
                    </div>
                    <div className="member-actions">
                      <CopyButton compact label={`Copiar mensaje de invitación para ${inv.email}`} text={inviteMessage(inv)} />
                      {admin && canTouchSeat(inv, platformRole) && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="text-destructive hover:bg-danger-soft hover:text-destructive"
                          disabled={busy === `i${inv.email}`}
                          onClick={() => revoke(inv)}
                          aria-label={`Cancelar invitación de ${inv.email}`}
                        >
                          Cancelar
                        </Button>
                      )}
                    </div>
                  </li>
                ))}
              </Stagger>
            )}
          </div>
        )}
        {members.data && <PlatformPeopleSection people={members.data.platform} />}
        {members.data && list.length === 0 && <EmptyState icon="users" title="Sin miembros" />}
      </LoadSwap>
    </SettingsCard>
  );
}

function DangerCard({ members }: { members: Member[] | undefined }) {
  const { org, role } = useOrg();
  const me = useMe();
  const { refresh } = useSession();
  const navigate = useNavigate();
  const confirm = useConfirm();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const owner = isOwner(role);
  const platformRole = usePlatformRole();
  const mine = members?.find((m) => m.userId === me.user.id);
  const lastOwner = !!mine && mine.role === "owner" && !mine.isExternal && !mine.platformManaged && clientOwnerCount(members ?? []) <= 1;

  const leave = async () => {
    const ok = await confirm({
      title: `¿Salir de ${org.name}?`,
      body: "Perderás acceso a sus proyectos. Para volver tendrán que invitarte otra vez.",
      confirmLabel: "Salir de la organización",
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await api.removeMember(org.slug, me.user.id);
      await refresh();
      toast.success(`Saliste de ${org.name}`);
      navigate("/", { replace: true });
    } catch (err) {
      toast.error(errorMessage(err));
      setBusy(false);
    }
  };

  const destroy = async () => {
    const ok = await confirm({
      title: `¿Eliminar ${org.name}?`,
      body: (
        <>
          Se borrarán todos sus proyectos, issues, eventos, claves y miembros. <strong>No se puede deshacer.</strong>
        </>
      ),
      confirmLabel: "Eliminar organización",
      danger: true,
      requireText: org.slug,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await api.deleteOrg(org.slug);
      await refresh();
      toast.success(`${org.name} eliminada`);
      navigate("/", { replace: true });
    } catch (err) {
      toast.error(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <SettingsCard id="peligro" title="Zona de peligro" tone="danger">
      <div className="danger-row">
        <div>
          <strong>Salir de la organización</strong>
          <p className="muted small">
            {lastOwner ? "Eres el único propietario. Nombra a otro propietario antes de salir." : "Dejarás de ver sus proyectos y alertas."}
          </p>
        </div>
        <Button type="button" variant="outline" onClick={leave} disabled={busy || lastOwner || !members}>
          <Icon name="logout" size={15} /> Salir
        </Button>
      </div>
      {owner && (
        <div className="danger-row">
          <div>
            <strong>Eliminar la organización</strong>
            <p className="muted small">
              {platformRole === "admin"
                ? "Se borran todos sus datos. Queda registrado en la auditoría de la plataforma."
                : "Solo Pattern (administrador de la plataforma) puede eliminarla, para que los datos sigan siendo verificables."}
            </p>
          </div>
          <Button type="button" variant="destructive" onClick={destroy} disabled={busy || platformRole !== "admin"}>
            {busy ? <Spinner size={14} /> : <Icon name="trash" size={15} />} Eliminar organización
          </Button>
        </div>
      )}
    </SettingsCard>
  );
}
