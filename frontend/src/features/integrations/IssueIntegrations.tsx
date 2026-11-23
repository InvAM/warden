import { useCanWrite } from "../../session";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import type { IssuePanelProps } from "../../features";
import { Menu, type MenuItem } from "../../components/Menu";
import { Icon } from "../../components/Icon";
import { Field, RelTime, Spinner } from "../../components/ui";
import { useConfirm, useToast } from "../../components/feedback";
import { useAsync } from "../../lib/hooks";
import {
  cachedIntegrations,
  integrationsApi,
  notifyExternalIssuesChanged,
  onExternalIssuesChanged,
  type ExternalIssue,
  type ExternalIssueInput,
  type ProviderKey,
  type Repository,
} from "./api";
import { ExternalStatus, PROVIDER_NAME, ProviderIcon } from "./components";
import "./integrations.css";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import { NativeSelect } from "../../components/ui/native-select";
import { CheckboxInput } from "../../components/ui/checkbox";

type DialogState = { provider: ProviderKey; action: "create" | "link" } | null;

/** Issue header action: "Crear issue en GitHub/Jira" or link an existing one. */
export function ExternalIssueAction(props: IssuePanelProps) {
  const { org } = props;
  const integrations = useAsync(() => cachedIntegrations(org.slug), [org.slug]);
  const [dialog, setDialog] = useState<DialogState>(null);
  const connected = (integrations.data ?? []).map((i) => i.provider);
  if (!connected.length) return null;

  const items: MenuItem[] = [
    ...connected.map((p) => ({
      key: `create-${p}`,
      label: `Crear issue en ${PROVIDER_NAME[p]}`,
      icon: <ProviderIcon provider={p} size={15} />,
      onSelect: () => setDialog({ provider: p, action: "create" }),
    })),
    ...connected.map((p, i) => ({
      key: `link-${p}`,
      label: `Enlazar issue existente de ${PROVIDER_NAME[p]}`,
      icon: <Icon name="link" size={15} />,
      separator: i === 0,
      onSelect: () => setDialog({ provider: p, action: "link" }),
    })),
  ];
  return (
    <>
      <Menu
        label="Issue externo"
        align="end"
        items={items}
        trigger={(p) => (
          <Button type="button" variant="outline" {...p}>
            <Icon name="external" size={16} /> Issue externo <Icon name="chevronDown" size={14} />
          </Button>
        )}
      />
      {dialog && <ExternalIssueDialog {...props} provider={dialog.provider} action={dialog.action} onClose={() => setDialog(null)} />}
    </>
  );
}

function remember(key: string, value?: string): string {
  try {
    if (value !== undefined) localStorage.setItem(key, value);
    return localStorage.getItem(key) ?? "";
  } catch {
    return value ?? "";
  }
}

