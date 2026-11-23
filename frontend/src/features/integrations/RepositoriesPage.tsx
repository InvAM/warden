import { useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { errorMessage, isAdmin, type Frame } from "../../api";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { Icon } from "../../components/Icon";
import { EmptyState, ErrorState, Field, LoadingBlock, Spinner } from "../../components/ui";
import { useConfirm, useToast } from "../../components/feedback";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { integrationsApi, invalidateIntegrations, type CodeMapping, type CodeMappingInput, type FrameLink } from "./api";
import { ProviderIcon } from "./components";
import "./integrations.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";

/** Project settings → Repositorios y code mappings. */
export function RepositoriesPage() {
  const { org, role } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Repositorios · ${project.name}`);
  const admin = isAdmin(role);
  const toast = useToast();
  const confirm = useConfirm();
  const data = useAsync(
    () =>
      Promise.all([
        integrationsApi.list(org.slug),
        integrationsApi.repositories(org.slug),
        integrationsApi.projectRepositories(org.slug, project.slug),
        integrationsApi.codeMappings(org.slug, project.slug),
      ]),
    [org.slug, project.slug],
  );
  const [linkId, setLinkId] = useState("");
  const [editing, setEditing] = useState<CodeMapping | "new" | null>(null);

  const changed = () => {
    invalidateIntegrations(org.slug); // also drops cached frame links
    data.reload();
  };
  const saved = () => {
    setEditing(null);
    changed();
  };

  const header = (
    <PageHeader
      title="Repositorios y code mappings"
      crumbs={[
        { label: org.name, to: `/${org.slug}` },
        { label: project.name, to: `/${org.slug}/${project.slug}` },
        { label: "Configuración", to: `/${org.slug}/${project.slug}/settings` },
        { label: "Repositorios" },
      ]}
    >
      <p className="page-sub muted">
        Vincula los repositorios de GitHub de este proyecto y define cómo se traducen las rutas del stack trace a archivos del
        repositorio, para mostrar «Abrir en GitHub» en cada frame.
      </p>
    </PageHeader>
  );

  if (data.error && !data.data) {
    return (
      <div className="page settings-page">
        {header}
        <ErrorState message={data.error} onRetry={data.reload} />
      </div>
    );
  }
  if (!data.data) {
    return (
      <div className="page settings-page">
        {header}
        <LoadingBlock rows={6} />
      </div>
    );
  }
  const [integrations, orgRepos, projectRepos, mappings] = data.data;
  const github = integrations.find((i) => i.provider === "github");
  const linkedIds = new Set(projectRepos.map((r) => r.id));
  const linkable = orgRepos.filter((r) => !linkedIds.has(r.id));

  if (!github) {
    return (
      <div className="page settings-page">
        {header}
        <EmptyState
          icon="link"
          title="GitHub no está conectado"
          action={
            admin ? (
              <Link to={`/${org.slug}/settings/integrations`} className={buttonVariants({ variant: "default", size: "sm" })}>
                Configurar integraciones
              </Link>
            ) : undefined
          }
        >
          {admin ? "Conecta GitHub en la configuración de la organización y agrega tus repositorios." : "Pide a un administrador que conecte GitHub."}
        </EmptyState>
      </div>
    );
  }

  const link = async (e: FormEvent) => {
    e.preventDefault();
    if (!linkId) return;
    try {
      await integrationsApi.linkProjectRepository(org.slug, project.slug, Number(linkId));
      setLinkId("");
      toast.success("Repositorio vinculado");
      changed();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const unlink = async (id: number, name: string) => {
    const ok = await confirm({
      title: `¿Desvincular ${name}?`,
      body: "También se borran los code mappings de este proyecto que usan ese repositorio.",
      confirmLabel: "Desvincular",
      danger: true,
    });
    if (!ok) return;
    try {
      await integrationsApi.unlinkProjectRepository(org.slug, project.slug, id);
      toast.success("Repositorio desvinculado");
      changed();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const removeMapping = async (m: CodeMapping) => {
    const ok = await confirm({ title: "¿Eliminar este code mapping?", confirmLabel: "Eliminar", danger: true });
    if (!ok) return;
    try {
      await integrationsApi.deleteCodeMapping(org.slug, project.slug, m.id);
      toast.success("Code mapping eliminado");
      changed();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <div className="page settings-page">
      {header}
      <div className="settings-content">
        <Card id="repos" title="Repositorios del proyecto" description="Se ofrecen primero al crear issues de GitHub desde este proyecto.">
          {projectRepos.length === 0 ? (
            <p className="muted small">Este proyecto no tiene repositorios vinculados.</p>
          ) : (
            <ul className="repo-list">
              {projectRepos.map((r) => (
                <li key={r.id} className="repo-item">
                  <ProviderIcon provider="github" size={16} />
                  <div className="repo-main">
                    <a href={r.url} target="_blank" rel="noreferrer noopener" className="repo-name">
                      {r.fullName}
                    </a>
                    <span className="muted small">
                      rama por defecto <code>{r.defaultBranch}</code>
                    </span>
                  </div>
                  {admin && (
                    <Button type="button" variant="ghost" size="sm" className="text-destructive hover:bg-danger-soft hover:text-destructive" onClick={() => unlink(r.id, r.fullName)}>
                      Desvincular
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {admin && (
            <form className="int-inline-form" onSubmit={link}>
              <label htmlFor="link-repo" className="sr-only">
                Repositorio
              </label>
              <NativeSelect id="link-repo" value={linkId} onChange={(e) => setLinkId(e.target.value)} disabled={!linkable.length}>
                <option value="">{linkable.length ? "Elige un repositorio de la organización" : "No hay más repositorios agregados"}</option>
                {linkable.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.fullName}
                  </option>
                ))}
              </NativeSelect>
              <Button type="submit" variant="outline" disabled={!linkId}>
                <Icon name="link" size={15} /> Vincular
              </Button>
              <Link to={`/${org.slug}/settings/integrations#github`} className={buttonVariants({ variant: "ghost", size: "sm" })}>
                Agregar repositorios
              </Link>
            </form>
          )}
        </Card>

        <Card
          id="code-mappings"
          title="Code mappings"
          description={
            <>
              Si la ruta de un frame empieza con la <strong>raíz del stack</strong>, se reemplaza por la <strong>raíz en el repositorio</strong>.
              Ej.: <code>webpack:///./src/</code> → <code>frontend/src/</code>, o <code>apps/</code> → <code>backend/apps/</code>. Gana
              la raíz más larga; deja la raíz del stack vacía para anteponer la ruta a todo.
            </>
          }
        >
          {mappings.length === 0 && editing !== "new" && <p className="muted small">Aún no hay code mappings.</p>}
          {mappings.length > 0 && (
            <div className="table-scroll">
              <table className="data-table cm-table">
                <thead>
                  <tr>
                    <th scope="col">Repositorio</th>
                    <th scope="col">Raíz del stack</th>
                    <th scope="col">Raíz en el repositorio</th>
                    <th scope="col">Rama</th>
                    {admin && (
                      <th scope="col">
                        <span className="sr-only">Acciones</span>
                      </th>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {mappings.map((m) =>
                    editing !== "new" && editing?.id === m.id ? (
                      <tr key={m.id}>
                        <td colSpan={admin ? 5 : 4}>
                          <MappingForm repos={orgRepos} initial={m} onCancel={() => setEditing(null)} onSaved={saved} />
                        </td>
                      </tr>
                    ) : (
                      <tr key={m.id}>
                        <td className="mono">{m.repository.fullName}</td>
                        <td className="mono">{m.stackRoot || <span className="muted">(todas)</span>}</td>
                        <td className="mono">{m.sourceRoot || <span className="muted">(raíz)</span>}</td>
                        <td className="mono">{m.branch}</td>
                        {admin && (
                          <td className="cm-actions">
                            <Button type="button" variant="ghost" size="icon-xs" aria-label="Editar code mapping" title="Editar" onClick={() => setEditing(m)}>
                              <Icon name="settings" size={14} />
                            </Button>
                            <Button type="button" variant="ghost" size="icon-xs" aria-label="Eliminar code mapping" title="Eliminar" onClick={() => removeMapping(m)}>
                              <Icon name="trash" size={14} />
                            </Button>
                          </td>
                        )}
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            </div>
          )}
          {admin &&
            (editing === "new" ? (
              <MappingForm repos={orgRepos} onCancel={() => setEditing(null)} onSaved={saved} />
            ) : (
              <div className="form-actions">
                <Button type="button" variant="outline" onClick={() => setEditing("new")} disabled={!orgRepos.length}>
                  <Icon name="plus" size={15} /> Nuevo code mapping
                </Button>
              </div>
            ))}
        </Card>

        <Card id="probar" title="Probar una ruta" description="Escribe la ruta de un frame tal como aparece en el stack trace.">
          <MappingTester />
        </Card>
      </div>
    </div>
  );
}

function Card({ id, title, description, children }: { id: string; title: string; description?: ReactNode; children: ReactNode }) {
  return (
    <section id={id} className="settings-card" aria-labelledby={`${id}-title`}>
      <header>
        <h2 id={`${id}-title`}>{title}</h2>
        {description && <p className="muted">{description}</p>}
      </header>
      {children}
    </section>
  );
}

function MappingForm({
  repos,
  initial,
  onCancel,
  onSaved,
}: {
  repos: { id: number; fullName: string; defaultBranch: string }[];
  initial?: CodeMapping;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const { org } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const [value, setValue] = useState<CodeMappingInput>({
    repositoryId: initial?.repository.id ?? repos[0]?.id ?? 0,
    stackRoot: initial?.stackRoot ?? "",
    sourceRoot: initial?.sourceRoot ?? "",
    branch: initial?.branch ?? "",
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const repo = repos.find((r) => r.id === value.repositoryId);
  const set = (patch: Partial<CodeMappingInput>) => setValue((v) => ({ ...v, ...patch }));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (initial) await integrationsApi.updateCodeMapping(org.slug, project.slug, initial.id, value);
      else await integrationsApi.createCodeMapping(org.slug, project.slug, value);
      toast.success(initial ? "Code mapping actualizado" : "Code mapping creado");
      onSaved();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="cm-form" onSubmit={submit}>
      <div className="cm-grid">
        <Field label="Repositorio" htmlFor="cm-repo">
          <NativeSelect id="cm-repo" value={value.repositoryId} onChange={(e) => set({ repositoryId: Number(e.target.value) })}>
            {repos.map((r) => (
              <option key={r.id} value={r.id}>
                {r.fullName}
              </option>
            ))}
          </NativeSelect>
        </Field>
        <Field label="Rama" htmlFor="cm-branch" hint={`Vacío = ${repo?.defaultBranch ?? "rama por defecto"}`}>
          <Input id="cm-branch" className="font-mono text-[13px]" value={value.branch} placeholder={repo?.defaultBranch} onChange={(e) => set({ branch: e.target.value })} />
        </Field>
        <Field label="Raíz del stack" htmlFor="cm-stack" hint="Prefijo de la ruta en el frame, p. ej. webpack:///./src/ o apps/">
          <Input id="cm-stack" className="font-mono text-[13px]" value={value.stackRoot} onChange={(e) => set({ stackRoot: e.target.value })} />
        </Field>
        <Field label="Raíz en el repositorio" htmlFor="cm-source" hint="Carpeta del repositorio que corresponde a esa raíz.">
          <Input id="cm-source" className="font-mono text-[13px]" value={value.sourceRoot} onChange={(e) => set({ sourceRoot: e.target.value })} />
        </Field>
      </div>
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      <div className="form-actions">
        <Button type="button" variant="outline" onClick={onCancel}>
          Cancelar
        </Button>
        <Button type="submit" disabled={busy || !value.repositoryId}>
          {busy && <Spinner size={14} />} Guardar
        </Button>
      </div>
    </form>
  );
}

function MappingTester() {
  const { org } = useOrg();
  const { project } = useProject();
  const [path, setPath] = useState("");
  const [line, setLine] = useState("");
  const [result, setResult] = useState<FrameLink | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);

  const test = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const frame: Pick<Frame, "filename" | "absPath" | "lineno" | "inApp"> = {
        filename: path.trim(),
        absPath: path.trim(),
        lineno: line ? Number(line) : null,
        inApp: true,
      };
      const { links } = await integrationsApi.resolveFrames(org.slug, project.slug, [frame]);
      setResult(links[0]);
    } catch {
      setResult(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="cm-tester" onSubmit={test}>
      <div className="int-inline-form">
        <label htmlFor="cm-test-path" className="sr-only">
          Ruta del frame
        </label>
        <Input
          id="cm-test-path"
          className="font-mono text-[13px]"
          placeholder="webpack:///./src/pages/Checkout.tsx"
          value={path}
          onChange={(e) => {
            setPath(e.target.value);
            setResult(undefined);
          }}
        />
        <label htmlFor="cm-test-line" className="sr-only">
          Línea
        </label>
        <Input id="cm-test-line" className="font-mono text-[13px] cm-line" inputMode="numeric" placeholder="línea" value={line} onChange={(e) => setLine(e.target.value.replace(/\D/g, ""))} />
        <Button type="submit" variant="outline" disabled={busy || !path.trim()}>
          {busy && <Spinner size={14} />} Probar
        </Button>
      </div>
      {result === null && <p className="muted small">Ningún code mapping coincide con esa ruta.</p>}
      {result && (
        <p className="cm-result">
          <ProviderIcon provider="github" size={14} />
          <a href={result.url} target="_blank" rel="noreferrer noopener">
            {result.repository}/{result.path}
          </a>
          <span className="muted small">({result.branch})</span>
        </p>
      )}
    </form>
  );
}
