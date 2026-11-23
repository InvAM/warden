import { useEffect, useState, type FormEvent } from "react";
import { useLocation } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import { OrgSettingsNav } from "../access/OrgSettingsNav";
import { PageHeader } from "../../layout/AppShell";
import { useOrg } from "../../session";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { CodeBlock, CopyButton, EmptyState, ErrorState, Field, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useConfirm, useToast } from "../../components/feedback";
import { SettingsCard } from "../../pages/ProjectSettings";
import { SCOPE_LABEL, releasesApi, type ApiToken } from "./api";
import "./releases.css";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { CheckboxInput } from "../../components/ui/checkbox";

export function TokensPage() {
  const { org, role } = useOrg();
  const location = useLocation();
  useDocumentTitle(`Tokens de API · ${org.name}`);
  useEffect(() => {
    if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
  }, [location.hash]);

  return (
    <div className="page page-narrow">
      <PageHeader
        title="Tokens de API"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: "Organización", to: `/${org.slug}/settings` },
          { label: "Tokens de API" },
        ]}
      >
        <p className="page-sub">
          Autentican <code>sentry-cli</code>, los plugins de Sentry para bundlers y scripts contra la API compatible con
          Sentry de Warden (<code>/api/0/</code>).
        </p>
      </PageHeader>
      <OrgSettingsNav />
      <div className="settings-content">
        <OrgTokensCard admin={isAdmin(role)} />
        <UserTokensCard />
        <UsageCard />
      </div>
    </div>
  );
}

function NewTokenBox({ token, onDone }: { token: ApiToken; onDone: () => void }) {
  return (
    <div className="token-new" role="status">
      <p>
        <Icon name="key" size={16} /> <strong>Copia el token ahora:</strong> no se volverá a mostrar.
      </p>
      <div className="token-value">
        <code>{token.token}</code>
        <CopyButton text={token.token ?? ""} label="Copiar token" />
      </div>
      <Button type="button" variant="ghost" size="sm" onClick={onDone}>
        Ya lo guardé
      </Button>
    </div>
  );
}

function TokenList({ tokens, onRevoke, showCreator }: { tokens: ApiToken[]; onRevoke?: (t: ApiToken) => void; showCreator?: boolean }) {
  return (
    <ul className="token-list">
      {tokens.map((t) => (
        <li key={t.id} className="token-item">
          <div className="token-main">
            <strong>{t.name}</strong>
            <span className="mono muted small">••••{t.tokenLastChars}</span>
            <span className="token-scopes">
              {t.scopes.map((s) => (
                <span key={s} className="token-scope" title={SCOPE_LABEL[s]}>
                  {s}
                </span>
              ))}
            </span>
          </div>
          <div className="token-meta muted small">
            Creado <RelTime value={t.createdAt} />
            {showCreator && t.createdBy && <> por {t.createdBy.name}</>} · último uso{" "}
            {t.lastUsedAt ? <RelTime value={t.lastUsedAt} /> : "nunca"}
            {t.expiresAt && (
              <>
                {" "}
                · expira <RelTime value={t.expiresAt} />
              </>
            )}
          </div>
          {onRevoke && (
            <Button type="button" variant="ghost" size="sm" className="text-destructive hover:bg-danger-soft hover:text-destructive" onClick={() => onRevoke(t)}>
              <Icon name="trash" size={14} /> Revocar
            </Button>
          )}
        </li>
      ))}
    </ul>
  );
}

