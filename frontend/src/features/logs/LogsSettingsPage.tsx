import { Button, buttonVariants } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Term } from "../../components/Term";
import { Icon } from "../../components/Icon";
import { Disclosure } from "../../components/Disclosure";
import { SectionTabs } from "../../components/SectionTabs";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { CodeBlock, ErrorState, Field, LoadingBlock } from "../../components/ui";
import { Tabs } from "../../components/Tabs";
import { BarChart } from "../../components/Charts";
import { useToast } from "../../components/feedback";
import { errorMessage, isAdmin } from "../../api";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { logsApi, type LogSettings, type LogUsage } from "./api";
import { formatBytes } from "./shared";
import { AgentSetup } from "./AgentSetup";
import { SNIPPETS, snippet, snippetFor, type Snippet } from "./snippets";
import "./logs.css";

function UsagePanel({ usage }: { usage: LogUsage }) {
  const today = usage.today;
  const pct = usage.quotaBytes ? Math.min(100, (today.acceptedBytes / usage.quotaBytes) * 100) : 0;
  const dropped = today.droppedQuota + today.droppedRate + today.droppedCardinality + today.droppedInvalid + today.droppedScrub;
  return (
    <section className="panel logs-panel" aria-labelledby="logs-usage-title">
      <h2 id="logs-usage-title" className="panel-title">
        Uso de hoy (UTC)
      </h2>
      <div className="logs-tiles">
        <div className="logs-tile">
          <span>Líneas aceptadas</span>
          <strong>{formatCount(today.acceptedLines)}</strong>
        </div>
        <div className="logs-tile">
          <span>Volumen</span>
          <strong>{formatBytes(today.acceptedBytes)}</strong>
          <small>{usage.quotaBytes ? `de ${formatBytes(usage.quotaBytes)} diarios` : "sin cuota diaria"}</small>
        </div>
        <div className={`logs-tile${dropped ? " is-hot" : ""}`}>
          <span>Descartadas</span>
          <strong>{formatCount(dropped)}</strong>
        </div>
        <div className="logs-tile">
          <span>Con datos personales ocultos</span>
          <strong>{formatCount(today.scrubbedLines)}</strong>
        </div>
        <div className="logs-tile">
          <span>Streams</span>
          <strong>
            {formatCount(usage.streamCount)} / {formatCount(usage.maxStreams)}
          </strong>
        </div>
        <div className="logs-tile">
          <span>Retención</span>
          <strong>{usage.retentionDays} días</strong>
        </div>
      </div>
      {usage.quotaBytes > 0 && (
        <div className="logs-quota" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)} aria-label="Cuota diaria usada">
          <div className={`logs-quota-fill${pct >= 90 ? " is-hot" : ""}`} style={{ width: `${pct}%` }} />
        </div>
      )}
      {dropped > 0 && (
        <ul className="logs-dropped small">
          {today.droppedQuota > 0 && <li>{formatCount(today.droppedQuota)} por cuota diaria agotada</li>}
          {today.droppedRate > 0 && <li>{formatCount(today.droppedRate)} por límite por minuto (429)</li>}
          {today.droppedCardinality > 0 && <li>{formatCount(today.droppedCardinality)} por cardinalidad de etiquetas (demasiados streams o etiquetas inválidas)</li>}
          {today.droppedInvalid > 0 && <li>{formatCount(today.droppedInvalid)} con fecha fuera de la retención</li>}
          {today.droppedScrub > 0 && <li>{formatCount(today.droppedScrub)} porque falló el filtro de privacidad</li>}
        </ul>
      )}
      <h3 className="logs-subtitle">Últimos {usage.days.length} días</h3>
      <BarChart
        data={usage.days.map((d) => d.acceptedLines)}
        buckets={usage.days.map((d) => new Date(`${d.date}T00:00:00Z`))}
        formatBucket={(d) => d.toISOString().slice(0, 10)}
        formatTick={(d) => d.toISOString().slice(5, 10)}
        unit="líneas"
        label="Líneas aceptadas por día"
      />
    </section>
  );
}

