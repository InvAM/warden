import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, errorMessage, isAdmin } from "../../api";
import { useMe, useOrg, useCanWrite } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { NotFoundPanel } from "../../layout/guards";
import { Avatar, EmptyState, ErrorState, Field, LoadingBlock, PlatformIcon, RelTime, RoleBadge, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useConfirm, useToast } from "../../components/feedback";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { SettingsCard } from "../../pages/ProjectSettings";
import { accessApi, type TeamDetail, type TeamMember, type TeamRole } from "./api";
import { OrgSettingsNav } from "./OrgSettingsNav";
import { TeamRoleBadge } from "./shared";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { Kpi, KpiRow } from "../../components/Kpi";
import { SectionTabs } from "../../components/SectionTabs";

export function TeamDetailPage() {
  const { org } = useOrg();
  const { team: slug = "" } = useParams();
  const team = useAsync(() => accessApi.team(org.slug, slug), [org.slug, slug]);
  useDocumentTitle(team.data ? `${team.data.name} · Equipos` : "Equipo");

  if (team.errorStatus === 404) {
    return <NotFoundPanel title="Equipo no encontrado" body="No existe o fue eliminado." />;
  }
  return (
    <div className="page page-narrow">
      <PageHeader
        title={team.data?.name ?? "Equipo"}
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: "Organización", to: `/${org.slug}/settings` },
          { label: "Equipos", to: `/${org.slug}/settings/teams` },
          { label: team.data?.name ?? slug },
        ]}
        description="Miembros del equipo y los proyectos que pueden ver."
      />
      <OrgSettingsNav />
      {team.error && !team.data && <ErrorState message={team.error} onRetry={team.reload} />}
      {!team.data && !team.error && <LoadingBlock rows={6} />}
      {team.data && <TeamBody team={team.data} setTeam={(t) => team.setData(t)} />}
    </div>
  );
}

function TeamBody({ team, setTeam }: { team: TeamDetail; setTeam: (t: TeamDetail) => void }) {
  const { org, role } = useOrg();
  const orgAdmin = isAdmin(role);
  const canManageMembers = orgAdmin || (useCanWrite() && team.myRole === "admin");
  const admins = team.members.filter((m) => m.role === "admin").length;
  return (
    <>
      <KpiRow>
        <Kpi label="Miembros" value={team.members.length} hint={admins ? `${admins} admin${admins === 1 ? "" : "s"} del equipo` : undefined} />
        <Kpi label="Proyectos que ve" value={team.projects.length} hint={team.projects.map((p) => p.name).join(", ") || undefined} />
      </KpiRow>
      {!orgAdmin && !canManageMembers && (
        <p className="muted small mb-4">Sólo administradores de {org.name} o del equipo pueden cambiar sus miembros.</p>
      )}
      <SectionTabs
        nested
        label="Secciones del equipo"
        tabs={[
          { id: "miembros", label: "Miembros", icon: "users", content: <MembersCard team={team} setTeam={setTeam} canManage={canManageMembers} /> },
          { id: "proyectos", label: "Proyectos", icon: "box", content: <ProjectsCard team={team} setTeam={setTeam} canManage={orgAdmin} /> },
          ...(orgAdmin
            ? [
                {
                  id: "ajustes",
                  label: "Ajustes",
                  icon: "settings" as const,
                  aliases: ["peligro", "general"],
                  content: (
                    <>
                      <GeneralCard team={team} setTeam={setTeam} />
                      <DeleteCard team={team} />
                    </>
                  ),
                },
              ]
            : []),
        ]}
      />
    </>
  );
}

function GeneralCard({ team, setTeam }: { team: TeamDetail; setTeam: (t: TeamDetail) => void }) {
  const { org } = useOrg();
  const toast = useToast();
  const [name, setName] = useState(team.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => setName(team.name), [team.name]);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setTeam(await accessApi.renameTeam(org.slug, team.slug, name.trim()));
      toast.success("Nombre actualizado");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <SettingsCard id="general" title="General">
      <form className="form-grid" onSubmit={save}>
        <Field label="Nombre del equipo" htmlFor="t-name" hint={<>Identificador: <code>{team.slug}</code></>}>
          <Input id="t-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={100} required />
        </Field>
        {team.externalId && (
          <p className="muted small">
            <Icon name="refresh" size={13} /> Sincronizado desde el proveedor de identidad (SCIM). Los cambios pueden sobrescribirse.
          </p>
        )}
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        <div className="form-actions">
          <Button type="submit" disabled={busy || !name.trim() || name.trim() === team.name}>
            {busy && <Spinner size={14} />} Guardar
          </Button>
        </div>
      </form>
    </SettingsCard>
  );
}

