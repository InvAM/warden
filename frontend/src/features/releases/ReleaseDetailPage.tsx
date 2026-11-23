import { useState, type ReactNode } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { isAdmin, type OrgSummary, type Project } from "../../api";
import { PageHeader } from "../../layout/AppShell";
import { useOrg, useProject } from "../../session";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { EmptyState, ErrorState, LevelBadge, LoadingBlock, RelTime, StatusPill } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { useConfirm, useToast } from "../../components/feedback";
import { errorMessage } from "../../api";
import { formatBytes, releasesApi, type CommitSummary, type ReleaseDetail } from "./api";
import { UnreleasedHint } from "./shared";
import "./releases.css";
import { Button } from "../../components/ui/button";
import { Disclosure } from "../../components/Disclosure";

export interface ReleaseSectionProps {
  org: OrgSummary;
  project: Project;
  release: ReleaseDetail;
}

/**
 * Extra sections of the release page (e.g. release health, added by another feature). Register with
 * `RELEASE_SECTIONS.push(Component)` from the feature module; they render between the summary and the tabs.
 */
export const RELEASE_SECTIONS: Array<(props: ReleaseSectionProps) => ReactNode> = [];

type TabId = "commits" | "issues" | "regressions" | "deploys" | "artifacts";

export function ReleaseDetailPage() {
  const { org, role } = useOrg();
  const { project } = useProject();
  const { version = "" } = useParams();
  const navigate = useNavigate();
  const confirm = useConfirm();
  const toast = useToast();
  useDocumentTitle(`${version} · Releases`);
  const [params, setParams] = useSearchParams();
  const state = useAsync(() => releasesApi.detail(org.slug, version, project.slug), [org.slug, version, project.slug]);
  const base = `/${org.slug}/${project.slug}`;
  const r = state.data;
  // R4: without ?tab=, open the first tab that has something to show (not an empty "Commits 0").
  const defaultTab: TabId = r
    ? ((
        [
          ["commits", r.commitCount],
          ["issues", r.newIssues],
          ["regressions", r.regressions],
          ["deploys", r.deployCount],
          ["artifacts", r.artifactCount],
        ] as [TabId, number][]
      ).find(([, n]) => n > 0)?.[0] ?? "commits")
    : "commits";
  const tab = (params.get("tab") as TabId) || defaultTab;

  const onDelete = async () => {
    const ok = await confirm({
      title: `¿Eliminar el release ${version}?`,
      body: "Se borran sus commits asociados y deploys. Los eventos e issues no se modifican. No se puede deshacer.",
      confirmLabel: "Eliminar release",
      danger: true,
      requireText: version,
    });
    if (!ok) return;
    try {
      await releasesApi.remove(org.slug, version);
      toast.success("Release eliminado");
      navigate(`${base}/releases`);
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <div className="page">
      <PageHeader
        title={
          <span className="rel-title">
            <Icon name="tag" size={22} />
            <span className="mono">{version}</span>
          </span>
        }
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: base },
          { label: "Releases", to: `${base}/releases` },
          { label: version },
        ]}
        description="Qué trajo esta versión: errores nuevos, errores que volvieron, commits, deploys y archivos subidos."
      />
      {state.error ? (
        <ErrorState message={state.error} onRetry={state.reload} title={state.errorStatus === 404 ? "Release no encontrado" : undefined} />
      ) : !r ? (
        <LoadingBlock rows={5} />
      ) : (
        <div className="reveal-in">
          <section className="panel rel-summary" aria-label="Resumen del release">
            <div className="rel-stats">
              <Stat label="Issues nuevos" n={r.newIssues} hot={r.newIssues > 0} />
              <Stat label="Regresiones" n={r.regressions} hot={r.regressions > 0} />
              <Stat label="Eventos" n={r.eventCount} />
              <Stat label="Commits" n={r.commitCount} />
              <Stat label="Artefactos" n={r.artifactCount} />
              <Stat label="Deploys" n={r.deployCount} />
            </div>
            <Disclosure
              variant="plain"
              icon="info"
              title="Detalles de la versión"
              hint={[
                r.dateReleased ? "publicada" : "sin finalizar",
                r.lastDeploys.length ? `en ${r.lastDeploys.map((d) => d.environment).join(", ")}` : "sin deploys",
                r.createdBy ? `creada por ${r.createdBy.name}` : null,
              ]
                .filter(Boolean)
                .join(" · ")}
            >
              <dl className="rel-meta">
                <div>
                  <dt>Creado</dt>
                  <dd>
                    <RelTime value={r.dateCreated} />
                    {r.createdBy && <span className="muted"> por {r.createdBy.name}</span>}
                  </dd>
                </div>
                <div>
                  <dt>Publicado</dt>
                  <dd>{r.dateReleased ? <RelTime value={r.dateReleased} /> : <UnreleasedHint />}</dd>
                </div>
                <div>
                  <dt>Primer / último evento</dt>
                  <dd>
                    <RelTime value={r.firstEvent} /> · <RelTime value={r.lastEvent} />
                  </dd>
                </div>
                {r.ref && (
                  <div>
                    <dt>Ref</dt>
                    <dd className="mono">{r.ref}</dd>
                  </div>
                )}
                {r.url && (
                  <div>
                    <dt>URL</dt>
                    <dd>
                      <a href={r.url} target="_blank" rel="noreferrer noopener">
                        {r.url} <Icon name="external" size={12} />
                      </a>
                    </dd>
                  </div>
                )}
                <div>
                  <dt>Último deploy por entorno</dt>
                  <dd>
                    {r.lastDeploys.length === 0 ? (
                      <span className="muted">Sin deploys</span>
                    ) : (
                      <span className="rel-deploys">
                        {r.lastDeploys.map((d) => (
                          <span key={d.environment} className="rel-env">
                            <span className="rel-env-name">{d.environment}</span>
                            <RelTime value={d.dateFinished} className="muted" />
                          </span>
                        ))}
                      </span>
                    )}
                  </dd>
                </div>
              </dl>
            </Disclosure>
          </section>

          {RELEASE_SECTIONS.map((Section, i) => (
            <Section key={i} org={org} project={project} release={r} />
          ))}

          <section className="panel rel-tabs-panel">
            <Tabs<TabId>
              idPrefix="rel"
              label="Detalle del release"
              value={tab}
              onChange={(t) => {
                const next = new URLSearchParams(params);
                if (t === defaultTab) next.delete("tab");
                else next.set("tab", t);
                setParams(next, { replace: true });
              }}
              tabs={(
                [
                  { id: "commits", label: "Commits", count: r.commitCount },
                  { id: "issues", label: "Issues nuevos", count: r.newIssues },
                  { id: "regressions", label: "Regresiones", count: r.regressions },
                  { id: "deploys", label: "Deploys", count: r.deployCount },
                  { id: "artifacts", label: "Artefactos", count: r.artifactCount },
                ] as { id: TabId; label: string; count: number }[]
              ).map((t) => ({
                ...t,
                // A3: empty tabs read as quiet (still reachable: their empty state explains how to fill them).
                label: t.count === 0 ? <span className="rel-tab-zero">{t.label}</span> : t.label,
              }))}
            />
            <div id="rel-panel" role="tabpanel" aria-labelledby={`rel-tab-${tab}`} className="rel-tab-body">
              {tab === "commits" && <CommitsTab version={version} />}
              {tab === "issues" && <IssuesTab version={version} kind="new" />}
              {tab === "regressions" && <IssuesTab version={version} kind="regressed" />}
              {tab === "deploys" && <DeploysTab version={version} />}
              {tab === "artifacts" && <ArtifactsTab version={version} />}
            </div>
          </section>

          {isAdmin(role) && (
            <section className="rel-danger" aria-labelledby="rel-danger-title">
              <div>
                <h2 id="rel-danger-title">Eliminar este release</h2>
                <p>Borra sus commits y deploys asociados. Los eventos e issues se conservan.</p>
              </div>
              <Button
                type="button"
                variant="outline"
                className="border-destructive/40 text-destructive hover:bg-danger-soft hover:text-destructive"
                onClick={onDelete}
              >
                <Icon name="trash" size={15} /> Eliminar release…
              </Button>
            </section>
          )}
        </div>
      )}
    </div>
  );
}

