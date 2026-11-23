import { useRef, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import { useOrg } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { EmptyState, ErrorState, LoadingBlock, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useToast } from "../../components/feedback";
import { LoadSwap, Stagger } from "../../components/motion";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { SettingsCard } from "../../pages/ProjectSettings";
import { accessApi } from "./api";
import { OrgSettingsNav } from "./OrgSettingsNav";
import { OpenMembershipNote, TeamRoleBadge } from "./shared";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";

export function TeamsPage() {
  const { org, role } = useOrg();
  useDocumentTitle(`Equipos · ${org.name}`);
  const admin = isAdmin(role);
  const navigate = useNavigate();
  const toast = useToast();
  const teams = useAsync(() => accessApi.teams(org.slug), [org.slug]);
  const security = useAsync(() => (admin ? accessApi.security(org.slug) : Promise.resolve(null)), [org.slug, admin]);
  const [name, setName] = useState("");
  const nameRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const team = await accessApi.createTeam(org.slug, name.trim());
      toast.success(`Equipo ${team.name} creado`);
      navigate(`/${org.slug}/settings/teams/${team.slug}`);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <div className="page page-narrow">
      <PageHeader
        title="Equipos"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: "Organización", to: `/${org.slug}/settings` }, { label: "Equipos" }]}
        description="Agrupa a las personas por área (por ejemplo, Backend o Producto) y decide qué proyectos ve cada equipo."
      />
      <OrgSettingsNav />
      <div className="settings-content">
        {security.data && <OpenMembershipNote open={security.data.openMembership} admin={admin} />}
        <SettingsCard
          id="equipos"
          title="Equipos de la organización"
          description="Agrupa a las personas por área y decide qué proyectos ve cada equipo."
        >
          {admin && (
            <form className="inline-form access-create" onSubmit={create}>
              <label htmlFor="team-name" className="sr-only">
                Nombre del equipo
              </label>
              <Input
                ref={nameRef}
                id="team-name"
                placeholder="Nombre del equipo, p. ej. Plataforma web"
                value={name}
                onChange={(e) => setName(e.target.value)}
                maxLength={100}
                required
              />
              <Button type="submit" disabled={busy || !name.trim()}>
                {busy ? <Spinner size={14} /> : <Icon name="plus" size={15} />} Crear equipo
              </Button>
            </form>
          )}
          {error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
          {teams.error && !teams.data && <ErrorState message={teams.error} onRetry={teams.reload} />}
          <LoadSwap loading={!teams.data && !teams.error} skeleton={<LoadingBlock rows={3} />}>
          {teams.data && teams.data.length === 0 && (
            <EmptyState
              icon="users"
              title={admin ? "Organiza a las personas por equipo" : "Aún no hay equipos"}
              steps={
                admin
                  ? [
                      <>
                        <strong>Crea un equipo</strong> con el nombre de un área, p. ej. «Plataforma web» o «Móvil».
                      </>,
                      <>
                        <strong>Suma a sus miembros</strong>; quien administra el equipo puede sumar a otros.
                      </>,
                      <>
                        <strong>Asígnale proyectos.</strong> Con el acceso por equipos activo en Seguridad, cada persona ve solo los
                        proyectos de sus equipos.
                      </>,
                    ]
                  : undefined
              }
              action={
                admin ? (
                  <Button type="button" onClick={() => nameRef.current?.focus()}>
                    <Icon name="plus" size={15} /> Crear el primer equipo
                  </Button>
                ) : undefined
              }
            >
              {admin
                ? "Los equipos agrupan personas y deciden qué proyectos ve cada una. Por ahora, todos los miembros ven todo."
                : "Un administrador puede crearlos para organizar quién ve cada proyecto. Mientras tanto, ves los proyectos de la organización según tu rol."}
            </EmptyState>
          )}
          {teams.data && teams.data.length > 0 && (
            <Stagger as="ul" className="access-list">
              {teams.data.map((t) => (
                <li key={t.id}>
                  <Link to={`/${org.slug}/settings/teams/${t.slug}`} className="access-row access-row-link">
                    <span className="access-team-tile" aria-hidden="true">
                      {t.name.slice(0, 1).toUpperCase()}
                    </span>
                    <span className="access-row-main">
                      <span className="access-row-title">
                        {t.name} {t.myRole && <TeamRoleBadge role={t.myRole} mine />}
                        {t.externalId && (
                          <span className="tag-pill" title="Sincronizado por SCIM">
                            SCIM
                          </span>
                        )}
                      </span>
                      <span className="muted small">
                        {t.memberCount} {t.memberCount === 1 ? "miembro" : "miembros"} · {t.projectCount}{" "}
                        {t.projectCount === 1 ? "proyecto" : "proyectos"}
                      </span>
                    </span>
                    <Icon name="chevronRight" size={16} />
                  </Link>
                </li>
              ))}
            </Stagger>
          )}
          </LoadSwap>
        </SettingsCard>
      </div>
    </div>
  );
}