function ExternalIssueDialog({
  org,
  project,
  issue,
  provider,
  action,
  onClose,
}: IssuePanelProps & { provider: ProviderKey; action: "create" | "link"; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [title, setTitle] = useState(issue.title);
  const [body, setBody] = useState("");
  const [reference, setReference] = useState("");
  // GitHub
  const repoKey = `warden-gh-repo:${org.slug}/${project.slug}`;
  const [repoId, setRepoId] = useState<number | null>(null);
  const [labels, setLabels] = useState<string[]>([]);
  const [assignee, setAssignee] = useState("");
  // Jira
  const jiraKey = `warden-jira-project:${org.slug}`;
  const [projectKey, setProjectKey] = useState(() => remember(jiraKey));
  const [issueTypeId, setIssueTypeId] = useState("");

  useEffect(() => {
    const d = ref.current;
    if (d && !d.open) d.showModal();
  }, []);

  const creating = action === "create";
  const prefill = useAsync(
    () => (creating ? integrationsApi.prefill(org.slug, project.slug, issue.id, provider) : Promise.resolve(null)),
    [org.slug, project.slug, issue.id, provider, creating],
  );
  useEffect(() => {
    if (prefill.data) {
      setTitle(prefill.data.title);
      setBody(prefill.data.body);
    }
  }, [prefill.data]);

  const repos = useAsync(
    () =>
      provider === "github"
        ? Promise.all([integrationsApi.repositories(org.slug), integrationsApi.projectRepositories(org.slug, project.slug)])
        : Promise.resolve(null),
    [org.slug, project.slug, provider],
  );
  const orgRepos = repos.data?.[0] ?? [];
  const projectRepoIds = new Set((repos.data?.[1] ?? []).map((r) => r.id));
  useEffect(() => {
    if (!repos.data || repoId !== null) return;
    const saved = Number(remember(repoKey));
    const preferred =
      orgRepos.find((r) => r.id === saved) ?? orgRepos.find((r) => projectRepoIds.has(r.id)) ?? orgRepos[0] ?? null;
    setRepoId(preferred?.id ?? null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [repos.data]);
  const meta = useAsync(
    () => (provider === "github" && creating && repoId ? integrationsApi.repositoryMeta(org.slug, repoId) : Promise.resolve(null)),
    [org.slug, provider, creating, repoId],
  );

  const jiraProjects = useAsync(
    () => (provider === "jira" && creating ? integrationsApi.jiraProjects(org.slug) : Promise.resolve(null)),
    [org.slug, provider, creating],
  );
  const issueTypes = useAsync(
    () => (provider === "jira" && creating && projectKey ? integrationsApi.jiraIssueTypes(org.slug, projectKey) : Promise.resolve(null)),
    [org.slug, provider, creating, projectKey],
  );
  useEffect(() => {
    const types = issueTypes.data ?? [];
    if (types.length && !types.some((t) => t.id === issueTypeId)) {
      setIssueTypeId((types.find((t) => /bug|error|incidente/i.test(t.name)) ?? types[0]).id);
    }
  }, [issueTypes.data, issueTypeId]);

  const close = () => {
    ref.current?.close();
    onClose();
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const input: ExternalIssueInput = { provider, action };
    if (action === "link") {
      input.reference = reference.trim();
      if (provider === "github" && repoId) input.repositoryId = repoId;
    } else if (provider === "github") {
      Object.assign(input, { repositoryId: repoId ?? undefined, title, body, labels, assignee: assignee || undefined });
      if (repoId) remember(repoKey, String(repoId));
    } else {
      Object.assign(input, { projectKey, issueTypeId, title, body });
      remember(jiraKey, projectKey);
    }
    try {
      const link = await integrationsApi.createExternalIssue(org.slug, project.slug, issue.id, input);
      toast.success(action === "create" ? `Creado ${link.key} en ${PROVIDER_NAME[provider]}` : `Enlazado ${link.key}`);
      notifyExternalIssuesChanged(issue.id);
      close();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const name = PROVIDER_NAME[provider];
  const canSubmit =
    !busy &&
    (action === "link"
      ? reference.trim().length > 0
      : title.trim().length > 0 && (provider === "github" ? !!repoId : !!projectKey && !!issueTypeId));

  return (
    <dialog
      ref={ref}
      className="dialog ext-dialog"
      aria-labelledby="ext-dialog-title"
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      <form className="dialog-body" onSubmit={submit}>
        <h2 id="ext-dialog-title" className="ext-dialog-title">
          <ProviderIcon provider={provider} size={18} />
          {action === "create" ? `Crear issue en ${name}` : `Enlazar issue de ${name}`}
        </h2>

        {provider === "github" && (
          <Field label="Repositorio" htmlFor="ext-repo" hint={action === "link" ? "Sólo se usa si escribes #123." : undefined}>
            {repos.loading && !repos.data ? (
              <Spinner size={14} />
            ) : orgRepos.length === 0 ? (
              <p className="muted small">
                No hay repositorios agregados.{" "}
                {isAdmin(org.role) && <Link to={`/${org.slug}/settings/integrations`}>Agrega uno en Integraciones</Link>}
              </p>
            ) : (
              <NativeSelect id="ext-repo" value={repoId ?? ""} onChange={(e) => setRepoId(Number(e.target.value) || null)}>
                <RepoOptions repos={orgRepos} preferred={projectRepoIds} />
              </NativeSelect>
            )}
          </Field>
        )}

        {action === "link" ? (
          <Field
            label={provider === "github" ? "Issue de GitHub" : "Issue de Jira"}
            htmlFor="ext-ref"
            hint={provider === "github" ? "owner/repo#123, #123 o la URL del issue." : "Clave (OPS-123) o URL del issue."}
          >
            <Input
              id="ext-ref"
              className="font-mono text-[13px]"
              value={reference}
              onChange={(e) => setReference(e.target.value)}
              placeholder={provider === "github" ? "pattern/tienda#123" : "OPS-123"}
              autoFocus
              autoComplete="off"
            />
          </Field>
        ) : (
          <>
            {provider === "jira" && (
              <div className="ext-row">
                <Field label="Proyecto de Jira" htmlFor="ext-jira-project">
                  <NativeSelect
                    id="ext-jira-project"
                    
                    value={projectKey}
                    onChange={(e) => {
                      setProjectKey(e.target.value);
                      setIssueTypeId("");
                    }}
                  >
                    <option value="">{jiraProjects.loading ? "Cargando…" : "Elige un proyecto"}</option>
                    {(jiraProjects.data ?? []).map((p) => (
                      <option key={p.key} value={p.key}>
                        {p.name} ({p.key})
                      </option>
                    ))}
                  </NativeSelect>
                </Field>
                <Field label="Tipo de issue" htmlFor="ext-jira-type">
                  <NativeSelect id="ext-jira-type" value={issueTypeId} onChange={(e) => setIssueTypeId(e.target.value)} disabled={!projectKey}>
                    {(issueTypes.data ?? []).map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}
                      </option>
                    ))}
                  </NativeSelect>
                </Field>
              </div>
            )}
            {jiraProjects.error && <p className="form-error">{jiraProjects.error}</p>}
            <Field label="Título" htmlFor="ext-title">
              <Input id="ext-title" value={title} maxLength={255} onChange={(e) => setTitle(e.target.value)} />
            </Field>
            <Field
              label="Descripción"
              htmlFor="ext-body"
              hint={provider === "github" ? "Markdown. Incluye el enlace al issue de Warden." : "Los bloques ``` se convierten en bloques de código de Jira."}
            >
              <Textarea
                id="ext-body"
                className="font-mono ext-body"
                rows={11}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                placeholder={prefill.loading ? "Preparando la descripción…" : ""}
              />
            </Field>
            {provider === "github" && meta.data && (
              <div className="ext-row">
                <Field label="Etiquetas" htmlFor="ext-labels">
                  {meta.data.labels.length === 0 ? (
                    <p className="muted small">El repositorio no tiene etiquetas.</p>
                  ) : (
                    <div className="ext-labels" id="ext-labels" role="group">
                      {meta.data.labels.map((l) => (
                        <label key={l} className={`ext-label${labels.includes(l) ? " is-on" : ""}`}>
                          <CheckboxInput
                            checked={labels.includes(l)}
                            onChange={() => setLabels((cur) => (cur.includes(l) ? cur.filter((x) => x !== l) : [...cur, l]))}
                          />
                          {l}
                        </label>
                      ))}
                    </div>
                  )}
                </Field>
                <Field label="Asignar a" htmlFor="ext-assignee">
                  <NativeSelect id="ext-assignee" value={assignee} onChange={(e) => setAssignee(e.target.value)}>
                    <option value="">Sin asignar</option>
                    {meta.data.assignees.map((a) => (
                      <option key={a} value={a}>
                        {a}
                      </option>
                    ))}
                  </NativeSelect>
                </Field>
              </div>
            )}
            {meta.error && <p className="form-error">{meta.error}</p>}
          </>
        )}

        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <Button type="button" variant="outline" onClick={close}>
            Cancelar
          </Button>
          <Button type="submit" disabled={!canSubmit}>
            {busy && <Spinner size={14} />}
            {action === "create" ? "Crear issue" : "Enlazar"}
          </Button>
        </div>
      </form>
    </dialog>
  );
}

function RepoOptions({ repos, preferred }: { repos: Repository[]; preferred: Set<number> }) {
  const mine = repos.filter((r) => preferred.has(r.id));
  const others = repos.filter((r) => !preferred.has(r.id));
  const opts = (list: Repository[]) =>
    list.map((r) => (
      <option key={r.id} value={r.id}>
        {r.fullName}
      </option>
    ));
  if (!mine.length || !others.length) return <>{opts(repos)}</>;
  return (
    <>
      <optgroup label="Vinculados a este proyecto">{opts(mine)}</optgroup>
      <optgroup label="Otros repositorios">{opts(others)}</optgroup>
    </>
  );
}

/** Issue sidebar card: GitHub / Jira issues linked to this Warden issue, with their (cached) status. */
export function ExternalIssuesPanel({ org, project, issue }: IssuePanelProps) {
  const canWrite = useCanWrite();
  const toast = useToast();
  const confirm = useConfirm();
  const [links, setLinks] = useState<ExternalIssue[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const integrations = useAsync(() => cachedIntegrations(org.slug), [org.slug]);

  const load = useCallback(
    async (refresh: boolean) => {
      if (refresh) setRefreshing(true);
      try {
        setLinks(await integrationsApi.externalIssues(org.slug, project.slug, issue.id, refresh));
        setError(null);
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        if (refresh) setRefreshing(false);
      }
    },
    [org.slug, project.slug, issue.id],
  );

  useEffect(() => {
    let alive = true;
    // Show the cached status first, then refresh the stale ones from GitHub / Jira.
    load(false).then(() => {
      if (alive) void load(true);
    });
    const off = onExternalIssuesChanged((id) => {
      if (id === issue.id) void load(false);
    });
    return () => {
      alive = false;
      off();
    };
  }, [load, issue.id]);

  const unlink = async (link: ExternalIssue) => {
    const ok = await confirm({
      title: `¿Quitar el enlace a ${link.key}?`,
      body: `El issue seguirá existiendo en ${PROVIDER_NAME[link.provider]}; sólo se quita la relación con Warden.`,
      confirmLabel: "Quitar enlace",
      danger: true,
    });
    if (!ok) return;
    try {
      await integrationsApi.unlinkExternalIssue(org.slug, project.slug, issue.id, link.id);
      setLinks((cur) => (cur ?? []).filter((l) => l.id !== link.id));
      toast.success("Enlace eliminado");
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const noIntegrations = integrations.data && integrations.data.length === 0;
  if (noIntegrations && links && links.length === 0) {
    return (
      <section className="side-card" aria-labelledby="ext-panel-title">
        <div className="side-card-head">
          <h2 id="ext-panel-title">Enlaces externos</h2>
        </div>
        <p className="muted small">
          Conecta GitHub o Jira para crear issues desde aquí y ver su estado.{" "}
          {isAdmin(org.role) && <Link to={`/${org.slug}/settings/integrations`}>Configurar integraciones</Link>}
        </p>
      </section>
    );
  }

  return (
    <section className="side-card" aria-labelledby="ext-panel-title">
      <div className="side-card-head">
        <h2 id="ext-panel-title">Enlaces externos</h2>
        {refreshing && <Spinner size={14} label="Actualizando estado" />}
      </div>
      {error && !links && <p className="muted small">No se pudieron cargar los enlaces.</p>}
      {!links && !error && <p className="muted small">Cargando…</p>}
      {links && links.length === 0 && (
        <p className="muted small">Este issue no está enlazado a GitHub ni a Jira. Usa «Issue externo» arriba.</p>
      )}
      {links && links.length > 0 && (
        <ul className="ext-list">
          {links.map((l) => (
            <li key={l.id} className={`ext-item${l.closed ? " is-closed" : ""}`}>
              <span className="ext-provider" title={PROVIDER_NAME[l.provider]}>
                <ProviderIcon provider={l.provider} size={16} />
              </span>
              <div className="ext-main">
                <a className="ext-key" href={l.url} target="_blank" rel="noreferrer noopener">
                  {l.key} <Icon name="arrowUpRight" size={12} />
                </a>
                {l.title && <span className="ext-title">{l.title}</span>}
                <span className="ext-sub">
                  <ExternalStatus closed={l.closed} status={l.status} provider={l.provider} />
                  {l.statusCheckedAt && (
                    <span className="muted small">
                      · act. <RelTime value={l.statusCheckedAt} />
                    </span>
                  )}
                  {!l.connected && <span className="muted small">· integración desconectada</span>}
                </span>
              </div>
{canWrite && (
              <Button type="button" variant="ghost" size="icon-xs" aria-label={`Quitar enlace a ${l.key}`} title="Quitar enlace" onClick={() => unlink(l)}>
                <Icon name="x" size={14} />
              </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
