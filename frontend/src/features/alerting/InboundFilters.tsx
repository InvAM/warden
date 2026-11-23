import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { errorMessage } from "../../api";
import { useOrg, useProject } from "../../session";
import { ErrorState, Field, LoadingBlock, Spinner } from "../../components/ui";
import { BarChart } from "../../components/Charts";
import { useToast } from "../../components/feedback";
import { useAsync } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { dailyBuckets, formatDay } from "../../lib/time";
import { alertingApi, type FilterReason, type FilterStats, type InboundFilters, type InboundFiltersInput } from "./api";
import { REASON_LABELS } from "./labels";
import "./alerting.css";
import { Button } from "../../components/ui/button";
import { Textarea } from "../../components/ui/textarea";
import { CheckboxInput } from "../../components/ui/checkbox";

const TOGGLES: { key: "browserExtensions" | "localhost" | "webCrawlers" | "legacyBrowsers"; title: string; hint: string }[] = [
  {
    key: "browserExtensions",
    title: "Errores de extensiones del navegador",
    hint: "chrome-extension://, moz-extension://, extensiones de Safari, top.GLOBALS y otros ruidos conocidos.",
  },
  { key: "localhost", title: "Eventos desde localhost", hint: "server_name o URL con localhost, 127.0.0.1 o ::1." },
  { key: "webCrawlers", title: "Rastreadores web", hint: "Googlebot, Bingbot, GPTBot, monitores de uptime y otros bots según el User-Agent." },
  { key: "legacyBrowsers", title: "Navegadores antiguos", hint: "Elige abajo qué versiones descartar." },
];

const LISTS: { key: "errorMessages" | "releases" | "environments" | "blockedIps"; label: string; hint: ReactNode; placeholder: string }[] = [
  {
    key: "errorMessages",
    label: "Mensajes de error",
    hint: (
      <>
        Uno por línea. <code>*</code> = cualquier texto, <code>?</code> = un carácter. Se compara con <code>Tipo: mensaje</code> sin distinguir mayúsculas.
      </>
    ),
    placeholder: "*ResizeObserver loop*\nTypeError: Failed to fetch",
  },
  { key: "releases", label: "Releases", hint: "Uno por línea, con comodines.", placeholder: "*-beta*\nweb@1.0.*" },
  { key: "environments", label: "Entornos excluidos", hint: "Nombres exactos, uno por línea.", placeholder: "development\nlocal" },
  { key: "blockedIps", label: "IPs bloqueadas", hint: "IP del cliente que envía el evento, o rangos CIDR.", placeholder: "10.0.0.0/8\n203.0.113.7" },
];

const toText = (values: string[]) => values.join("\n");
const fromText = (text: string) =>
  text
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);

function toInput(f: InboundFilters): InboundFiltersInput {
  const { updatedAt: _u, legacyBrowserChoices: _c, ...rest } = f;
  return rest;
}

