import { Term } from "../../components/Term";
import { Disclosure } from "../../components/Disclosure";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { PageHeader } from "../../layout/AppShell";
import { useOrg, useProject } from "../../session";
import { useAsync, useDebounced, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { EmptyState, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { CodeBlock } from "../../components/ui";
import { LoadSwap, staggerStyle } from "../../components/motion";
import { UnreleasedHint } from "./shared";
import { releasesApi, type ReleaseSummary } from "./api";
import "./releases.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Input } from "../../components/ui/input";

export function ReleasesPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Releases · ${project.name}`);
  const [params, setParams] = useSearchParams();
  const page = Math.max(1, Number(params.get("page")) || 1);
  const [query, setQuery] = useState(params.get("query") ?? "");
  const debounced = useDebounced(query);
  const state = useAsync(
    () => releasesApi.list(org.slug, project.slug, debounced.trim(), page),
    [org.slug, project.slug, debounced, page],
  );
  const base = `/${org.slug}/${project.slug}`;
  // G1: with no releases at all the search box is noise; the guide below is the whole page.
  const noReleasesAtAll = !!state.data && state.data.total === 0 && !debounced.trim() && page === 1;

  const goPage = (p: number) => {
    const next = new URLSearchParams(params);
    if (p > 1) next.set("page", String(p));
    else next.delete("page");
    setParams(next);
  };

  return (
    <div className="page">
      <PageHeader
        title="Releases"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: project.name, to: base }, { label: "Releases" }]}
        actions={
          <Link to={`${base}/debug-files`} className={buttonVariants({ variant: "outline" })}>
            <Icon name="cpu" size={16} /> <Term k="debugfiles">Archivos de depuración</Term>
          </Link>
        }
        description={
          <>
            Cada <Term k="release">release</Term> (versión publicada) de {project.name}: qué errores nuevos trajo, cuáles volvieron, sus
            commits y deploys.
          </>
        }
      />

      {!noReleasesAtAll && (
      <div className="filters">
        <div className="search-box">
          <Icon name="search" size={16} />
          <label htmlFor="rel-search" className="sr-only">
            Buscar versión
          </label>
          <Input
            id="rel-search"
            className="h-[34px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0"
            placeholder="Buscar versión…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      </div>
      )}

      <section className="panel rel-panel" aria-busy={state.loading}>
        {state.error ? (
          <ErrorState message={state.error} onRetry={state.reload} />
        ) : (
          <LoadSwap loading={!state.data} skeleton={<LoadingBlock rows={6} />}>
        {!state.data ? null : state.data.results.length === 0 ? (
          debounced ? (
            <EmptyState
              title="Sin resultados"
              action={
                <Button type="button" variant="outline" size="sm" onClick={() => setQuery("")}>
                  Limpiar búsqueda
                </Button>
              }
            >
              Ninguna versión coincide con «{debounced}».
            </EmptyState>
          ) : (
            <NoReleases />
          )
        ) : (
          <>
            <ul className="flex flex-col divide-y divide-border sm:hidden" aria-label="Releases">
              {state.data.results.map((r) => (
                <ReleaseCard key={r.version} release={r} base={base} />
              ))}
            </ul>
            <div className="table-scroll hidden sm:block">
              <table className="data-table rel-table">
                <thead>
                  <tr>
                    <th scope="col">Versión</th>
                    <th scope="col">Creado</th>
                    <th scope="col" className="rel-num">
                      Issues nuevos
                    </th>
                    <th scope="col" className="rel-num">
                      Regresiones
                    </th>
                    <th scope="col" className="rel-num">
                      Eventos
                    </th>
                    <th scope="col">Último deploy</th>
                    <th scope="col" className="rel-num">
                      Commits
                    </th>
                    <th scope="col" className="rel-num">
                      Artefactos
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {state.data.results.map((r, i) => (
                    <ReleaseRow key={r.version} release={r} base={base} index={i} />
                  ))}
                </tbody>
              </table>
            </div>
            {state.data.pages > 1 && (
              <nav className="pager" aria-label="Paginación">
                <span className="muted small">
                  {formatCount(state.data.total)} releases · página {state.data.page} de {state.data.pages}
                </span>
                <div className="pager-btns">
                  <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => goPage(page - 1)}>
                    <Icon name="chevronLeft" size={14} /> Anterior
                  </Button>
                  <Button
                    type="button"
                    variant="outline" size="sm"
                    disabled={page >= state.data.pages}
                    onClick={() => goPage(page + 1)}
                  >
                    Siguiente <Icon name="chevronRight" size={14} />
                  </Button>
                </div>
              </nav>
            )}
          </>
        )}
          </LoadSwap>
        )}
      </section>
      {state.data && state.data.results.length > 0 && (
        <Disclosure className="mt-4" icon="terminal" title="Crear releases desde tu CI" hint="Commits, source maps y deploys con sentry-cli apuntando a Warden.">
          <CiSnippet />
        </Disclosure>
      )}
    </div>
  );
}

function ReleaseCard({ release: r, base }: { release: ReleaseSummary; base: string }) {
  return (
    <li className="flex flex-col gap-1.5 py-3 first:pt-0 last:pb-0">
      <Link to={`${base}/releases/${encodeURIComponent(r.version)}`} className="rel-version min-w-0 max-w-full">
        <Icon name="tag" size={14} className="shrink-0" />
        <span className="mono truncate">{r.version}</span>
      </Link>
      <span className="muted small">
        {r.dateReleased ? (
          <>
            Publicado <RelTime value={r.dateReleased} />
          </>
        ) : (
          <UnreleasedHint />
        )}
        {r.lastDeploys.length > 0 && ` · en ${r.lastDeploys.map((d) => d.environment).join(", ")}`}
      </span>
      <span className="flex flex-wrap gap-x-4 gap-y-1 text-[13px]">
        <span>
          <Num n={r.newIssues} tone="danger" /> <span className="muted">nuevos</span>
        </span>
        <span>
          <Num n={r.regressions} tone="warn" />{" "}
          <span className="muted">regresiones</span>
        </span>
        <span>
          <Num n={r.eventCount} /> <span className="muted">eventos</span>
        </span>
      </span>
    </li>
  );
}

/** A3: zeros are not news. They stay legible but quiet, so the eye lands on what is not zero. */
function Num({ n, tone }: { n: number; tone?: "danger" | "warn" }) {
  if (n <= 0) return <span className="rel-zero">0</span>;
  if (tone) return <span className={`rel-hot rel-hot-${tone}`}>{formatCount(n)}</span>;
  return <strong className="font-semibold">{formatCount(n)}</strong>;
}

function ReleaseRow({ release: r, base, index }: { release: ReleaseSummary; base: string; index: number }) {
  return (
    <tr className="stagger-item" style={staggerStyle(index)}>
      <td>
        <Link to={`${base}/releases/${encodeURIComponent(r.version)}`} className="rel-version">
          <Icon name="tag" size={14} />
          <span className="mono">{r.version}</span>
        </Link>
        <div className="rel-sub muted small">
          {r.dateReleased ? (
            <>
              Publicado <RelTime value={r.dateReleased} />
            </>
          ) : (
            <UnreleasedHint />
          )}
          {r.status === "archived" && <span className="rel-chip">Archivado</span>}
        </div>
      </td>
      <td className="nowrap">
        <RelTime value={r.dateCreated} />
      </td>
      <td className="rel-num">
        <Num n={r.newIssues} tone="danger" />
      </td>
      <td className="rel-num">
        <Num n={r.regressions} tone="warn" />
      </td>
      <td className="rel-num">
        <Num n={r.eventCount} />
      </td>
      <td>
        {r.lastDeploys.length === 0 ? (
          <span className="rel-zero">Sin deploys</span>
        ) : (
          <div className="rel-deploys">
            {r.lastDeploys.map((d) => (
              <span key={d.environment} className="rel-env" title={d.name ?? undefined}>
                <span className="rel-env-name">{d.environment}</span>
                <RelTime value={d.dateFinished} className="muted" />
              </span>
            ))}
          </div>
        )}
      </td>
      <td className="rel-num">
        <Num n={r.commitCount} />
      </td>
      <td className="rel-num">
        <Num n={r.artifactCount} />
      </td>
    </tr>
  );
}

function CiSnippet() {
  const { org } = useOrg();
  const { project } = useProject();
  const js = ["javascript", "react", "nextjs", "vue", "angular", "node", "express", "react-native"].includes(project.platform);
  return <CodeBlock lang="bash" code={ciSnippet(org.slug, project.slug, js)} />;
}

function ciSnippet(org: string, project: string, js: boolean): string {
  const sourcemaps = js
    ? `
sentry-cli sourcemaps inject ./dist && sentry-cli sourcemaps upload --release "$VERSION" ./dist`
    : "";
  return `export SENTRY_URL=${window.location.origin}
export SENTRY_AUTH_TOKEN=<token de organización>   # Organización → Tokens de API
export SENTRY_ORG=${org} SENTRY_PROJECT=${project}
VERSION=$(sentry-cli releases propose-version)
sentry-cli releases new "$VERSION"
sentry-cli releases set-commits "$VERSION" --auto${sourcemaps}
sentry-cli releases finalize "$VERSION"
sentry-cli releases deploys "$VERSION" new -e production`;
}

function NoReleases() {
  const { org } = useOrg();
  const { project } = useProject();
  const js = ["javascript", "react", "nextjs", "vue", "angular", "node", "express", "react-native"].includes(project.platform);
  return (
    <EmptyState
      icon="tag"
      beam
      title="Aún no hay releases"
      steps={[
        <>
          <strong>Indica la versión en el SDK</strong> con la opción <code>release</code>: Warden crea el release con el primer evento
          que la traiga.
        </>,
        <>
          <strong>Crea un token de organización</strong> para tu CI en{" "}
          <Link className="link" to={`/${org.slug}/settings/tokens`}>
            Organización → Tokens de API
          </Link>
          .
        </>,
        <>
          <strong>Publica desde el CI</strong> con <code>sentry-cli</code> apuntando a Warden: commits, deploys
          {js ? " y source maps" : ""} quedan asociados a la versión.
        </>,
      ]}
      snippet={{ lang: "bash", code: ciSnippet(org.slug, project.slug, js) }}
      setupLink
    >
      Un release agrupa los errores por versión: verás qué issues trajo cada deploy y cuáles volvieron.
    </EmptyState>
  );
}