function Stat({ label, n, hot }: { label: string; n: number; hot?: boolean }) {
  return (
    <div className={`stat${hot ? " stat-hot" : ""}${n === 0 ? " is-zero" : ""}`}>
      <span className="stat-value">{formatCount(n)}</span>
      <span className="stat-label">{label}</span>
    </div>
  );
}

export function CommitLine({ commit, extra }: { commit: CommitSummary; extra?: ReactNode }) {
  const title = commit.message.split("\n")[0] || "(sin mensaje)";
  return (
    <div className="commit">
      <div className="commit-head">
        <span className="commit-title">{title}</span>
        <code className="commit-sha" title={commit.id}>
          {commit.shortId}
        </code>
      </div>
      <div className="commit-meta muted small">
        <span>{commit.authorName || commit.authorEmail || "Autor desconocido"}</span>
        {commit.timestamp && (
          <>
            {" · "}
            <RelTime value={commit.timestamp} />
          </>
        )}
        {" · "}
        <span className="mono">{commit.repository}</span>
      </div>
      {extra}
    </div>
  );
}

const CHANGE_LABEL = { A: "Añadido", M: "Modificado", D: "Eliminado" } as const;

function CommitsTab({ version }: { version: string }) {
  const { org } = useOrg();
  const [page, setPage] = useState(1);
  const state = useAsync(() => releasesApi.commits(org.slug, version, page), [org.slug, version, page]);
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={4} />;
  if (state.data.results.length === 0)
    return (
      <EmptyState icon="code" title="Sin commits">
        Asocia commits con <code>sentry-cli releases set-commits {version} --auto</code> desde tu repositorio.
      </EmptyState>
    );
  return (
    <>
      <ul className="commit-list">
        {state.data.results.map((c) => (
          <li key={c.id}>
            <CommitLine
              commit={c}
              extra={
                c.files && c.files.length > 0 ? (
                  <details className="commit-files">
                    <summary className="small">{c.files.length} archivo(s)</summary>
                    <ul>
                      {c.files.map((f) => (
                        <li key={f.filename} className="mono small">
                          <span className={`change change-${f.type}`} title={CHANGE_LABEL[f.type]}>
                            {f.type}
                          </span>
                          {f.filename}
                        </li>
                      ))}
                    </ul>
                  </details>
                ) : null
              }
            />
          </li>
        ))}
      </ul>
      {state.data.pages > 1 && (
        <nav className="pager" aria-label="Paginación de commits">
          <span className="muted small">
            Página {state.data.page} de {state.data.pages}
          </span>
          <div className="pager-btns">
            <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
              Anterior
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={page >= state.data.pages} onClick={() => setPage(page + 1)}>
              Siguiente
            </Button>
          </div>
        </nav>
      )}
    </>
  );
}

