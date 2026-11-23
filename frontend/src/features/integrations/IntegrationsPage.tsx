import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import { useOrg } from "../../session";
import { OrgSettingsNav } from "../access/OrgSettingsNav";
import { PageHeader } from "../../layout/AppShell";
import { Icon } from "../../components/Icon";
import { CopyButton, EmptyState, ErrorState, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { useConfirm, useToast } from "../../components/feedback";
import { LoadSwap } from "../../components/motion";
import { useAsync, useDebounced, useDocumentTitle } from "../../lib/hooks";
import { integrationsApi, invalidateIntegrations, type Integration, type Repository } from "./api";
import { ProviderIcon } from "./components";
import "./integrations.css";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Label } from "../../components/ui/label";

const GITHUB_TOKEN_URL = "https://github.com/settings/personal-access-tokens/new";
const JIRA_TOKEN_URL = "https://id.atlassian.com/manage-profile/security/api-tokens";

/** Organization settings → Integraciones (GitHub, Jira, Slack). */
export function IntegrationsPage() {
  const { org, role } = useOrg();
  useDocumentTitle(`Integraciones · ${org.name}`);
  const admin = isAdmin(role);
  const state = useAsync(() => integrationsApi.list(org.slug), [org.slug]);
  const github = state.data?.find((i) => i.provider === "github") ?? null;
  const jira = state.data?.find((i) => i.provider === "jira") ?? null;
  const changed = () => {
    invalidateIntegrations(org.slug);
    state.reload();
  };

  return (
    <div className="page page-narrow settings-page">
      <PageHeader
        title="Integraciones"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: "Organización", to: `/${org.slug}/settings` }, { label: "Integraciones" }]}
      >
        <p className="page-sub muted">
          Conecta Warden con GitHub y Jira para crear issues desde un error, enlazar los existentes y abrir el código de cada
          frame del stack trace.
        </p>
        {!admin && (
          <p className="callout callout-sm">
            <Icon name="shield" size={14} /> Sólo administradores y propietarios pueden conectar o cambiar integraciones. Tú puedes
            usarlas desde cada issue.
          </p>
        )}
      </PageHeader>
      <OrgSettingsNav />
      {state.error && !state.data ? (
        <ErrorState message={state.error} onRetry={state.reload} />
      ) : (
        <LoadSwap loading={!state.data} skeleton={<LoadingBlock rows={6} />}>
          <div className="settings-content integrations-grid stagger">
            <GitHubCard integration={github} admin={admin} onChange={changed} />
            <JiraCard integration={jira} admin={admin} onChange={changed} />
            <SlackCard />
          </div>
        </LoadSwap>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- A7: status cards

type CardStatus = "off" | "on" | "error";

const STATUS_LABEL: Record<CardStatus, string> = { off: "No conectado", on: "Conectado", error: "Con error" };

function statusOf(integration: Integration | null, justConnected: boolean): CardStatus {
  if (integration) return integration.status === "error" ? "error" : "on";
  return justConnected ? "on" : "off";
}

/**
 * A status card: logo, name, a clear "No conectado / Conectado ✓" pill, and the body. `celebrate` plays the
 * one-off success moment (the check pops in and the logo's ring pulses once) right after connecting.
 */
function IntCard({
  id,
  provider,
  title,
  status,
  celebrate = false,
  description,
  children,
}: {
  id: string;
  provider: "github" | "jira" | "slack";
  title: string;
  status?: CardStatus;
  celebrate?: boolean;
  description?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section
      id={id}
      className={`settings-card int-card is-${status ?? "info"}${celebrate ? " is-celebrating" : ""}`}
      aria-labelledby={`${id}-title`}
    >
      <header className="int-card-head">
        <span className={`int-logo int-logo-${provider}`}>
          <ProviderIcon provider={provider} size={20} />
          {status === "on" && (
            <span className="int-logo-check" aria-hidden="true">
              <Icon name="check" size={10} />
            </span>
          )}
        </span>
        <div className="int-card-titles">
          <h2 id={`${id}-title`} className="int-title">
            {title}
          </h2>
          {description && <p className="muted">{description}</p>}
        </div>
        {status && (
          <span className={`int-state is-${status}`} role="status">
            {status === "on" && <Icon name="check" size={12} />}
            {status === "error" && <Icon name="alert" size={12} />}
            {STATUS_LABEL[status]}
          </span>
        )}
      </header>
      {children}
    </section>
  );
}

/** Plays the success moment for ~2 s after a connection, then settles. */
function useCelebration(): [boolean, () => void] {
  const [on, setOn] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const fire = () => {
    setOn(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setOn(false), 2200);
  };
  return [on, fire];
}

function ConnectedInfo({ integration, rows }: { integration: Integration; rows: [string, string | null | undefined][] }) {
  return (
    <>
      {integration.status === "error" && integration.lastError && (
        <p className="inline-error" role="alert">
          {integration.lastError} Vuelve a conectar con un token válido.
        </p>
      )}
      <dl className="int-facts">
        {rows
          .filter(([, v]) => v)
          .map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        <div>
          <dt>Conectado</dt>
          <dd>
            <RelTime value={integration.createdAt} />
            {integration.createdBy ? ` por ${integration.createdBy}` : ""}
          </dd>
        </div>
      </dl>
    </>
  );
}

function useDisconnect(integration: Integration | null, label: string, onChange: () => void) {
  const { org } = useOrg();
  const confirm = useConfirm();
  const toast = useToast();
  return async () => {
    if (!integration) return;
    const ok = await confirm({
      title: `¿Desconectar ${label}?`,
      body: "Se borra el token guardado. Los issues ya enlazados se conservan, pero su estado dejará de actualizarse.",
      confirmLabel: "Desconectar",
      danger: true,
    });
    if (!ok) return;
    try {
      await integrationsApi.disconnect(org.slug, integration.id);
      toast.success(`${label} desconectado`);
      onChange();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
}

/** What the integration enables, shown while it is not connected (the "why" before the "how"). */
function Benefits({ items }: { items: string[] }) {
  return (
    <ul className="int-benefits">
      {items.map((b) => (
        <li key={b}>
          <Icon name="check" size={13} /> {b}
        </li>
      ))}
    </ul>
  );
}

interface StepDef {
  title: ReactNode;
  done: boolean;
  body: ReactNode;
}

/**
 * A7: "Conectar" opens this stepper. The numbered nodes are joined by a line that lights up as each step is
 * completed, so progress is visible without reading. Step 1 always links straight to the page that creates
 * the token. Esc cancels; on close, focus goes back to the card's action.
 */
function ConnectStepper({
  id,
  steps,
  error,
  busy,
  canSubmit,
  submitLabel,
  busyLabel,
  onSubmit,
  onCancel,
}: {
  id: string;
  steps: StepDef[];
  error: string | null;
  busy: boolean;
  canSubmit: boolean;
  submitLabel: string;
  busyLabel: string;
  onSubmit: (e: FormEvent) => void;
  onCancel: () => void;
}) {
  const ref = useRef<HTMLFormElement>(null);
  useEffect(() => {
    // Land on the first actionable thing (the "create token" link) when the stepper opens.
    ref.current?.querySelector<HTMLElement>("a, input")?.focus();
    // On close the stepper unmounts and takes focus with it: hand focus back to the card's action
    // ("Conectar" / "Cambiar token") instead of dropping keyboard users at the top of the page.
    const card = ref.current?.parentElement;
    return () => {
      requestAnimationFrame(() => {
        if (card?.isConnected && (document.activeElement === document.body || !document.activeElement)) {
          card.querySelector<HTMLElement>("button:not([disabled])")?.focus();
        }
      });
    };
  }, []);
  const doneCount = steps.filter((s) => s.done).length;
  return (
    <form
      ref={ref}
      className="int-stepper"
      onSubmit={onSubmit}
      aria-labelledby={`${id}-stepper-title`}
      onKeyDown={(e) => {
        if (e.key === "Escape" && !busy) {
          e.stopPropagation();
          onCancel();
        }
      }}
    >
      <p id={`${id}-stepper-title`} className="sr-only">
        Conectar en {steps.length} pasos. {doneCount} de {steps.length} completos.
      </p>
      <ol className="int-steps">
        {steps.map((s, i) => (
          <li key={i} className={`int-step${s.done ? " is-done" : ""}`}>
            <span className="int-step-n" aria-hidden="true">
              {s.done ? <Icon name="check" size={13} /> : i + 1}
            </span>
            <div className="int-step-body">
              <h3 className="int-step-title">
                {s.title}
                {s.done && <span className="sr-only"> (completo)</span>}
              </h3>
              {s.body}
            </div>
          </li>
        ))}
      </ol>
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      <div className="form-actions int-stepper-actions">
        <Button type="button" variant="ghost" onClick={onCancel} disabled={busy}>
          Cancelar
        </Button>
        <Button type="submit" disabled={busy || !canSubmit}>
          {busy && <Spinner size={14} />} {busy ? busyLabel : submitLabel}
        </Button>
      </div>
    </form>
  );
}

function TokenLink({ href, children, onVisit }: { href: string; children: ReactNode; onVisit: () => void }) {
  return (
    <Button asChild variant="outline" size="sm" className="int-token-link justify-self-start">
      <a href={href} target="_blank" rel="noreferrer noopener" onClick={onVisit}>
        {children} <Icon name="external" size={13} />
        <span className="sr-only">(se abre en otra pestaña)</span>
      </a>
    </Button>
  );
}

const dangerGhost = "text-destructive hover:bg-danger-soft hover:text-destructive";

// ---------------------------------------------------------------- GitHub

function GitHubCard({ integration, admin, onChange }: { integration: Integration | null; admin: boolean; onChange: () => void }) {
  const { org } = useOrg();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [visited, setVisited] = useState(false);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const [justConnected, setJustConnected] = useState(false);
  const [celebrate, fire] = useCelebration();
  const disconnect = useDisconnect(integration, "GitHub", onChange);
  const status = statusOf(integration, justConnected);
  useEffect(() => {
    if (integration) setJustConnected(false);
  }, [integration]);

  const close = () => {
    setOpen(false);
    setError(null);
    setToken("");
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await integrationsApi.connectGitHub(org.slug, token.trim());
      setToken("");
      setOpen(false);
      if (result.webhookSecret) setSecret(result.webhookSecret);
      if (!integration) {
        setJustConnected(true);
        fire();
      }
      toast.success(`GitHub conectado como ${result.config.login}`);
      onChange();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const regenerate = async () => {
    if (!integration) return;
    try {
      const { webhookSecret } = await integrationsApi.regenerateWebhookSecret(org.slug, integration.id);
      setSecret(webhookSecret);
      toast.success("Nuevo secreto generado: actualízalo en GitHub");
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const stepper = (
    <ConnectStepper
      id="github"
      error={error}
      busy={busy}
      canSubmit={!!token.trim()}
      submitLabel={integration ? "Actualizar token" : "Conectar GitHub"}
      busyLabel="Verificando con GitHub…"
      onSubmit={submit}
      onCancel={close}
      steps={[
        {
          title: "Crea un token en GitHub",
          done: visited || !!token.trim(),
          body: (
            <>
              <p className="muted small">
                Un <em>fine-grained token</em> con acceso a los repositorios de tus proyectos y estos permisos:{" "}
                <strong>Issues: Read and write</strong> y <strong>Metadata: Read</strong>.
              </p>
              <TokenLink href={GITHUB_TOKEN_URL} onVisit={() => setVisited(true)}>
                Crear token en GitHub
              </TokenLink>
            </>
          ),
        },
        {
          title: "Pega el token aquí",
          done: !!token.trim(),
          body: (
            <>
              <Label htmlFor="gh-token" className="sr-only">
                Token de acceso de GitHub
              </Label>
              <Input
                id="gh-token"
                className="font-mono text-[13px]"
                type="password"
                autoComplete="off"
                spellCheck={false}
                placeholder="github_pat_…"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                aria-describedby="gh-token-hint"
              />
              <p className="field-hint" id="gh-token-hint">
                Se guarda cifrado y nunca se vuelve a mostrar.
              </p>
            </>
          ),
        },
        {
          title: integration ? "Actualiza la conexión" : "Conecta",
          done: false,
          body: <p className="muted small">Warden verifica el token con GitHub antes de guardarlo.</p>,
        },
      ]}
    />
  );

  return (
    <IntCard
      id="github"
      provider="github"
      title="GitHub"
      status={status}
      celebrate={celebrate}
      description="Crea issues desde Warden, enlaza los existentes y abre en GitHub el código de cada frame (con code mappings)."
    >
      {!integration ? (
        justConnected ? (
          <p className="muted small int-loading">
            <Spinner size={12} /> Cargando la conexión…
          </p>
        ) : !admin ? (
          <p className="muted">GitHub no está conectado. Pide a un administrador o propietario de la organización que lo conecte.</p>
        ) : open ? (
          stepper
        ) : (
          <div className="int-off">
            <Benefits items={["Crear issues de GitHub desde un error", "Ver el estado del issue enlazado", "«Abrir en GitHub» en cada frame"]} />
            <Button type="button" onClick={() => setOpen(true)}>
              <Icon name="plug" size={15} /> Conectar
            </Button>
          </div>
        )
      ) : (
        <>
          <ConnectedInfo
            integration={integration}
            rows={[
              ["Cuenta", integration.config.login],
              ["Autenticación", integration.config.auth === "app" ? "GitHub App" : "Token personal"],
            ]}
          />
          {admin &&
            (open ? (
              stepper
            ) : (
              <div className="form-actions int-actions">
                <Button type="button" variant="outline" onClick={() => setOpen(true)}>
                  <Icon name="key" size={15} /> Cambiar token
                </Button>
                <Button type="button" variant="ghost" className={dangerGhost} onClick={disconnect}>
                  Desconectar
                </Button>
              </div>
            ))}
          {admin && integration.webhookUrl && (
            <div className="int-sub">
              <h3>Webhook (opcional)</h3>
              <p className="muted small">
                Para que los issues enlazados se marquen cerrados al cerrarse en GitHub, crea un webhook en el repositorio u
                organización con esta URL, tipo de contenido <code>application/json</code>, el secreto y el evento <strong>Issues</strong>.
              </p>
              <div className="int-copy">
                <code>{integration.webhookUrl}</code>
                <CopyButton text={integration.webhookUrl} compact label="Copiar URL" />
              </div>
              {secret ? (
                <div className="callout int-secret" role="status">
                  <strong>Secreto del webhook</strong> (cópialo ahora, no se volverá a mostrar):
                  <div className="int-copy">
                    <code>{secret}</code>
                    <CopyButton text={secret} compact label="Copiar secreto" />
                  </div>
                </div>
              ) : (
                <Button type="button" variant="outline" size="sm" onClick={regenerate}>
                  <Icon name="refresh" size={14} /> {integration.hasWebhookSecret ? "Regenerar secreto" : "Generar secreto"}
                </Button>
              )}
            </div>
          )}
          <OrgRepositories admin={admin} />
        </>
      )}
    </IntCard>
  );
}

function OrgRepositories({ admin }: { admin: boolean }) {
  const { org, projects } = useOrg();
  const toast = useToast();
  const confirm = useConfirm();
  const repos = useAsync(() => integrationsApi.repositories(org.slug), [org.slug]);
  const [adding, setAdding] = useState(false);
  const names = new Map((projects.data ?? []).map((p) => [p.slug, p.name]));

  const remove = async (repo: Repository) => {
    const ok = await confirm({
      title: `¿Quitar ${repo.fullName}?`,
      body: "También se borran sus code mappings en todos los proyectos. Los issues de GitHub ya enlazados se conservan.",
      confirmLabel: "Quitar repositorio",
      danger: true,
    });
    if (!ok) return;
    try {
      await integrationsApi.removeRepository(org.slug, repo.id);
      toast.success(`${repo.fullName} quitado`);
      repos.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <div className="int-sub">
      <div className="int-sub-head">
        <h3>Repositorios</h3>
        {admin && !adding && (
          <Button type="button" variant="outline" size="sm" onClick={() => setAdding(true)}>
            <Icon name="plus" size={14} /> Agregar repositorio
          </Button>
        )}
      </div>
      {adding && (
        <RepoPicker
          onDone={() => {
            setAdding(false);
            repos.reload();
          }}
          onCancel={() => setAdding(false)}
        />
      )}
      {repos.error && <p className="form-error">{repos.error}</p>}
      {repos.data && repos.data.length === 0 && !adding && (
        <p className="muted small">Agrega los repositorios donde vive el código de tus proyectos para vincularlos y crear issues.</p>
      )}
      {repos.data && repos.data.length > 0 && (
        <ul className="repo-list stagger">
          {repos.data.map((r) => (
            <li key={r.id} className="repo-item">
              <ProviderIcon provider="github" size={16} />
              <div className="repo-main">
                <a href={r.url} target="_blank" rel="noreferrer noopener" className="repo-name">
                  {r.fullName}
                </a>
                <span className="muted small">
                  rama por defecto <code>{r.defaultBranch}</code>
                  {r.private ? " · privado" : ""}
                </span>
                {r.projects.length > 0 && (
                  <span className="repo-projects">
                    {r.projects.map((slug) => (
                      <Link key={slug} to={`/${org.slug}/${slug}/settings/repositories`} className="fb-chip">
                        {names.get(slug) ?? slug}
                      </Link>
                    ))}
                  </span>
                )}
              </div>
              {admin && (
                <Button type="button" variant="ghost" size="icon-xs" aria-label={`Quitar ${r.fullName}`} title="Quitar" onClick={() => remove(r)}>
                  <Icon name="trash" size={15} />
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function RepoPicker({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const { org } = useOrg();
  const toast = useToast();
  const [query, setQuery] = useState("");
  const debounced = useDebounced(query, 300);
  const remote = useAsync(() => integrationsApi.remoteRepos(org.slug), [org.slug]);
  const [busy, setBusy] = useState<string | null>(null);
  const q = debounced.trim().toLowerCase();
  const list = (remote.data ?? []).filter((r) => !q || r.fullName.toLowerCase().includes(q)).slice(0, 50);
  const manual = /^[\w.-]+\/[\w.-]+$/.test(query.trim()) && !list.some((r) => r.fullName === query.trim());

  const add = async (fullName: string) => {
    setBusy(fullName);
    try {
      const repo = await integrationsApi.addRepository(org.slug, fullName);
      toast.success(`${repo.fullName} agregado`);
      onDone();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div
      className="repo-picker"
      onKeyDown={(e) => {
        if (e.key === "Escape" && !busy) {
          e.stopPropagation();
          onCancel();
        }
      }}
    >
      <div className="search-box">
        <Icon name="search" size={16} />
        <label htmlFor="repo-search" className="sr-only">
          Buscar repositorio
        </label>
        <Input
          id="repo-search"
          className="h-[34px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0"
          placeholder="Buscar en tus repositorios de GitHub o escribe owner/nombre"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          autoFocus
        />
        <Button type="button" variant="ghost" size="sm" onClick={onCancel}>
          Cerrar
        </Button>
      </div>
      {remote.loading && <LoadingBlock rows={3} label="Cargando repositorios de GitHub…" />}
      {remote.error && <p className="form-error">{remote.error}</p>}
      {remote.data && list.length === 0 && !manual && (
        <EmptyState icon="search" title="Ningún repositorio coincide">
          El token sólo ve los repositorios a los que le diste acceso. Si no aparece, escribe <code>owner/nombre</code> para agregarlo
          igual.
        </EmptyState>
      )}
      <ul className="repo-options">
        {manual && (
          <li>
            <span className="mono">{query.trim()}</span>
            <Button type="button" variant="outline" size="sm" disabled={!!busy} onClick={() => add(query.trim())}>
              {busy === query.trim() ? <Spinner size={12} /> : <Icon name="plus" size={14} />} Agregar
            </Button>
          </li>
        )}
        {list.map((r) => (
          <li key={r.fullName}>
            <span>
              <span className="mono">{r.fullName}</span>
              {r.private && <span className="tag-pill">privado</span>}
            </span>
            {r.added ? (
              <span className="muted small">
                <Icon name="check" size={13} /> Agregado
              </span>
            ) : (
              <Button type="button" variant="outline" size="sm" disabled={!!busy} onClick={() => add(r.fullName)}>
                {busy === r.fullName ? <Spinner size={12} /> : <Icon name="plus" size={14} />} Agregar
              </Button>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

// ---------------------------------------------------------------- Jira

function JiraCard({ integration, admin, onChange }: { integration: Integration | null; admin: boolean; onChange: () => void }) {
  const { org } = useOrg();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [visited, setVisited] = useState(false);
  const [siteUrl, setSiteUrl] = useState(integration?.config.siteUrl ?? "");
  const [email, setEmail] = useState(integration?.config.email ?? "");
  const [apiToken, setApiToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [justConnected, setJustConnected] = useState(false);
  const [celebrate, fire] = useCelebration();
  const disconnect = useDisconnect(integration, "Jira", onChange);
  const status = statusOf(integration, justConnected);
  useEffect(() => {
    if (integration) setJustConnected(false);
  }, [integration]);

  const siteOk = /^(https?:\/\/)?[^\s/]+\.[^\s/]+/.test(siteUrl.trim());
  const emailOk = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim());

  const close = () => {
    setOpen(false);
    setError(null);
    setApiToken("");
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await integrationsApi.connectJira(org.slug, siteUrl.trim(), email.trim(), apiToken.trim());
      setApiToken("");
      setOpen(false);
      if (!integration) {
        setJustConnected(true);
        fire();
      }
      toast.success("Jira conectado");
      onChange();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const stepper = (
    <ConnectStepper
      id="jira"
      error={error}
      busy={busy}
      canSubmit={siteOk && emailOk && !!apiToken.trim()}
      submitLabel={integration ? "Guardar" : "Conectar Jira"}
      busyLabel="Verificando con Jira…"
      onSubmit={submit}
      onCancel={close}
      steps={[
        {
          title: "Crea un API token en Atlassian",
          done: visited || !!apiToken.trim(),
          body: (
            <>
              <p className="muted small">
                Con la cuenta que creará los issues (puede ser un usuario bot). Necesita permiso para crear issues en los proyectos
                que usarás.
              </p>
              <TokenLink href={JIRA_TOKEN_URL} onVisit={() => setVisited(true)}>
                Crear API token
              </TokenLink>
            </>
          ),
        },
        {
          title: "Indica el sitio y la cuenta",
          done: siteOk && emailOk,
          body: (
            <div className="int-form-row">
              <div className="field">
                <Label className="field-label" htmlFor="jira-site">
                  Sitio de Jira Cloud
                </Label>
                <Input id="jira-site" placeholder="https://tu-empresa.atlassian.net" value={siteUrl} onChange={(e) => setSiteUrl(e.target.value)} />
              </div>
              <div className="field">
                <Label className="field-label" htmlFor="jira-email">
                  Correo de la cuenta
                </Label>
                <Input id="jira-email" type="email" placeholder="bot@pattern.pe" value={email} onChange={(e) => setEmail(e.target.value)} />
              </div>
            </div>
          ),
        },
        {
          title: "Pega el token y conecta",
          done: !!apiToken.trim() && siteOk && emailOk,
          body: (
            <>
              <Label htmlFor="jira-token" className="sr-only">
                API token de Jira
              </Label>
              <Input
                id="jira-token"
                className="font-mono text-[13px]"
                type="password"
                autoComplete="off"
                value={apiToken}
                onChange={(e) => setApiToken(e.target.value)}
                aria-describedby="jira-token-hint"
              />
              <p className="field-hint" id="jira-token-hint">
                Se guarda cifrado. Warden lo verifica con Jira antes de guardarlo.
              </p>
            </>
          ),
        },
      ]}
    />
  );

  return (
    <IntCard
      id="jira"
      provider="jira"
      title="Jira Cloud"
      status={status}
      celebrate={celebrate}
      description="Crea issues de Jira con el resumen del error (descripción en formato Atlassian) o enlaza los existentes y ve su estado."
    >
      {!integration ? (
        justConnected ? (
          <p className="muted small int-loading">
            <Spinner size={12} /> Cargando la conexión…
          </p>
        ) : !admin ? (
          <p className="muted">Jira no está conectado. Pide a un administrador o propietario de la organización que lo conecte.</p>
        ) : open ? (
          stepper
        ) : (
          <div className="int-off">
            <Benefits items={["Crear issues de Jira desde un error", "Enlazar issues existentes", "Ver su estado sin salir de Warden"]} />
            <Button type="button" onClick={() => setOpen(true)}>
              <Icon name="plug" size={15} /> Conectar
            </Button>
          </div>
        )
      ) : (
        <>
          <ConnectedInfo
            integration={integration}
            rows={[
              ["Sitio", integration.config.siteUrl],
              ["Cuenta", integration.config.email],
            ]}
          />
          {admin &&
            (open ? (
              stepper
            ) : (
              <div className="form-actions int-actions">
                <Button type="button" variant="outline" onClick={() => setOpen(true)}>
                  <Icon name="key" size={15} /> Cambiar credenciales
                </Button>
                <Button type="button" variant="ghost" className={dangerGhost} onClick={disconnect}>
                  Desconectar
                </Button>
              </div>
            ))}
        </>
      )}
    </IntCard>
  );
}

// ---------------------------------------------------------------- Slack (info)

function SlackCard() {
  const { org, projects } = useOrg();
  return (
    <IntCard
      id="slack"
      provider="slack"
      title="Slack"
      description="Las alertas a Slack se configuran por proyecto con un webhook entrante (Incoming Webhook)."
    >
      <p className="muted small">
        En Slack crea una app con <em>Incoming Webhooks</em>, copia la URL del canal y pégala en Configuración del proyecto →
        Alertas. Warden envía allí los nuevos errores y las regresiones.
      </p>
      {(projects.data ?? []).length > 0 && (
        <ul className="slack-projects">
          {(projects.data ?? []).map((p) => (
            <li key={p.id}>
              <Link to={`/${org.slug}/${p.slug}/settings#alertas`}>
                {p.name} <Icon name="chevronRight" size={13} />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </IntCard>
  );
}
