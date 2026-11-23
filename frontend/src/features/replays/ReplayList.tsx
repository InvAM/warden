import { Term } from "../../components/Term";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, errorMessage, isAdmin } from "../../api";
import { dsnOrPlaceholder, useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { Icon } from "../../components/Icon";
import { EmptyState, ErrorState, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { LoadSwap } from "../../components/motion";
import { useToast } from "../../components/feedback";
import { useAsync, useDebounced, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { absoluteTime } from "../../lib/time";
import { formatDuration, named, replaysApi, pageLabel, type ReplaySort } from "./api";
import { replaySnippet } from "./snippet";
import "./replays.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { FilterSelect } from "../../components/FilterSelect";
import { DataCard, DataCardList } from "../../components/DataCard";
import { MobileFold } from "../../components/MobileFold";
import { CheckboxInput } from "../../components/ui/checkbox";

const LIMIT = 25;
const SORTS: { id: ReplaySort; label: string }[] = [
  { id: "startedAt", label: "Más recientes" },
  { id: "oldest", label: "Más antiguas" },
  { id: "duration", label: "Más largas" },
  { id: "errors", label: "Con más errores" },
];

export function ReplayList() {
  const { org, role } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Grabaciones · ${project.name}`);
  const [params, setParams] = useSearchParams();
  const query = params.get("query") ?? "";
  const environment = params.get("environment") ?? "";
  const sort = (params.get("sort") as ReplaySort) || "startedAt";
  const errors = params.get("errors") === "true";
  const page = Math.max(1, Number(params.get("page")) || 1);

  const update = (patch: Record<string, string | number | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === "" || (k === "sort" && v === "startedAt") || (k === "page" && v === 1)) next.delete(k);
      else next.set(k, String(v));
    }
    if (!("page" in patch)) next.delete("page");
    setParams(next);
  };

  const [search, setSearch] = useState(query);
  const debounced = useDebounced(search, 400);
  useEffect(() => setSearch(query), [query]);
  useEffect(() => {
    if (debounced.trim() !== query) update({ query: debounced.trim() });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debounced]);

  const settings = useAsync(() => replaysApi.settings(org.slug, project.slug), [org.slug, project.slug]);
  const environments = useAsync(() => api.environments(org.slug, project.slug), [org.slug, project.slug]);
  const list = useAsync(
    () =>
      replaysApi.list(org.slug, project.slug, {
        query,
        environment,
        sort,
        errors: errors ? "true" : undefined,
        page,
        limit: LIMIT,
      }),
    [org.slug, project.slug, query, environment, sort, errors, page],
  );
  const data = list.data;
  const results = data?.results ?? [];
  const filtered = !!(query || environment || errors);
  const base = `/${org.slug}/${project.slug}`;
  const disabled = settings.data && !settings.data.enabled;
  const toast = useToast();
  const [enabling, setEnabling] = useState(false);
  const canEnable = settings.data?.canEdit ?? isAdmin(role);
  // A4: when there is nothing to show yet, the empty state IS the call to action (no separate banner, no filters).
  const firstRun = !!data && results.length === 0 && !filtered && !!(settings.data || settings.error);

  const enable = async () => {
    setEnabling(true);
    try {
      const next = await replaysApi.saveSettings(org.slug, project.slug, { enabled: true });
      settings.setData(next);
      toast.success("Grabaciones activadas. Las nuevas sesiones aparecerán aquí.");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setEnabling(false);
    }
  };
  const dropped =
    settings.data && settings.data.drops.total > 0
      ? `${formatCount(settings.data.drops.total)} segmentos descartados en ${settings.data.drops.days} días`
      : null;

  return (
    <div className="page page-wide">
      <PageHeader
        title="Grabaciones de sesión"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: project.name, to: base }, { label: "Grabaciones" }]}
        actions={
          <div className="flex flex-wrap gap-2">
            <Link to={`${base}/heatmaps`} className={buttonVariants({ variant: "outline", size: "sm" })}>
              <Icon name="flame" size={14} /> Mapas de calor
            </Link>
            <Link to={`${base}/replays/settings`} className={buttonVariants({ variant: "outline", size: "sm" })}>
              <Icon name="settings" size={14} /> Configuración
            </Link>
          </div>
        }
      >
        <p className="page-sub muted">
          Cada <Term k="replay">grabación</Term> reproduce lo que vio el usuario antes de un error: clics, navegación, mensajes de consola y
          peticiones. El texto, los campos y las imágenes llegan enmascarados por el SDK.
        </p>
      </PageHeader>

      {disabled && !firstRun && (
        <div className="callout rp-off" role="status">
          <Icon name="shield" size={16} />
          <span>
            Las grabaciones están <strong>desactivadas</strong> en este proyecto: Warden descarta todo lo que envíe el SDK
            {settings.data && settings.data.drops.total > 0
              ? ` (${formatCount(settings.data.drops.total)} segmentos en ${settings.data.drops.days} días)`
              : ""}
            . {isAdmin(role) ? <Link to={`${base}/replays/settings`}>Activarlas</Link> : "Un administrador puede activarlas."}
          </span>
        </div>
      )}

      {!firstRun && (
      <div className="issues-toolbar">
        <div className="filters">
          <div className="search-box">
            <Icon name="search" size={16} />
            <label htmlFor="replay-search" className="sr-only">
              Buscar grabaciones
            </label>
            <Input
              id="replay-search"
              type="search"
              className="h-[34px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0"
              placeholder="Buscar por URL, ID de grabación o ID de usuario"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") update({ query: search.trim() });
              }}
            />
          </div>
          <MobileFold
            count={[environment, errors ? "e" : ""].filter(Boolean).length}
            className="flex-wrap items-center gap-2 max-sm:w-full max-sm:flex-col max-sm:items-stretch"
          >
            <FilterSelect
              id="rp-env"
              label="Entorno"
              value={environment}
              onChange={(v) => update({ environment: v })}
              options={[{ id: "", label: "Todos los entornos" }, ...(environments.data ?? []).map((env) => ({ id: env, label: env }))]}
            />
            <FilterSelect id="rp-sort" label="Orden" icon="sort" value={sort} onChange={(v) => update({ sort: v })} options={SORTS} />
            <label className="rp-check small">
              <CheckboxInput checked={errors} onChange={(e) => update({ errors: e.target.checked ? "true" : null })} /> Sólo con
              errores
            </label>
          </MobileFold>
        </div>
      </div>
      )}

      {list.error && !data && <ErrorState message={list.error} onRetry={list.reload} />}
      <LoadSwap loading={!list.error && !data} skeleton={<LoadingBlock rows={6} />}>
      {data && results.length === 0 && !list.loading && filtered && (
        <EmptyState
          icon="filter"
          title="Ninguna grabación coincide con los filtros"
          action={
            <Button type="button" variant="outline" size="sm" onClick={() => update({ query: null, environment: null, errors: null })}>
              Limpiar filtros
            </Button>
          }
        />
      )}
      {firstRun && (
        <EmptyState
          icon="video"
          beam={!disabled}
          title={disabled ? "Activa las grabaciones de sesión" : "Esperando la primera grabación"}
          setupLink
          snippet={{ code: replaySnippet(project.platform, dsnOrPlaceholder(project.dsn)), lang: "javascript" }}
          steps={[
            disabled ? (
              <>
                <strong>Activa las grabaciones</strong> en este proyecto. Hoy están desactivadas y Warden descarta lo que envía el SDK
                {dropped ? <span className="rp-dropped"> ({dropped})</span> : null}.
              </>
            ) : (
              <>
                <strong>Grabaciones activadas.</strong> Warden ya acepta lo que envíe el SDK.
              </>
            ),
            <>
              <strong>
                Agrega <code>Sentry.replayIntegration()</code>
              </strong>{" "}
              al SDK de navegador con el fragmento de abajo. Texto, campos e imágenes llegan enmascarados.
            </>,
            <>
              <strong>Navega por tu app.</strong> Cada sesión aparece aquí con sus clics, errores y peticiones.
            </>,
          ]}
          action={
            disabled ? (
              canEnable ? (
                <Button type="button" onClick={enable} disabled={enabling} aria-busy={enabling}>
                  {enabling ? <Spinner size={14} /> : <Icon name="video" size={15} />} Activar grabaciones
                </Button>
              ) : (
                <span className="muted small">Un administrador del proyecto puede activarlas.</span>
              )
            ) : (
              <Button type="button" variant="outline" size="sm" onClick={list.reload}>
                <Icon name="refresh" size={14} /> Comprobar de nuevo
              </Button>
            )
          }
        >
          Reproduce lo que vio el usuario antes de un error, con el texto y los campos enmascarados por el SDK.
        </EmptyState>
      )}

      {results.length > 0 && (
        <DataCardList label="Grabaciones" className="panel">
          {results.map((r) => (
            <DataCard
              key={r.id}
              title={
                <Link to={`${base}/replays/${r.id}`} className="rp-url block max-w-full truncate" title={r.url ?? undefined}>
                  {pageLabel(r.url)}
                </Link>
              }
              subtitle={[named(r.browser), r.os?.name].filter(Boolean).join(" · ") || undefined}
              aside={
                r.errorCount > 0 ? (
                  <span className="rp-errors">
                    <Icon name="bug" size={12} /> {r.errorCount}
                  </span>
                ) : undefined
              }
              fields={[
                ["Duración", formatDuration(r.durationMs)],
                ["Inicio", <RelTime value={r.startedAt} />],
                ["Entorno", r.environment ?? "—"],
                ["Release", r.release ?? "—"],
              ]}
            />
          ))}
        </DataCardList>
      )}
      {results.length > 0 && (
        <div className={`table-scroll rp-table-wrap hidden sm:block${list.loading ? " is-refreshing" : ""}`} aria-busy={list.loading}>
          <table className="data-table rp-table">
            <thead>
              <tr>
                <th scope="col">Sesión</th>
                <th scope="col">Duración</th>
                <th scope="col">Errores</th>
                <th scope="col">Entorno</th>
                <th scope="col">
                  <Term k="release">Release</Term>
                </th>
                <th scope="col">Navegador</th>
                <th scope="col">Inicio</th>
              </tr>
            </thead>
            <tbody className="stagger">
              {results.map((r) => (
                <tr key={r.id}>
                  <td className="rp-cell-main">
                    <Link to={`${base}/replays/${r.id}`} className="rp-url" title={r.url ?? undefined}>
                      {pageLabel(r.url)}
                    </Link>
                    <span className="muted small mono">
                      {r.id.slice(0, 8)}
                      {r.urlCount > 1 ? ` · ${r.urlCount} páginas` : ""}
                      {r.user?.id ? ` · usuario ${r.user.id}` : ""}
                      {r.replayType === "buffer" ? " · por error" : ""}
                    </span>
                  </td>
                  <td className="mono">{formatDuration(r.durationMs)}</td>
                  <td>
                    {r.errorCount > 0 ? (
                      <span className="rp-errors">
                        <Icon name="bug" size={12} /> {r.errorCount}
                      </span>
                    ) : (
                      <span className="muted">0</span>
                    )}
                  </td>
                  <td>{r.environment ?? <span className="muted">—</span>}</td>
                  <td className="mono small rp-release" title={r.release ?? undefined}>
                    {r.release ?? <span className="muted">—</span>}
                  </td>
                  <td className="small">
                    {[named(r.browser), r.os?.name].filter(Boolean).join(" · ") || <span className="muted">—</span>}
                  </td>
                  <td className="small" title={absoluteTime(r.startedAt)}>
                    <RelTime value={r.startedAt} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      </LoadSwap>

      {data && data.pages > 1 && (
        <nav className="pager" aria-label="Paginación">
          <span className="muted small">
            {formatCount(data.total)} grabaciones · página {data.page} de {data.pages}
          </span>
          <div className="pager-btns">
            <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => update({ page: page - 1 })}>
              <Icon name="chevronLeft" size={14} /> Anterior
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={page >= data.pages} onClick={() => update({ page: page + 1 })}>
              Siguiente <Icon name="chevronRight" size={14} />
            </Button>
          </div>
        </nav>
      )}
    </div>
  );
}