function LimitsForm({ settings, onSaved }: { settings: LogSettings; onSaved: (s: LogSettings) => void }) {
  const { org } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const [form, setForm] = useState({
    retentionDays: settings.retentionDays?.toString() ?? "",
    dailyQuotaMb: settings.dailyQuotaMb?.toString() ?? "",
    rateLimitPerMinute: settings.rateLimitPerMinute?.toString() ?? "",
    maxStreams: settings.maxStreams?.toString() ?? "",
  });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const admin = isAdmin(org.role);
  const num = (v: string) => (v.trim() === "" ? null : Number(v));
  const dirty =
    num(form.retentionDays) !== settings.retentionDays ||
    num(form.dailyQuotaMb) !== settings.dailyQuotaMb ||
    num(form.rateLimitPerMinute) !== settings.rateLimitPerMinute ||
    num(form.maxStreams) !== settings.maxStreams;
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const saved = await logsApi.updateSettings(org.slug, project.slug, {
        retentionDays: num(form.retentionDays),
        dailyQuotaMb: num(form.dailyQuotaMb),
        rateLimitPerMinute: num(form.rateLimitPerMinute),
        maxStreams: num(form.maxStreams),
      });
      onSaved(saved);
      toast.success("Límites de logs guardados");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };
  const field = (key: keyof typeof form, label: string, hint: string, def: number) => (
    <Field label={label} htmlFor={`logs-${key}`} hint={`${hint} Vacío = valor por defecto (${formatCount(def)}).`}>
      <Input
        id={`logs-${key}`}
        
        type="number"
        min={0}
        value={form[key]}
        placeholder={String(def)}
        disabled={!admin}
        onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))}
      />
    </Field>
  );
  return (
    <form className="panel logs-panel" onSubmit={submit} aria-labelledby="logs-limits-title">
      <h2 id="logs-limits-title" className="panel-title">
        Retención y límites
      </h2>
      <div className="logs-form-grid">
        {field("retentionDays", "Retención (días)", `Máximo ${settings.defaults.maxRetentionDays}.`, settings.defaults.retentionDays)}
        {field("dailyQuotaMb", "Cuota diaria (MB)", "0 = sin límite.", settings.defaults.dailyQuotaMb)}
        {field("rateLimitPerMinute", "Líneas por minuto", "0 = sin límite; al superarlo se responde 429.", settings.defaults.rateLimitPerMinute)}
        {field("maxStreams", "Streams máximos", "Combinaciones distintas de etiquetas.", settings.defaults.maxStreams)}
      </div>
      <p className="muted small">
        Por stream: hasta {settings.limits.maxLabelsPerStream} etiquetas, nombres de {settings.limits.maxLabelNameLength} caracteres y valores de{" "}
        {settings.limits.maxLabelValueLength}. Líneas de hasta {formatBytes(settings.limits.maxLineBytes)} (se truncan) y{" "}
        {formatCount(settings.limits.maxLinesPerRequest)} líneas por envío.
      </p>
      {error && <p className="form-error" role="alert">{error}</p>}
      {admin ? (
        <Button type="submit" disabled={saving || !dirty} title={dirty ? undefined : "Sin cambios"}>
          {saving ? "Guardando…" : "Guardar"}
        </Button>
      ) : (
        <p className="muted small">Solo administradores pueden cambiar estos valores.</p>
      )}
    </form>
  );
}

