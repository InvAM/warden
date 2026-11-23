import { Term } from "../../components/Term";
import { useState } from "react";
import { errorMessage, isAdmin } from "../../api";
import { PageHeader } from "../../layout/AppShell";
import { useOrg, useProject } from "../../session";
import { useAsync, useDebounced, useDocumentTitle } from "../../lib/hooks";
import { CodeBlock, EmptyState, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { useConfirm, useToast } from "../../components/feedback";
import { formatBytes, releasesApi, type DebugFileInfo } from "./api";
import "./releases.css";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";

const KIND_LABEL: Record<string, string> = {
  breakpad: "Breakpad",
  elf: "ELF",
  macho: "Mach-O / dSYM",
  pe: "PE",
  pdb: "PDB",
  portablepdb: "Portable PDB",
  wasm: "WASM",
  proguard: "ProGuard",
  sourcebundle: "Source bundle",
  bcsymbolmap: "BCSymbolMap",
  il2cpp: "IL2CPP",
  unknown: "Desconocido",
};

/** Kinds Warden can use to symbolicate (the rest are stored for completeness). */
const USABLE = new Set(["breakpad", "elf", "macho", "proguard"]);

type View = "difs" | "bundles";

export function DebugFilesPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Archivos de depuración · ${project.name}`);
  const [view, setView] = useState<View>("difs");
  const base = `/${org.slug}/${project.slug}`;
  return (
    <div className="page">
      <PageHeader
        title="Archivos de depuración"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: base },
          { label: "Releases", to: `${base}/releases` },
          { label: "Archivos de depuración" },
        ]}
      >
        <p className="page-sub">
          <Term k="debugfiles">Archivos de depuración</Term>: símbolos nativos, mappings de ProGuard y bundles de source maps subidos con <code>sentry-cli</code>.
        </p>
      </PageHeader>
      <Tabs<View>
        idPrefix="difs"
        label="Tipo de archivo"
        value={view}
        onChange={setView}
        tabs={[
          { id: "difs", label: "Símbolos y mappings" },
          { id: "bundles", label: "Bundles de source maps" },
        ]}
      />
      <div id="difs-panel" role="tabpanel" aria-labelledby={`difs-tab-${view}`} className="difs-body">
        {view === "difs" ? <DebugFiles /> : <Bundles />}
      </div>
    </div>
  );
}

function DebugFiles() {
  const { org, role } = useOrg();
  const { project } = useProject();
  const confirm = useConfirm();
  const toast = useToast();
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("");
  const [page, setPage] = useState(1);
  const debounced = useDebounced(query);
  const state = useAsync(
    () => releasesApi.debugFiles(org.slug, project.slug, debounced.trim(), kind, page),
    [org.slug, project.slug, debounced, kind, page],
  );

  const remove = async (d: DebugFileInfo) => {
    const ok = await confirm({
      title: `¿Eliminar ${d.objectName}?`,
      body: "Los eventos nuevos de esta versión ya no se podrán simbolizar.",
      confirmLabel: "Eliminar",
      danger: true,
    });
    if (!ok) return;
    try {
      await releasesApi.deleteDebugFile(org.slug, project.slug, d.id);
      toast.success("Archivo eliminado");
      state.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <section className="panel">
      <div className="filters">
        <div className="search-box">
          <Icon name="search" size={16} />
          <label htmlFor="dif-search" className="sr-only">
            Buscar por debug ID o nombre
          </label>
          <Input
            id="dif-search"
            className="h-[34px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0"
            placeholder="Debug ID, code ID o nombre…"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setPage(1);
            }}
          />
        </div>
        <label htmlFor="dif-kind" className="sr-only">
          Tipo
        </label>
        <NativeSelect
          id="dif-kind"
          
          value={kind}
          onChange={(e) => {
            setKind(e.target.value);
            setPage(1);
          }}
        >
          <option value="">Todos los tipos</option>
          {Object.entries(KIND_LABEL).map(([k, label]) => (
            <option key={k} value={k}>
              {label}
            </option>
          ))}
        </NativeSelect>
      </div>
      {state.error ? (
        <ErrorState message={state.error} onRetry={state.reload} />
      ) : !state.data ? (
        <LoadingBlock rows={4} />
      ) : state.data.results.length === 0 ? (
        <EmptyState icon="cpu" title="No hay archivos de depuración">
          <CodeBlock
            lang="bash"
            code={`# Símbolos nativos (dSYM, ELF, Breakpad .sym)
sentry-cli debug-files upload --org ${org.slug} --project ${project.slug} ./build
# Mapping de ProGuard / R8
sentry-cli upload-proguard --org ${org.slug} --project ${project.slug} app/build/outputs/mapping/release/mapping.txt`}
/>
        </EmptyState>
      ) : (
        <>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Archivo</th>
                  <th scope="col">Tipo</th>
                  <th scope="col">Debug ID</th>
                  <th scope="col">Contenido</th>
                  <th scope="col">Subido</th>
                  {isAdmin(role) && (
                    <th scope="col">
                      <span className="sr-only">Acciones</span>
                    </th>
                  )}
                </tr>
              </thead>
              <tbody>
                {state.data.results.map((d) => (
                  <tr key={d.id}>
                    <td>
                      <strong className="mono small">{d.objectName}</strong>
                      <div className="muted small">
                        {d.cpuName || "any"} · {formatBytes(d.size)}
                      </div>
                    </td>
                    <td>
                      <span className={`file-type${USABLE.has(d.kind) ? " is-map" : ""}`}>{KIND_LABEL[d.kind] ?? d.kind}</span>
                      {!USABLE.has(d.kind) && <div className="muted small">Guardado, sin simbolización</div>}
                    </td>
                    <td className="mono small break">{d.debugId}</td>
                    <td className="small">{d.features.join(", ") || "—"}</td>
                    <td className="nowrap">
                      <RelTime value={d.dateCreated} />
                    </td>
                    {isAdmin(role) && (
                      <td>
                        <Button type="button" variant="ghost" size="sm" className="text-destructive hover:bg-danger-soft hover:text-destructive" onClick={() => remove(d)}>
                          <Icon name="trash" size={14} /> Eliminar
                        </Button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {state.data.pages > 1 && (
            <nav className="pager" aria-label="Paginación">
              <span className="muted small">
                Página {state.data.page} de {state.data.pages}
              </span>
              <div className="pager-btns">
                <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                  Anterior
                </Button>
                <Button
                  type="button"
                  variant="outline" size="sm"
                  disabled={page >= state.data.pages}
                  onClick={() => setPage(page + 1)}
                >
                  Siguiente
                </Button>
              </div>
            </nav>
          )}
        </>
      )}
    </section>
  );
}

function Bundles() {
  const { org, role } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const confirm = useConfirm();
  const [page, setPage] = useState(1);
  const state = useAsync(() => releasesApi.bundles(org.slug, project.slug, page), [org.slug, project.slug, page]);

  const remove = async (id: number) => {
    const ok = await confirm({ title: "¿Eliminar este bundle?", confirmLabel: "Eliminar", danger: true });
    if (!ok) return;
    try {
      await releasesApi.deleteBundle(org.slug, project.slug, id);
      state.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={4} />;
  if (state.data.results.length === 0)
    return (
      <section className="panel">
        <EmptyState icon="box" title="No hay bundles de source maps">
          <CodeBlock
            lang="bash"
            code={`sentry-cli sourcemaps inject ./dist
sentry-cli sourcemaps upload --org ${org.slug} --project ${project.slug} ./dist`}
/>
        </EmptyState>
      </section>
    );
  return (
    <section className="panel">
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th scope="col">Bundle</th>
              <th scope="col">Release</th>
              <th scope="col">Archivos</th>
              <th scope="col">Subido</th>
              {isAdmin(role) && (
                <th scope="col">
                  <span className="sr-only">Acciones</span>
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {state.data.results.map((b) => (
              <tr key={b.id}>
                <td className="mono small">{b.bundleId ?? b.checksum.slice(0, 12)}</td>
                <td className="mono small">
                  {b.release ?? <span className="muted">— (debug IDs)</span>}
                  {b.dist && <span className="muted"> · {b.dist}</span>}
                </td>
                <td>
                  {b.artifactCount} · <span className="muted small">{formatBytes(b.size)}</span>
                </td>
                <td className="nowrap">
                  <RelTime value={b.dateUploaded} />
                </td>
                {isAdmin(role) && (
                  <td>
                    <Button type="button" variant="ghost" size="sm" className="text-destructive hover:bg-danger-soft hover:text-destructive" onClick={() => remove(b.id)}>
                      <Icon name="trash" size={14} /> Eliminar
                    </Button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {state.data.pages > 1 && (
        <nav className="pager" aria-label="Paginación">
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
    </section>
  );
}
