import { Term } from "../../components/Term";
import { Disclosure } from "../../components/Disclosure";
import { SectionTabs } from "../../components/SectionTabs";
import { useEffect, useState, type FormEvent } from "react";
import { errorMessage } from "../../api";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { CodeBlock, ErrorState, LoadingBlock, Spinner } from "../../components/ui";
import { BarChart } from "../../components/Charts";
import { Tabs } from "../../components/Tabs";
import { useToast } from "../../components/feedback";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { dailyBuckets, formatDay } from "../../lib/time";
import { SettingsCard } from "../../pages/ProjectSettings";
import { privacyApi, type PrivacySettings, type PrivacyStats } from "./api";
import { RulesCard, RulesSaveBar, useRulesForm } from "./RulesCard";
import { useUnsavedChanges } from "../../components/forms";
import { PurgeCard } from "./PurgeCard";
import { pythonSnippet, javascriptSnippet } from "./snippets";
import "./privacy.css";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";

export function PrivacyPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Privacidad · ${project.name}`);
  const state = useAsync(() => privacyApi.settings(org.slug, project.slug), [org.slug, project.slug]);
  const stats = useAsync(() => privacyApi.stats(org.slug, project.slug, 30), [org.slug, project.slug]);
  const rules = useRulesForm(state.data, state.setData);
  useUnsavedChanges(rules.dirty, { what: "las reglas de limpieza" });

  return (
    <div className="page page-narrow pv-page">
      <PageHeader
        title="Privacidad"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Privacidad" },
        ]}
        description={
          <>
            Warden oculta los <Term k="pii">datos personales</Term> antes de guardar cada evento: es la red de seguridad si un SDK queda
            mal configurado. La primera capa sigue siendo tu app: no los envíes.
          </>
        }
      />
      {state.error && !state.data ? (
        <ErrorState message={state.error} onRetry={state.reload} />
      ) : !state.data ? (
        <LoadingBlock rows={8} />
      ) : (
        <>
          {!state.data.canEdit && <p className="pv-readonly muted small">Sólo administradores y propietarios pueden cambiar esta configuración.</p>}
          <SectionTabs
            label="Secciones de privacidad"
            tabs={[
              {
                id: "resumen",
                label: "Resumen",
                icon: "chart",
                content: (
                  <>
                    <StatsCard stats={stats.data} error={stats.error} />
                    <SdkCard />
                  </>
                ),
              },
              { id: "limpieza", label: "Reglas de limpieza", icon: "shieldCheck", content: <RulesCard settings={state.data} rules={rules} /> },
              { id: "retencion", label: "Retención", icon: "clock", content: <RetentionCard settings={state.data} onSaved={state.setData} /> },
              { id: "purgar", label: "Purgar datos", icon: "trash", content: <PurgeCard settings={state.data} /> },
            ]}
          />
          <RulesSaveBar rules={rules} />
        </>
      )}
    </div>
  );
}

function StatsCard({ stats, error }: { stats: PrivacyStats | undefined; error: string | null }) {
  const body = () => {
    if (error) return <p className="muted small">No se pudieron cargar los contadores.</p>;
    if (!stats) return <LoadingBlock rows={2} />;
    const labels = Object.fromEntries(stats.rules.map((r) => [r.id, r.label]));
    const rules = Object.entries(stats.byRule)
      .filter(([, n]) => n > 0)
      .sort((a, b) => b[1] - a[1]);
    return (
      <div className="pv-stats">
        <div className="pv-stats-total">
          <span className="stat-value">{formatCount(stats.total)}</span>
          <span className="muted small">valores reemplazados en los últimos {stats.days} días</span>
        </div>
        {stats.total === 0 ? (
          <p className="muted small">No se detectaron datos personales: tus SDK ya los filtran antes de enviar.</p>
        ) : (
          <>
            <BarChart
              data={stats.series.map((p) => p.count)}
              buckets={dailyBuckets(stats.days)}
              formatBucket={formatDay}
              formatTick={formatDay}
              height={110}
              unit="valores"
              label="Datos personales detectados por día"
            />
            <ul className="pv-rule-bars">
              {rules.map(([rule, n]) => (
                <li key={rule}>
                  <span>{labels[rule] ?? rule}</span>
                  <span className="pv-bar" aria-hidden="true">
                    <span style={{ width: `${(n / stats.total) * 100}%` }} />
                  </span>
                  <strong>{formatCount(n)}</strong>
                </li>
              ))}
            </ul>
            <p className="field-hint">
              Si estos números suben, algún SDK está enviando datos personales: revisa su configuración (en «Configuración recomendada del SDK» hay un ejemplo).
            </p>
          </>
        )}
      </div>
    );
  };
  return (
    <SettingsCard id="detectados" title="Datos personales detectados" description="Cuántos valores reemplazó cada regla, por día (UTC).">
      {body()}
    </SettingsCard>
  );
}

function RetentionCard({ settings, onSaved }: { settings: PrivacySettings; onSaved: (s: PrivacySettings) => void }) {
  const { org } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const [custom, setCustom] = useState(settings.retentionDays !== null);
  const [days, setDays] = useState(String(settings.retentionDays ?? settings.maxRetentionDays));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setCustom(settings.retentionDays !== null);
    setDays(String(settings.retentionDays ?? settings.maxRetentionDays));
  }, [settings]);

  const value = custom ? Number(days) : null;
  const dirty = value !== settings.retentionDays;

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (value !== null && (!Number.isInteger(value) || value < 1 || value > settings.maxRetentionDays)) {
      setError(`Elige entre 1 y ${settings.maxRetentionDays} días.`);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      onSaved(await privacyApi.save(org.slug, project.slug, { retentionDays: value }));
      toast.success("Retención guardada");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <SettingsCard
      id="retencion"
      title="Retención"
      description={
        <>
          Cuánto tiempo se guardan los eventos y demás datos de este proyecto. Puede ser menor que el máximo del servidor ({settings.maxRetentionDays}{" "}
          días), nunca mayor. Lo más antiguo se borra cada hora.
        </>
      }
    >
      <form onSubmit={save} className="pv-retention">
        <fieldset className="check-group" disabled={!settings.canEdit}>
          <legend className="sr-only">Retención de datos</legend>
          <label className="check-row" htmlFor="pv-ret-global">
            <input id="pv-ret-global" type="radio" name="pv-ret" checked={!custom} onChange={() => setCustom(false)} />
            <span>
              <span className="check-row-title">Máximo del servidor · {settings.maxRetentionDays} días</span>
              <span className="check-row-hint">Valor de EVENT_RETENTION_DAYS.</span>
            </span>
          </label>
          <label className="check-row" htmlFor="pv-ret-custom">
            <input id="pv-ret-custom" type="radio" name="pv-ret" checked={custom} onChange={() => setCustom(true)} />
            <span>
              <span className="check-row-title">Más corta</span>
              <span className="pv-days">
                <Input
                  type="number"
                  className="h-8 px-2 text-[13px]"
                  min={1}
                  max={settings.maxRetentionDays}
                  value={days}
                  aria-label="Días de retención"
                  onFocus={() => setCustom(true)}
                  onChange={(e) => setDays(e.target.value)}
                />
                días
              </span>
            </span>
          </label>
        </fieldset>
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        {settings.canEdit && (
          <div className="form-actions">
            <Button type="submit" disabled={saving || !dirty}>
              {saving && <Spinner size={14} />} Guardar retención
            </Button>
            <span className="muted small">Actual: {settings.effectiveRetentionDays} días.</span>
          </div>
        )}
      </form>
    </SettingsCard>
  );
}

type Lang = "python" | "javascript";

function SdkCard() {
  const { project } = useProject();
  const [lang, setLang] = useState<Lang>("python");
  const dsn = project.dsn ?? "https://<clave>@warden.patternqa.com/<id>";
  return (
    <Disclosure
      icon="code"
      title="Configuración recomendada del SDK"
      hint="La primera capa: filtra en tu app para que los datos personales ni siquiera salgan de ella."
    >
      <Tabs<Lang>
        tabs={[
          { id: "python", label: "Python" },
          { id: "javascript", label: "JavaScript" },
        ]}
        value={lang}
        onChange={setLang}
        label="Lenguaje del ejemplo"
        idPrefix="pv-sdk"
        variant="segmented"
      />
      <div className="pv-snippet" role="tabpanel" id="pv-sdk-panel" aria-labelledby={`pv-sdk-tab-${lang}`}>
        {lang === "python" ? <CodeBlock lang="python" code={pythonSnippet(dsn)} /> : <CodeBlock lang="javascript" code={javascriptSnippet(dsn)} />}
      </div>
      <ul className="pv-notes small muted">
        <li>
          <code>send_default_pii=False</code> evita que el SDK adjunte IP, cookies y usuario; <code>include_local_variables=False</code> no envía las
          variables locales (pueden contener prompts o datos de clientes).
        </li>
        <li>
          <code>max_request_body_size="never"</code> no envía el cuerpo de las peticiones HTTP.
        </li>
        <li>
          Identifica al usuario sólo con un id opaco (<code>user.id</code>), nunca con su correo o nombre: así puedes borrar sus eventos desde
          «Purgar datos».
        </li>
      </ul>
    </Disclosure>
  );
}