export function InboundFiltersSection({
  admin,
  onDirtyChange,
}: {
  admin: boolean;
  /** Reports unsaved edits, so the page's single navigation guard (useUnsavedChanges) can cover this form too. */
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const { org } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const state = useAsync(() => alertingApi.inboundFilters(org.slug, project.slug), [org.slug, project.slug]);
  const stats = useAsync(() => alertingApi.filterStats(org.slug, project.slug), [org.slug, project.slug]);
  const [form, setForm] = useState<InboundFiltersInput | null>(null);
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (state.data) {
      setForm(toInput(state.data));
      setTexts(Object.fromEntries(LISTS.map((l) => [l.key, toText(state.data![l.key])])));
    }
  }, [state.data]);

  const pendingPayload: InboundFiltersInput | null = form
    ? { ...form, ...Object.fromEntries(LISTS.map((l) => [l.key, fromText(texts[l.key] ?? "")])) }
    : null;
  const isDirty = !!pendingPayload && !!state.data && JSON.stringify(pendingPayload) !== JSON.stringify(toInput(state.data));
  useEffect(() => {
    onDirtyChange?.(admin && isDirty);
  }, [admin, isDirty, onDirtyChange]);
  useEffect(() => () => onDirtyChange?.(false), [onDirtyChange]);

  const card = (body: ReactNode) => (
    <section id="filtros" className="settings-card" aria-labelledby="filtros-title">
      <header>
        <h2 id="filtros-title">Filtros de entrada</h2>
        <p className="muted">
          Descarta eventos que no aportan antes de guardarlos. Los eventos filtrados no cuentan para el límite por minuto ni generan alertas; el SDK recibe
          igual una respuesta correcta.
        </p>
      </header>
      {body}
    </section>
  );

  if (state.error && !state.data) return card(<ErrorState message={state.error} onRetry={state.reload} />);
  if (!form || !state.data) return card(<LoadingBlock rows={5} />);

  const payload: InboundFiltersInput = pendingPayload!;
  const dirty = isDirty;

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const saved = await alertingApi.saveInboundFilters(org.slug, project.slug, payload);
      state.setData(saved);
      toast.success("Filtros guardados");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return card(
    <>
      <FilterStatsView stats={stats.data} error={stats.error} />
      <form onSubmit={save} className="al-filters-form">
        <fieldset className="check-group" disabled={!admin}>
          <legend className="field-label">Filtros incorporados</legend>
          {TOGGLES.map((t) => (
            <label key={t.key} className="check-row" htmlFor={`if-${t.key}`}>
              <CheckboxInput id={`if-${t.key}`} checked={form[t.key]} onChange={(e) => setForm({ ...form, [t.key]: e.target.checked })} />
              <span>
                <span className="check-row-title">{t.title}</span>
                <span className="check-row-hint">{t.hint}</span>
              </span>
            </label>
          ))}
          {form.legacyBrowsers && (
            <div className="al-legacy" role="group" aria-label="Navegadores antiguos a descartar">
              {state.data.legacyBrowserChoices.map((c) => (
                <label key={c.id} className="al-legacy-item">
                  <CheckboxInput
                    checked={form.legacyBrowserList.includes(c.id)}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        legacyBrowserList: e.target.checked
                          ? state.data!.legacyBrowserChoices.map((x) => x.id).filter((id) => id === c.id || form.legacyBrowserList.includes(id))
                          : form.legacyBrowserList.filter((id) => id !== c.id),
                      })
                    }
                  />
                  {c.label}
                </label>
              ))}
            </div>
          )}
        </fieldset>
        <fieldset className="check-group al-lists" disabled={!admin}>
          <legend className="field-label">Filtros personalizados</legend>
          {LISTS.map((l) => (
            <Field key={l.key} label={l.label} htmlFor={`if-${l.key}`} hint={l.hint}>
              <Textarea
                id={`if-${l.key}`}
                
                rows={3}
                value={texts[l.key] ?? ""}
                placeholder={l.placeholder}
                onChange={(e) => setTexts({ ...texts, [l.key]: e.target.value })}
              />
            </Field>
          ))}
        </fieldset>
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        {admin && (
          <div className="form-actions">
            <Button type="submit" disabled={saving || !dirty}>
              {saving && <Spinner size={14} />} Guardar filtros
            </Button>
          </div>
        )}
      </form>
    </>,
  );
}

function FilterStatsView({ stats, error }: { stats: FilterStats | undefined; error: string | null }) {
  if (error) return <p className="muted small">No se pudieron cargar las estadísticas de eventos filtrados.</p>;
  if (!stats) return <LoadingBlock rows={2} />;
  const buckets = dailyBuckets(stats.days);
  const reasons = (Object.entries(stats.byReason) as [FilterReason, number][]).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
  return (
    <div className="al-filter-stats">
      <div className="al-filter-total">
        <span className="stat-value">{formatCount(stats.total)}</span>
        <span className="muted small">eventos filtrados en los últimos {stats.days} días</span>
      </div>
      {stats.total > 0 && (
        <>
          <BarChart
            data={stats.series.map((p) => p.count)}
            buckets={buckets}
            formatBucket={formatDay}
            formatTick={formatDay}
            height={110}
            unit="eventos"
            label="Eventos filtrados por día"
          />
          <ul className="al-reasons">
            {reasons.map(([reason, n]) => (
              <li key={reason}>
                <span>{REASON_LABELS[reason] ?? reason}</span>
                <span className="al-reason-bar" aria-hidden="true">
                  <span style={{ width: `${(n / stats.total) * 100}%` }} />
                </span>
                <strong>{formatCount(n)}</strong>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
