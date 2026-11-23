import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { errorMessage } from "../../api";
import { useOrg, useProject } from "../../session";
import { ErrorState, LoadingBlock, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useToast } from "../../components/feedback";
import { useAsync } from "../../lib/hooks";
import { SettingsCard } from "../../pages/ProjectSettings";
import { accessApi } from "./api";
import { Button, buttonVariants } from "../../components/ui/button";
import { NativeSelect } from "../../components/ui/native-select";

/** "Equipos con acceso" card of the project settings page. */
export function ProjectTeamsSection({ admin }: { admin: boolean }) {
  const { org } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const state = useAsync(() => accessApi.projectTeams(org.slug, project.slug), [org.slug, project.slug]);
  const allTeams = useAsync(() => (admin ? accessApi.teams(org.slug) : Promise.resolve([])), [org.slug, admin]);
  const [team, setTeam] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  const linked = new Set(state.data?.teams.map((t) => t.slug) ?? []);
  const candidates = (allTeams.data ?? []).filter((t) => !linked.has(t.slug));

  const add = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("add");
    try {
      await accessApi.addTeamProject(org.slug, team, project.slug);
      setTeam("");
      state.reload();
      toast.success("Equipo con acceso agregado");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const restore = async (slug: string, name: string) => {
    try {
      await accessApi.addTeamProject(org.slug, slug, project.slug);
      state.reload();
      toast.info(`${name} vuelve a tener acceso`);
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const remove = async (slug: string) => {
    const name = state.data?.teams.find((t) => t.slug === slug)?.name ?? slug;
    setBusy(slug);
    try {
      await accessApi.removeTeamProject(org.slug, slug, project.slug);
      state.setData((prev) => (prev ? { ...prev, teams: prev.teams.filter((t) => t.slug !== slug) } : prev!));
      toast.success(`${name} ya no tiene acceso a ${project.name}`, { action: { label: "Deshacer", onClick: () => void restore(slug, name) } });
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <SettingsCard id="equipos" title="Equipos con acceso" description="Con el acceso por equipos, sólo estos equipos (y los administradores) ven el proyecto.">
      {state.error && !state.data && <ErrorState message={state.error} onRetry={state.reload} />}
      {!state.data && !state.error && <LoadingBlock rows={2} />}
      {state.data && (
        <>
          {state.data.openMembership && (
            <p className="access-note">
              <Icon name="eye" size={15} />
              <span>
                El acceso abierto está activo: todos los miembros de {org.name} ven este proyecto. Los equipos se aplican cuando se desactiva
                en Seguridad.
              </span>
            </p>
          )}
          {state.data.teams.length === 0 ? (
            <p className="muted small access-empty">
              Ningún equipo tiene acceso. {state.data.openMembership ? "" : "Sólo administradores y propietarios lo ven."}
            </p>
          ) : (
            <ul className="access-list">
              {state.data.teams.map((t) => (
                <li key={t.id} className="access-row">
                  <span className="access-team-tile" aria-hidden="true">
                    {t.name.slice(0, 1).toUpperCase()}
                  </span>
                  <span className="access-row-main">
                    <Link to={`/${org.slug}/settings/teams/${t.slug}`} className="access-row-title link">
                      {t.name}
                    </Link>
                    <span className="muted small">
                      {t.memberCount} {t.memberCount === 1 ? "miembro" : "miembros"}
                    </span>
                  </span>
                  {admin && (
                    <Button type="button" variant="ghost" size="sm" className="text-destructive hover:bg-danger-soft hover:text-destructive" disabled={busy === t.slug} onClick={() => remove(t.slug)}>
                      {busy === t.slug && <Spinner size={14} />} Quitar acceso
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {admin && (
            <form className="inline-form access-create" onSubmit={add}>
              <label htmlFor="pt-team" className="sr-only">
                Equipo
              </label>
              <NativeSelect id="pt-team" value={team} onChange={(e) => setTeam(e.target.value)} required>
                <option value="">
                  {allTeams.data && allTeams.data.length === 0
                    ? "Aún no hay equipos"
                    : candidates.length
                      ? "Elige un equipo"
                      : "Todos los equipos ya tienen acceso"}
                </option>
                {candidates.map((t) => (
                  <option key={t.id} value={t.slug}>
                    {t.name}
                  </option>
                ))}
              </NativeSelect>
              <Button type="submit" variant="outline" disabled={busy === "add" || !team}>
                {busy === "add" ? <Spinner size={14} /> : <Icon name="plus" size={15} />} Dar acceso
              </Button>
              <Link to={`/${org.slug}/settings/teams`} className={buttonVariants({ variant: "ghost" })}>
                Gestionar equipos
              </Link>
            </form>
          )}
        </>
      )}
    </SettingsCard>
  );
}
