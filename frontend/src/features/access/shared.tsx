import { Link } from "react-router-dom";
import { Icon, type IconName } from "../../components/Icon";
import { EmptyState } from "../../components/ui";
import { ROLE_LABEL } from "../../components/ui";
import { Button } from "../../components/ui/button";
import { api, type Role } from "../../api";
import { useOrg } from "../../session";
import { useAsync } from "../../lib/hooks";
import type { TeamRole } from "./api";

export function TeamRoleBadge({ role, mine = false }: { role: TeamRole; mine?: boolean }) {
  const label = role === "admin" ? "Admin del equipo" : "Miembro";
  return (
    <span className={`role-badge ${role === "admin" ? "role-admin" : ""}`} title={mine ? "Tu rol en este equipo" : undefined}>
      {mine && role === "member" ? "Tu equipo" : label}
    </span>
  );
}

/** Explains whether teams currently restrict project visibility. */
export function OpenMembershipNote({ open, admin }: { open: boolean; admin: boolean }) {
  const { org } = useOrg();
  if (!open) {
    return (
      <p className="access-note is-closed">
        <Icon name="shield" size={15} />
        <span>
          <strong>Acceso por equipos.</strong> Los miembros sólo ven los proyectos de sus equipos. Administradores y propietarios ven
          todos.
        </span>
      </p>
    );
  }
  return (
    <p className="access-note">
      <Icon name="eye" size={15} />
      <span>
        <strong>Acceso abierto.</strong> Todos los miembros ven todos los proyectos; los equipos todavía no restringen nada.{" "}
        {admin && (
          <Link className="link" to={`/${org.slug}/settings/security#acceso`}>
            Cambiar en Seguridad
          </Link>
        )}
      </span>
    </p>
  );
}

// ---------------------------------------------------------------- Roles (A8)

/** What each organization role can do, in plain words. Covers main's full role set (viewer → owner). */
export const ROLE_INFO: Record<Role, { icon: IconName; summary: string; can: string[] }> = {
  viewer: {
    icon: "eye",
    summary: "Mira, pero no cambia nada.",
    can: ["Ver proyectos, errores, logs y paneles", "Ideal para soporte, negocio o auditores"],
  },
  member: {
    icon: "code",
    summary: "Trabaja los issues día a día.",
    can: ["Todo lo de Solo lectura", "Marcar corregidos, asignar y comentar issues"],
  },
  admin: {
    icon: "settings",
    summary: "Además configura la organización.",
    can: ["Todo lo de Developer", "Proyectos, claves, alertas e integraciones", "Invitar y quitar miembros"],
  },
  owner: {
    icon: "shield",
    summary: "Control total.",
    can: ["Todo lo de Administrador", "SSO, SCIM y otros propietarios", "Transferir la propiedad"],
  },
};

/** One-line explanation of a role, used in toasts and hints. */
export function roleSentence(role: Role): string {
  const info = ROLE_INFO[role];
  const can = role === "viewer" ? info.can.slice(0, 1) : info.can.slice(1);
  return `${ROLE_LABEL[role]}: ${can.join(", ").toLowerCase()}.`;
}

/**
 * A8: choosing a role explains it. A radio group of cards (native radios: arrow keys move the choice); each card
 * says what the role can do, so nobody has to guess what "Administrador" means.
 */
export function RolePicker({
  name,
  value,
  onChange,
  roles,
  label = "Rol",
}: {
  name: string;
  value: Role;
  onChange: (r: Role) => void;
  roles: Role[];
  label?: string;
}) {
  return (
    <fieldset className="role-picker">
      <legend className="field-label">{label}</legend>
      <div className="role-picker-grid">
        {roles.map((r) => {
          const info = ROLE_INFO[r];
          const id = `${name}-${r}`;
          return (
            <label key={r} htmlFor={id} className={`role-card${value === r ? " is-on" : ""}`}>
              <input
                id={id}
                type="radio"
                name={name}
                value={r}
                checked={value === r}
                onChange={() => onChange(r)}
                className="role-card-radio"
                aria-describedby={`${id}-desc`}
              />
              <span className="role-card-head">
                <Icon name={info.icon} size={15} />
                <span className="role-card-name">{ROLE_LABEL[r]}</span>
                <span className="role-card-check" aria-hidden="true">
                  <Icon name="check" size={12} />
                </span>
              </span>
              <span className="role-card-sum">{info.summary}</span>
              <ul className="role-card-can" id={`${id}-desc`}>
                {info.can.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

// ---------------------------------------------------------------- N3: permission states

/**
 * "This section is for admins": what happened (your role), who can help (the org's admins and owners, with a mail
 * link) and a way out. Replaces a bare "Sin acceso" error on admin-only pages.
 */
export function AdminOnlyState({ what }: { what: string }) {
  const { org, role } = useOrg();
  const members = useAsync(() => api.members(org.slug), [org.slug]);
  const admins = (members.data?.members ?? [])
    .filter((m) => (m.role === "owner" || m.role === "admin") && !m.expired && !m.platformManaged)
    .sort((a, b) => (a.role === b.role ? 0 : a.role === "owner" ? -1 : 1))
    .slice(0, 3);
  return (
    <EmptyState
      icon="lock"
      title="Esta sección es para administradores"
      action={
        <Button asChild variant="outline" size="sm">
          <Link to={`/${org.slug}/settings`}>
            <Icon name="chevronLeft" size={14} /> Volver a Organización
          </Link>
        </Button>
      }
    >
      <p>
        Tu rol en {org.name} es <strong>{ROLE_LABEL[role] ?? role}</strong>, y {what} solo la ven administradores y propietarios.
        {admins.length > 0 ? " Si necesitas acceso, pídeselo a:" : " Si necesitas acceso, pídeselo a un administrador de la organización."}
      </p>
      {admins.length > 0 && (
        <ul className="access-askers">
          {admins.map((m) => (
            <li key={m.userId}>
              <a className="link" href={`mailto:${m.email}?subject=${encodeURIComponent(`Acceso en Warden (${org.name})`)}`}>
                {m.name || m.email}
              </a>{" "}
              <span className="muted small">· {ROLE_LABEL[m.role].toLowerCase()}</span>
            </li>
          ))}
        </ul>
      )}
    </EmptyState>
  );
}