function IssuesTab({ version, kind }: { version: string; kind: "new" | "regressed" }) {
  const { org } = useOrg();
  const { project } = useProject();
  const state = useAsync(
    () => releasesApi.issues(org.slug, version, project.slug, kind),
    [org.slug, version, project.slug, kind],
  );
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={4} />;
  if (state.data.length === 0)
    return (
      <EmptyState
        icon="check"
        title={kind === "new" ? "Ningún issue nuevo en esta versión" : "Ninguna regresión en esta versión"}
      >
        {kind === "regressed" && "Aquí aparecen los issues corregidos que volvieron con un evento de esta versión."}
      </EmptyState>
    );
  return (
    <ul className="rel-issue-list">
      {state.data.map((i) => (
        <li key={i.id}>
          <LevelBadge level={i.level} />
          <div className="rel-issue-main">
            <Link to={`/${org.slug}/${i.project}/issues/${i.id}`} className="rel-issue-title">
              {i.title}
            </Link>
            <span className="muted small">
              <span className="mono">{i.shortId}</span> · {i.culprit || "—"} ·{" "}
              {kind === "regressed" && i.regressedAt ? (
                <>
                  regresó <RelTime value={i.regressedAt} />
                  {i.firstRelease && (
                    <>
                      {" "}
                      · desde <span className="mono">{i.firstRelease}</span>
                    </>
                  )}
                </>
              ) : (
                <>
                  visto <RelTime value={i.lastSeen} />
                </>
              )}
            </span>
          </div>
          <StatusPill status={i.status} />
          <span className="num">{formatCount(i.count)}</span>
        </li>
      ))}
    </ul>
  );
}