export function LogsSettingsPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Logs · configuración · ${project.name}`);
  const settings = useAsync(() => logsApi.settings(org.slug, project.slug), [org.slug, project.slug]);
  const usage = useAsync(() => logsApi.usage(org.slug, project.slug, 14), [org.slug, project.slug]);
  const [tab, setTab] = useState<Snippet>(() => snippetFor(project.platform));
  const [current, setCurrent] = useState<LogSettings | undefined>(undefined);
  useEffect(() => setCurrent(settings.data), [settings.data]);
  const base = `/${org.slug}/${project.slug}`;
  const s = current;
  const shown = s ? snippet(tab, s, project.dsn) : null;

  return (
    <div className="page logs-page">
      <PageHeader
        title="Enviar logs y uso"
        description={
          <>
            Elige de dónde vienen los logs: tu app (con el <Term k="sdk">SDK</Term> o <Term k="otlp">OpenTelemetry</Term>) o tus
            servidores (con el agente de Warden). Antes de guardarse pasan por los filtros de privacidad del proyecto.
          </>
        }
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: base },
          { label: "Logs", to: `${base}/logs` },
          { label: "Enviar logs y uso" },
        ]}
        actions={
          <Link className={buttonVariants({ variant: "outline" })} to={`${base}/logs`}>
            <Icon name="logs" size={16} /> Ver logs
          </Link>
        }
      />

      {settings.error && <ErrorState message={settings.error} onRetry={settings.reload} />}
      {settings.loading && !s && <LoadingBlock rows={6} />}
      {s && shown && (
        <SectionTabs
          label="Cómo enviar logs"
          tabs={[
            {
              id: "app",
              label: "Desde tu app",
              icon: "code",
              content: (
                <section className="panel logs-panel" aria-labelledby="logs-send-title">
                  <h2 id="logs-send-title" className="panel-title">
                    Logs de tus apps
                  </h2>
                  <p className="muted small mb-3">Elige tu lenguaje y pega el código donde inicializas la app.</p>
                  <Tabs
                    idPrefix="logs-snippet"
                    label="Origen"
                    value={tab}
                    onChange={setTab}
                    tabs={SNIPPETS}
                    variant="segmented"
                    className="logs-snippet-tabs mb-2.5"
                  />
                  <div role="tabpanel" id={`logs-snippet-panel-${tab}`} aria-labelledby={`logs-snippet-${tab}`}>
                    <CodeBlock code={shown.code} lang={shown.lang} />
                    {shown.note && <p className="muted small mt-2">{shown.note}</p>}
                  </div>
                  <Disclosure
                    className="mt-3"
                    variant="plain"
                    icon="link"
                    title="Otras herramientas y endpoints"
                    hint="Fluent Bit, Vector, OpenTelemetry Collector o cualquier cliente compatible con Loki."
                  >
                    <dl className="logs-endpoints">
                      <dt>Endpoint de logs</dt>
                      <dd>
                        <code>{s.lokiPushUrl}</code>
                      </dd>
                      <dt>OTLP/HTTP</dt>
                      <dd>
                        <code>{s.otlpLogsUrl}</code>
                      </dd>
                      <dt>Usuario (id del proyecto)</dt>
                      <dd>
                        <code>{s.projectId}</code>
                      </dd>
                      <dt>Contraseña (clave pública)</dt>
                      <dd>
                        <code>{s.publicKey ?? "— (no hay claves activas)"}</code>
                      </dd>
                    </dl>
                    <p className="muted small">
                      El endpoint de logs es compatible con el push de Loki (usuario = id del proyecto, contraseña = clave pública; también{" "}
                      <code>Authorization: Bearer &lt;clave&gt;</code>). Las etiquetas deben ser de baja cardinalidad (app, env, host): nunca ids
                      de usuario o de request.
                    </p>
                  </Disclosure>
                </section>
              ),
            },
            { id: "agente", label: "Desde tus servidores", icon: "server", content: <AgentSetup settings={s} projectSlug={project.slug} /> },
            {
              id: "uso",
              label: "Uso y límites",
              icon: "gauge",
              content: (
                <>
                  {usage.data ? <UsagePanel usage={usage.data} /> : usage.loading ? <LoadingBlock rows={4} /> : null}
                  <LimitsForm
                    settings={s}
                    onSaved={(saved) => {
                      setCurrent(saved);
                      usage.reload();
                    }}
                  />
                </>
              ),
            },
          ]}
        />
      )}
    </div>
  );
}