function OrgTokensCard({ admin }: { admin: boolean }) {
  const { org } = useOrg();
  const toast = useToast();
  const confirm = useConfirm();
  const state = useAsync(() => (admin ? releasesApi.orgTokens(org.slug) : Promise.resolve([] as ApiToken[])), [org.slug, admin]);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<ApiToken | null>(null);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const token = await releasesApi.createOrgToken(org.slug, name.trim());
      setCreated(token);
      setName("");
      state.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const revoke = async (t: ApiToken) => {
    const ok = await confirm({
      title: `¿Revocar «${t.name}»?`,
      body: "Los pipelines que lo usen dejarán de poder subir releases, source maps y símbolos.",
      confirmLabel: "Revocar token",
      danger: true,
    });
    if (!ok) return;
    try {
      await releasesApi.deleteOrgToken(org.slug, t.id);
      state.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <SettingsCard
      id="org-tokens"
      title="Tokens de organización (CI)"
      description={
        <>
          Para CI: crean releases, suben source maps, símbolos y mappings (scope <code>org:ci</code>). Incluyen la URL de
          Warden y la organización, así que basta con <code>SENTRY_AUTH_TOKEN</code>.
        </>
      }
    >
      {!admin ? (
        <p className="muted small">Solo los administradores pueden ver y crear tokens de organización.</p>
      ) : (
        <>
          {created && <NewTokenBox token={created} onDone={() => setCreated(null)} />}
          {state.error ? (
            <ErrorState message={state.error} onRetry={state.reload} />
          ) : !state.data ? (
            <LoadingBlock rows={2} />
          ) : state.data.length === 0 ? (
            <EmptyState icon="key" title="Aún no hay tokens de organización" />
          ) : (
            <TokenList tokens={state.data} onRevoke={revoke} showCreator />
          )}
          <form className="inline-form" onSubmit={create}>
            <label htmlFor="org-token-name" className="sr-only">
              Nombre del token
            </label>
            <Input
              id="org-token-name"
              
              placeholder="Nombre, p. ej. GitHub Actions web"
              value={name}
              maxLength={100}
              onChange={(e) => setName(e.target.value)}
            />
            <Button type="submit" disabled={busy || !name.trim()}>
              {busy ? <Spinner size={14} /> : <Icon name="plus" size={16} />} Crear token
            </Button>
          </form>
        </>
      )}
    </SettingsCard>
  );
}

const DEFAULT_SCOPES = ["org:read", "project:read", "project:releases", "event:read"];

function UserTokensCard() {
  const toast = useToast();
  const confirm = useConfirm();
  const state = useAsync(() => releasesApi.userTokens(), []);
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>(DEFAULT_SCOPES);
  const [expires, setExpires] = useState("");
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<ApiToken | null>(null);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try {
      const token = await releasesApi.createUserToken(name.trim(), scopes, expires ? Number(expires) : null);
      setCreated(token);
      setName("");
      state.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const revoke = async (t: ApiToken) => {
    const ok = await confirm({ title: `¿Revocar «${t.name}»?`, confirmLabel: "Revocar token", danger: true });
    if (!ok) return;
    try {
      await releasesApi.deleteUserToken(t.id);
      state.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };
  const available = state.data?.availableScopes ?? Object.keys(SCOPE_LABEL).filter((s) => s !== "org:ci");

  return (
    <SettingsCard
      id="personal"
      title="Tokens personales"
      description="Actúan en tu nombre, con tu rol en cada organización y solo con los scopes que elijas."
    >
      {created && <NewTokenBox token={created} onDone={() => setCreated(null)} />}
      {state.error ? (
        <ErrorState message={state.error} onRetry={state.reload} />
      ) : !state.data ? (
        <LoadingBlock rows={2} />
      ) : state.data.tokens.length === 0 ? (
        <EmptyState icon="user" title="No tienes tokens personales" />
      ) : (
        <TokenList tokens={state.data.tokens} onRevoke={revoke} />
      )}
      <form className="form-grid token-form" onSubmit={create}>
        <Field label="Nombre" htmlFor="user-token-name">
          <Input
            id="user-token-name"
            
            placeholder="p. ej. sentry-cli en mi laptop"
            value={name}
            maxLength={100}
            onChange={(e) => setName(e.target.value)}
          />
        </Field>
        <fieldset className="token-scope-picker">
          <legend className="field-label">Scopes</legend>
          {available.map((s) => (
            <label key={s} className="scope-row">
              <CheckboxInput
                checked={scopes.includes(s)}
                onChange={(e) => setScopes((prev) => (e.target.checked ? [...prev, s] : prev.filter((x) => x !== s)))}
              />
              <code>{s}</code>
              <span className="muted small">{SCOPE_LABEL[s]}</span>
            </label>
          ))}
        </fieldset>
        <Field label="Expiración" htmlFor="user-token-exp">
          <NativeSelect id="user-token-exp" value={expires} onChange={(e) => setExpires(e.target.value)}>
            <option value="">Nunca</option>
            <option value="30">30 días</option>
            <option value="90">90 días</option>
            <option value="365">1 año</option>
          </NativeSelect>
        </Field>
        <div className="form-actions">
          <Button type="submit" disabled={busy || !name.trim() || scopes.length === 0}>
            {busy ? <Spinner size={14} /> : <Icon name="plus" size={16} />} Crear token personal
          </Button>
        </div>
      </form>
    </SettingsCard>
  );
}

function UsageCard() {
  const { org } = useOrg();
  return (
    <SettingsCard id="usage" title="Uso con sentry-cli">
      <CodeBlock
        lang="bash"
        code={`npm install --save-dev @sentry/cli
export SENTRY_URL=${window.location.origin}
export SENTRY_AUTH_TOKEN=<token>
export SENTRY_ORG=${org.slug}
export SENTRY_PROJECT=<proyecto>
npx sentry-cli info`}
/>
    </SettingsCard>
  );
}