function DeploysTab({ version }: { version: string }) {
  const { org } = useOrg();
  const state = useAsync(() => releasesApi.deploys(org.slug, version), [org.slug, version]);
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={3} />;
  if (state.data.length === 0)
    return (
      <EmptyState icon="send" title="Sin deploys">
        Regístralos con <code>sentry-cli releases deploys {version} new -e production</code>.
      </EmptyState>
    );
  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">Entorno</th>
            <th scope="col">Nombre</th>
            <th scope="col">Inicio</th>
            <th scope="col">Fin</th>
          </tr>
        </thead>
        <tbody>
          {state.data.map((d) => (
            <tr key={d.id}>
              <td>
                <span className="rel-env-name">{d.environment}</span>
              </td>
              <td>
                {d.url ? (
                  <a href={d.url} target="_blank" rel="noreferrer noopener">
                    {d.name || d.url}
                  </a>
                ) : (
                  d.name || <span className="muted">—</span>
                )}
              </td>
              <td>
                <RelTime value={d.dateStarted} />
              </td>
              <td>
                <RelTime value={d.dateFinished} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ArtifactsTab({ version }: { version: string }) {
  const { org } = useOrg();
  const state = useAsync(() => releasesApi.artifacts(org.slug, version), [org.slug, version]);
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={3} />;
  const { bundles, releaseFiles } = state.data;
  if (bundles.length === 0 && releaseFiles.length === 0)
    return (
      <EmptyState icon="box" title="Sin artefactos">
        Sube source maps con <code>sentry-cli sourcemaps upload --release {version} ./dist</code>. Los bundles con debug
        IDs sin release aparecen en <em>Archivos de depuración</em>.
      </EmptyState>
    );
  return (
    <div className="rel-artifacts">
      {bundles.map((b) => (
        <details key={b.id} className="bundle" open={bundles.length === 1}>
          <summary>
            <Icon name="box" size={15} />
            <strong>Bundle {b.bundleId ? <span className="mono">{b.bundleId.slice(0, 8)}</span> : `#${b.id}`}</strong>
            <span className="muted small">
              {b.artifactCount} archivos · {formatBytes(b.size)}
              {b.dist && <> · dist <span className="mono">{b.dist}</span></>} · <RelTime value={b.dateUploaded} />
            </span>
          </summary>
          <ul className="bundle-files">
            {(b.files ?? []).map((f) => (
              <li key={f.url}>
                <span className="mono">{f.url}</span>
                <span className={`file-type ${f.type === "source_map" ? "is-map" : ""}`}>{fileTypeLabel(f.type)}</span>
                {f.debugId && (
                  <span className="mono muted small" title="Debug ID">
                    {f.debugId}
                  </span>
                )}
                <span className="muted small">{formatBytes(f.size)}</span>
              </li>
            ))}
          </ul>
        </details>
      ))}
      {releaseFiles.length > 0 && (
        <div>
          <h3 className="rel-h3">Archivos del release (subida clásica)</h3>
          <ul className="bundle-files">
            {releaseFiles.map((f) => (
              <li key={f.id}>
                <span className="mono">{f.name}</span>
                {f.dist && <span className="file-type">dist {f.dist}</span>}
                <span className="muted small">{formatBytes(f.size)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

export function fileTypeLabel(type: string | null): string {
  switch (type) {
    case "minified_source":
      return "JS minificado";
    case "source_map":
      return "Source map";
    case "source":
      return "Fuente";
    default:
      return type || "Archivo";
  }
}
