import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { errorMessage } from "../../api";
import { dsnOrPlaceholder, useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { Icon } from "../../components/Icon";
import { CodeBlock, ErrorState, LoadingBlock } from "../../components/ui";
import { useToast } from "../../components/feedback";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { SettingsCard } from "../../pages/ProjectSettings";
import { formatBytes, replaysApi, type ReplaySettings } from "./api";
import { replaySnippet } from "./snippet";
import "./replays.css";
import { Switch } from "../../components/ui/switch";
import { Label } from "../../components/ui/label";

export function ReplaySettingsPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Configuración de grabaciones · ${project.name}`);
  const state = useAsync(() => replaysApi.settings(org.slug, project.slug), [org.slug, project.slug]);
  const base = `/${org.slug}/${project.slug}`;

  return (
    <div className="page page-narrow">
      <PageHeader
        title="Configuración de grabaciones"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: base },
          { label: "Grabaciones", to: `${base}/replays` },
          { label: "Configuración" },
        ]}
      >
        <p className="page-sub">
          Las grabaciones de sesión muestran lo que el usuario vio y hizo en el navegador. Por eso están <strong>desactivadas por defecto</strong>:
          hasta que las actives, Warden descarta todo lo que envíe el SDK y sólo cuenta los segmentos descartados.
        </p>
      </PageHeader>
      {state.error && !state.data ? (
        <ErrorState message={state.error} onRetry={state.reload} />
      ) : !state.data ? (
        <LoadingBlock rows={6} />
      ) : (
        <div className="settings-content">
          {!state.data.canEdit && <p className="muted small">Sólo administradores y propietarios pueden cambiar esta configuración.</p>}
          <OptInCard settings={state.data} onSaved={state.setData} />
          <UsageCard settings={state.data} />
          <SettingsCard id="sdk" title="Configuración del SDK" description="Con el SDK de JavaScript para navegador (@sentry/browser, @sentry/react, …).">
            <CodeBlock code={replaySnippet(project.platform, dsnOrPlaceholder(project.dsn))} lang="javascript" />
            <p className="field-hint">
              Para mostrar un elemento que sí es seguro, márcalo con la clase <code>sentry-unmask</code>; para ocultar uno entero, con{" "}
              <code>sentry-block</code>.
            </p>
          </SettingsCard>
        </div>
      )}
    </div>
  );
}

function Toggle({
  id,
  checked,
  disabled,
  onChange,
  title,
  children,
}: {
  id: string;
  checked: boolean;
  disabled: boolean;
  onChange: (value: boolean) => void;
  title: string;
  children: ReactNode;
}) {
  return (
    <div className="rp-toggle-row">
      <div>
        <strong id={`${id}-label`}>{title}</strong>
        <div className="muted small rp-toggle-hint">{children}</div>
      </div>
      <div className="flex items-center gap-2">
        <Switch id={id} aria-labelledby={`${id}-label`} checked={checked} disabled={disabled} onCheckedChange={(v) => onChange(v)} />
        <Label htmlFor={id}>{checked ? "Activado" : "Desactivado"}</Label>
      </div>
    </div>
  );
}

function OptInCard({ settings, onSaved }: { settings: ReplaySettings; onSaved: (s: ReplaySettings) => void }) {
  const { org } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  const save = async (patch: Partial<Pick<ReplaySettings, "enabled" | "requireMasking">>) => {
    setBusy(true);
    try {
      const next = await replaysApi.saveSettings(org.slug, project.slug, patch);
      onSaved(next);
      if ("enabled" in patch) toast.success(patch.enabled ? "Grabaciones activadas" : "Grabaciones desactivadas");
      else toast.success("Configuración guardada");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <SettingsCard id="aceptar" title="Privacidad de las grabaciones">
      <Toggle
        id="rp-enabled"
        title="Aceptar grabaciones de sesión"
        checked={settings.enabled}
        disabled={busy || !settings.canEdit}
        onChange={(enabled) => save({ enabled })}
      >
        Desactivado: Warden no guarda nada de las grabaciones (ni el evento ni la grabación) y cuenta lo descartado.
      </Toggle>
      <div className="callout rp-privacy" role="note">
        <Icon name="shield" size={16} />
        <div>
          <p>
            <strong>Qué protege a tus usuarios.</strong> El contenido de la página (textos, campos de formulario, imágenes y videos) depende del
            enmascarado del SDK: <code>maskAllText</code>, <code>maskAllInputs</code> y <code>blockAllMedia</code>, activados por defecto. Warden
            no puede limpiar texto que el SDK envió sin enmascarar.
          </p>
          <p>
            En el servidor, Warden aplica las reglas de <Link to={`/${org.slug}/${project.slug}/privacy`}>Privacidad</Link> al evento de la
            grabación (usuario, URLs, etiquetas) y a los datos propios del SDK dentro de la grabación: mensajes de consola, clics, URLs de
            navegación y peticiones de red.
          </p>
        </div>
      </div>
      <Toggle
        id="rp-masking"
        title="Rechazar grabaciones sin enmascarar"
        checked={settings.requireMasking}
        disabled={busy || !settings.canEdit || !settings.enabled}
        onChange={(requireMasking) => save({ requireMasking })}
      >
        Descarta las grabaciones cuyo SDK desactivó <code>maskAllText</code>, <code>maskAllInputs</code> o <code>blockAllMedia</code>.
      </Toggle>
    </SettingsCard>
  );
}

function UsageCard({ settings }: { settings: ReplaySettings }) {
  const labels = Object.fromEntries(settings.drops.reasons.map((r) => [r.id, r.label]));
  const reasons = Object.entries(settings.drops.byReason)
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1]);
  return (
    <SettingsCard
      id="uso"
      title="Uso y retención"
      description={<>Las grabaciones se guardan comprimidas y se borran a los {settings.retentionDays} días (o antes, según la retención de Privacidad).</>}
    >
      <div className="rp-usage">
        <div>
          <span className="stat-value">{formatCount(settings.usage.replays)}</span>
          <span className="muted small">grabaciones</span>
        </div>
        <div>
          <span className="stat-value">{formatCount(settings.usage.segments)}</span>
          <span className="muted small">segmentos</span>
        </div>
        <div>
          <span className="stat-value">{formatBytes(settings.usage.storedBytes)}</span>
          <span className="muted small">almacenado</span>
        </div>
      </div>
      <h3 className="rp-h3">Segmentos descartados · últimos {settings.drops.days} días</h3>
      {reasons.length === 0 ? (
        <p className="muted small">Ninguno.</p>
      ) : (
        <ul className="rp-drops">
          {reasons.map(([reason, n]) => (
            <li key={reason}>
              <span>{labels[reason] ?? reason}</span>
              <strong>{formatCount(n)}</strong>
            </li>
          ))}
        </ul>
      )}
    </SettingsCard>
  );
}