function MembersCard({ team, setTeam, canManage }: { team: TeamDetail; setTeam: (t: TeamDetail) => void; canManage: boolean }) {
  const { org } = useOrg();
  const me = useMe();
  const toast = useToast();
  const confirm = useConfirm();
  const orgMembers = useAsync(() => (canManage ? api.members(org.slug) : Promise.resolve(null)), [org.slug, canManage]);
  const [userId, setUserId] = useState("");
  const [newRole, setNewRole] = useState<TeamRole>("member");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const inTeam = useMemo(() => new Set(team.members.map((m) => m.userId)), [team.members]);
  const candidates = (orgMembers.data?.members ?? []).filter((m) => !inTeam.has(m.userId));

  const add = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("add");
    setError(null);
    try {
      setTeam(await accessApi.addTeamMember(org.slug, team.slug, Number(userId), newRole));
      setUserId("");
      setNewRole("member");
      toast.success("Miembro agregado al equipo");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const changeRole = async (m: TeamMember, next: TeamRole, undoable = true) => {
    const prev = m.role;
    setBusy(`m${m.userId}`);
    try {
      const updated = await accessApi.setTeamMemberRole(org.slug, team.slug, m.userId, next);
      setTeam(updated);
      const who = m.name || m.email;
      toast.success(
        next === "admin" ? `${who} ahora administra ${team.name}` : `${who} ahora es miembro de ${team.name}`,
        undoable && m.userId !== me.user.id
          ? { action: { label: "Deshacer", onClick: () => void changeRole({ ...m, role: next }, prev, false) } }
          : undefined,
      );
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (m: TeamMember) => {
    const self = m.userId === me.user.id;
    const ok = await confirm({
      title: self ? `¿Salir de ${team.name}?` : `¿Quitar a ${m.name || m.email} del equipo?`,
      body: "Si el acceso por equipos está activo, dejará de ver los proyectos de este equipo.",
      confirmLabel: self ? "Salir del equipo" : "Quitar",
      danger: true,
    });
    if (!ok) return;
    setBusy(`m${m.userId}`);
    try {
      await accessApi.removeTeamMember(org.slug, team.slug, m.userId);
      setTeam({ ...team, members: team.members.filter((x) => x.userId !== m.userId), memberCount: team.memberCount - 1 });
      if (self) toast.success(`Saliste de ${team.name}`);
      else
        toast.success(`${m.name || m.email} ya no está en ${team.name}`, {
          action: {
            label: "Deshacer",
            onClick: () =>
              void accessApi
                .addTeamMember(org.slug, team.slug, m.userId, m.role)
                .then((t) => {
                  setTeam(t);
                  toast.info(`${m.name || m.email} vuelve a ${team.name}`);
                })
                .catch((err) => toast.error(errorMessage(err))),
          },
        });
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <SettingsCard id="miembros" title="Miembros" description="Personas de la organización que forman parte del equipo.">
      {canManage && (
        <form className="invite-form" onSubmit={add}>
          <Field label="Persona" htmlFor="tm-user">
            <NativeSelect id="tm-user" value={userId} onChange={(e) => setUserId(e.target.value)} required>
              <option value="">{orgMembers.loading ? "Cargando…" : candidates.length ? "Elige un miembro" : "Todos ya están en el equipo"}</option>
              {candidates.map((m) => (
                <option key={m.userId} value={m.userId}>
                  {m.name ? `${m.name} · ${m.email}` : m.email}
                </option>
              ))}
            </NativeSelect>
          </Field>
          <Field label="Rol en el equipo" htmlFor="tm-role">
            <NativeSelect id="tm-role" value={newRole} onChange={(e) => setNewRole(e.target.value as TeamRole)}>
              <option value="member">Miembro</option>
              <option value="admin">Admin del equipo</option>
            </NativeSelect>
          </Field>
          <Button type="submit" disabled={busy === "add" || !userId}>
            {busy === "add" ? <Spinner size={14} /> : <Icon name="plus" size={15} />} Agregar
          </Button>
          <p className="field-hint invite-hint">Los admins del equipo pueden agregar y quitar miembros, pero no cambiar sus proyectos.</p>
          {error && (
            <p className="form-error invite-hint" role="alert">
              {error}
            </p>
          )}
        </form>
      )}
      {team.members.length === 0 ? (
        <EmptyState icon="users" title="El equipo no tiene miembros" />
      ) : (
        <ul className="member-list">
          {team.members.map((m) => {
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
                    {m.email} · {m.orgRole && <RoleBadge role={m.orgRole} />} · desde <RelTime value={m.joinedAt} />
                  </span>
                </div>
                <div className="member-role">
                  {canManage ? (
                    <>
                      <label htmlFor={`trole-${m.userId}`} className="sr-only">
                        Rol de {m.name || m.email} en el equipo
                      </label>
                      <NativeSelect
                        id={`trole-${m.userId}`}
                        size="sm"
                        value={m.role}
                        disabled={rowBusy}
                        onChange={(e) => changeRole(m, e.target.value as TeamRole)}
                      >
                        <option value="member">Miembro</option>
                        <option value="admin">Admin del equipo</option>
                      </NativeSelect>
                    </>
                  ) : (
                    <TeamRoleBadge role={m.role} />
                  )}
                </div>
                <div className="member-actions">
                  {rowBusy && <Spinner size={14} />}
                  {(canManage || self) && (
                    <Button type="button" variant="ghost" size="sm" className="text-destructive hover:bg-danger-soft hover:text-destructive" disabled={rowBusy} onClick={() => remove(m)}>
                      {self ? "Salir" : "Quitar"}
                    </Button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </SettingsCard>
  );
}

function ProjectsCard({ team, setTeam, canManage }: { team: TeamDetail; setTeam: (t: TeamDetail) => void; canManage: boolean }) {
  const { org, projects } = useOrg();
  const toast = useToast();
  const [project, setProject] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const linked = new Set(team.projects.map((p) => p.slug));
  const candidates = (projects.data ?? []).filter((p) => !linked.has(p.slug));

  const add = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("add");
    try {
      setTeam(await accessApi.addTeamProject(org.slug, team.slug, project));
      setProject("");
      toast.success("Proyecto agregado al equipo");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (slug: string) => {
    setBusy(slug);
    try {
      await accessApi.removeTeamProject(org.slug, team.slug, slug);
      const name = team.projects.find((p) => p.slug === slug)?.name ?? slug;
      setTeam({ ...team, projects: team.projects.filter((p) => p.slug !== slug), projectCount: team.projectCount - 1 });
      toast.success(`${team.name} ya no ve ${name}`, {
        action: {
          label: "Deshacer",
          onClick: () =>
            void accessApi
              .addTeamProject(org.slug, team.slug, slug)
              .then((t) => {
                setTeam(t);
                toast.info(`${team.name} vuelve a ver ${name}`);
              })
              .catch((err) => toast.error(errorMessage(err))),
        },
      });
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <SettingsCard id="proyectos" title="Proyectos" description="Con el acceso por equipos, los miembros del equipo ven estos proyectos.">
      {canManage && (
        <form className="inline-form access-create" onSubmit={add}>
          <label htmlFor="tp-project" className="sr-only">
            Proyecto
          </label>
          <NativeSelect id="tp-project" value={project} onChange={(e) => setProject(e.target.value)} required>
            <option value="">{candidates.length ? "Elige un proyecto" : "Todos los proyectos ya están en el equipo"}</option>
            {candidates.map((p) => (
              <option key={p.id} value={p.slug}>
                {p.name}
              </option>
            ))}
          </NativeSelect>
          <Button type="submit" disabled={busy === "add" || !project}>
            {busy === "add" ? <Spinner size={14} /> : <Icon name="plus" size={15} />} Dar acceso
          </Button>
        </form>
      )}
      {team.projects.length === 0 ? (
        <p className="muted small access-empty">Este equipo todavía no tiene proyectos.</p>
      ) : (
        <ul className="access-list">
          {team.projects.map((p) => (
            <li key={p.id} className="access-row">
              <PlatformIcon platform={p.platform} size={28} />
              <span className="access-row-main">
                <Link className="access-row-title link" to={`/${org.slug}/${p.slug}`}>
                  {p.name}
                </Link>
                <span className="muted small mono">{p.slug}</span>
              </span>
              {canManage && (
                <Button type="button" variant="ghost" size="sm" className="text-destructive hover:bg-danger-soft hover:text-destructive" disabled={busy === p.slug} onClick={() => remove(p.slug)}>
                  {busy === p.slug ? <Spinner size={14} /> : null} Quitar acceso
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </SettingsCard>
  );
}

function DeleteCard({ team }: { team: TeamDetail }) {
  const { org } = useOrg();
  const navigate = useNavigate();
  const confirm = useConfirm();
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  const destroy = async () => {
    const ok = await confirm({
      title: `¿Eliminar el equipo ${team.name}?`,
      body: "Sus miembros siguen en la organización, pero pierden el acceso que les daba este equipo.",
      confirmLabel: "Eliminar equipo",
      danger: true,
      requireText: team.slug,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await accessApi.deleteTeam(org.slug, team.slug);
      toast.success(`Equipo ${team.name} eliminado`);
      navigate(`/${org.slug}/settings/teams`, { replace: true });
    } catch (err) {
      toast.error(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <SettingsCard id="peligro" title="Zona de peligro" tone="danger">
      <div className="danger-row">
        <div>
          <strong>Eliminar este equipo</strong>
          <p className="muted small">
            {team.memberCount} {team.memberCount === 1 ? "miembro" : "miembros"} · {team.projectCount}{" "}
            {team.projectCount === 1 ? "proyecto" : "proyectos"}
          </p>
        </div>
        <Button type="button" variant="destructive" onClick={destroy} disabled={busy}>
          {busy ? <Spinner size={14} /> : <Icon name="trash" size={15} />} Eliminar equipo
        </Button>
      </div>
    </SettingsCard>
  );
}
