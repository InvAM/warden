import { pickableMembers } from "../access/people";
import { useId, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, errorMessage, isAdmin, type Member } from "../../api";
import { PageHeader } from "../../layout/AppShell";
import { useOrg, useProject } from "../../session";
import { EmptyState, ErrorState, Field, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useConfirm, useToast } from "../../components/feedback";
import { CreateBar, FormWithSummary, LiveSummary, SaveBar, SummaryTerm, useUnsavedChanges } from "../../components/forms";
import { LoadSwap, staggerStyle } from "../../components/motion";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { absoluteTime } from "../../lib/time";
import { alertingApi, type MetricAlert, type MetricAlertDetail, type MetricAlertInput, type MetricStatus } from "./api";
import { ActionsEditor, actionProblems } from "./ActionsEditor";
import { MetricChart } from "./MetricChart";
import {
  AGGREGATES,
  LEVELS,
  STATUS_LABEL,
  TIME_WINDOWS,
  aggregateFn,
  aggregatePreset,
  aggregateUnit,
  formatValue,
  isAiAggregate,
  metricSummary,
  windowLabel,
} from "./labels";
import { perfApi } from "../performance/api";
import type { Aggregate } from "./api";
import { MetricSentence } from "./Summary";
import "./alerting.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { Switch } from "../../components/ui/switch";
import { Label } from "../../components/ui/label";
import { Disclosure } from "../../components/Disclosure";
import { CheckboxInput } from "../../components/ui/checkbox";

export function MetricStatusBadge({ status, enabled = true }: { status: MetricStatus; enabled?: boolean }) {
  if (!enabled) return <span className="al-status is-off">Desactivada</span>;
  return <span className={`al-status is-${status}`}>{STATUS_LABEL[status]}</span>;
}

const EMPTY: MetricAlertInput = {
  name: "",
  enabled: true,
  aggregate: "count",
  query: { environment: "", level: "", unresolvedOnly: false, agent: "" },
  timeWindow: 5,
  thresholdType: "above",
  criticalThreshold: 100,
  warningThreshold: null,
  resolveThreshold: null,
  actions: [{ type: "email", target: "all_members" }],
};

const toInput = (a: MetricAlert): MetricAlertInput => ({
  name: a.name,
  enabled: a.enabled,
  aggregate: a.aggregate,
  query: { ...a.query, agent: a.query.agent ?? "" },
  timeWindow: a.timeWindow,
  thresholdType: a.thresholdType,
  criticalThreshold: a.criticalThreshold,
  warningThreshold: a.warningThreshold,
  resolveThreshold: a.resolveThreshold,
  actions: a.actions,
});

export function MetricAlertPage() {
  const { alertId } = useParams();
  const { org } = useOrg();
  const { project } = useProject();
  const isNew = !alertId || alertId === "new";
  const state = useAsync(
    () => (isNew ? Promise.resolve(null) : alertingApi.metricAlert(org.slug, project.slug, alertId!)),
    [org.slug, project.slug, alertId],
  );
  const members = useAsync(() => api.members(org.slug), [org.slug]);
  const alert = state.data ?? null;
  useDocumentTitle(isNew ? "Nueva alerta de métrica" : alert ? `Métrica · ${alert.name}` : "Alerta de métrica");
  const base = `/${org.slug}/${project.slug}/alerts`;

  return (
    <div className="page alerting al-editor-page">
      <PageHeader
        title={
          isNew ? (
            "Nueva alerta de métrica"
          ) : (
            <span className="title-with-icon">
              {alert?.name ?? "Alerta de métrica"}
              {alert && <MetricStatusBadge status={alert.status} enabled={alert.enabled} />}
            </span>
          )
        }
        crumbs={[
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Alertas", to: `${base}?tab=metricas` },
          { label: isNew ? "Nueva métrica" : "Métrica" },
        ]}
        description="Vigila una métrica del proyecto (errores o agentes de IA) minuto a minuto y avisa cuando cruza los umbrales que definas."
      >
        {alert && (
          <p className="page-sub">
            {metricSummary(alert)}
            {alert.lastEvaluatedAt && (
              <>
                {" "}
                · valor actual <strong>{formatValue(alert.lastValue)}</strong> (<RelTime value={alert.lastEvaluatedAt} />)
              </>
            )}
          </p>
        )}
      </PageHeader>
      {state.error ? (
        <ErrorState message={state.error} onRetry={state.reload} />
      ) : (
        // Only the first load shows the skeleton; a reload after saving keeps the page in place.
        <LoadSwap loading={state.loading && state.data === undefined} skeleton={<LoadingBlock rows={8} label="Cargando la alerta…" />}>
          <MetricForm key={alert?.updatedAt ?? "new"} alert={alert} members={pickableMembers(members.data)} onSaved={state.reload} />
          {alert && <MetricIncidents alert={alert} />}
        </LoadSwap>
      )}
    </div>
  );
}

function MetricIncidents({ alert }: { alert: MetricAlertDetail }) {
  const unit = aggregateUnit(alert.aggregate);
  return (
    <section className="panel al-panel al-incidents-panel" aria-labelledby="m-incidents">
      <h2 className="panel-title" id="m-incidents">
        Incidentes
      </h2>
      {alert.incidents.length === 0 ? (
        <EmptyState icon="check" title="Sin incidentes">
          La métrica no ha cruzado los umbrales.
        </EmptyState>
      ) : (
        <ol className="al-incidents">
          {alert.incidents.map((inc, i) => (
            <li key={inc.id} className={`al-incident stagger-item${inc.resolvedAt ? "" : " is-open"}`} style={staggerStyle(i)}>
              <div className="al-incident-head">
                <MetricStatusBadge status={inc.severity} />
                <strong>{inc.resolvedAt ? "Resuelto" : "Abierto"}</strong>
                <span className="muted small">
                  desde <time title={absoluteTime(inc.startedAt)}>{absoluteTime(inc.startedAt)}</time>
                  {inc.resolvedAt && <> · duró {duration(inc.startedAt, inc.resolvedAt)}</>}
                </span>
                <span className="muted small al-push">
                  pico {formatValue(inc.peakValue)} {unit}
                </span>
              </div>
              <ol className="al-timeline">
                {inc.activities.map((a, j) => (
                  <li key={j} className={`is-${a.kind}`}>
                    <span className="al-dot" aria-hidden="true" />
                    <span>
                      {a.kind === "resolved" ? "Resuelto" : a.kind === "critical" ? "Pasó a crítico" : "Pasó a advertencia"} con {formatValue(a.value)} {unit}
                    </span>
                    <RelTime value={a.at} className="muted small" />
                  </li>
                ))}
              </ol>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

function duration(from: string, to: string): string {
  const mins = Math.max(1, Math.round((new Date(to).getTime() - new Date(from).getTime()) / 60000));
  if (mins < 60) return `${mins} min`;
  if (mins < 60 * 48) return `${Math.round(mins / 60)} h`;
  return `${Math.round(mins / 1440)} días`;
}

function numOrNull(text: string): number | null {
  if (text.trim() === "") return null;
  const n = Number(text);
  return Number.isFinite(n) ? n : null;
}

/** How many times the series would have entered the critical state with these thresholds (last 24 h). */
function wouldHaveFired(series: { value: number }[], critical: number | null, above: boolean): number {
  if (critical === null) return 0;
  let n = 0;
  let inside = false;
  for (const p of series) {
    const crossing = above ? p.value > critical : p.value < critical;
    if (crossing && !inside) n++;
    inside = crossing;
  }
  return n;
}

/** A new alert opened from the IA page: `?metric=ai_failure_rate&agent=soporte` starts from that metric's preset. */
function initialInput(params: URLSearchParams): MetricAlertInput {
  const metric = params.get("metric") as Aggregate | null;
  const preset = metric && AGGREGATES.some((a) => a.id === metric) ? aggregatePreset(metric) : undefined;
  if (!metric || !preset) return EMPTY;
  const agent = params.get("agent")?.slice(0, 200) ?? "";
  return withPreset({ ...EMPTY, query: { ...EMPTY.query, agent } }, metric, agent);
}

function withPreset(form: MetricAlertInput, metric: Aggregate, agent = form.query.agent): MetricAlertInput {
  const preset = aggregatePreset(metric);
  if (!preset) return { ...form, aggregate: metric };
  return {
    ...form,
    aggregate: metric,
    name: form.name || (agent ? `${preset.name} · ${agent}` : preset.name),
    timeWindow: preset.window,
    criticalThreshold: preset.critical,
    warningThreshold: preset.warning ?? null,
  };
}

const ThresholdDot = ({ color }: { color: string }) => (
  <span className="mr-1.5 inline-block size-2 rounded-full" style={{ background: color }} aria-hidden="true" />
);

function MetricForm({ alert, members, onSaved }: { alert: MetricAlertDetail | null; members: Member[]; onSaved: () => void }) {
  const { org, role } = useOrg();
  const { project } = useProject();
  const admin = isAdmin(role);
  const navigate = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const formId = useId();
  const [params] = useSearchParams();
  const [baseline, setBaseline] = useState<MetricAlertInput>(() => (alert ? toInput(alert) : initialInput(params)));
  const [form, setForm] = useState<MetricAlertInput>(baseline);
  const [critical, setCritical] = useState(String(baseline.criticalThreshold));
  const [warning, setWarning] = useState(baseline.warningThreshold?.toString() ?? "");
  const [resolve, setResolve] = useState(baseline.resolveThreshold?.toString() ?? "");
  const [busy, setBusy] = useState<"save" | "test" | "delete" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tried, setTried] = useState(false);
  const [nameTouched, setNameTouched] = useState(false);
  const environments = useAsync(() => api.environments(org.slug, project.slug), [org.slug, project.slug]);
  const ai = isAiAggregate(form.aggregate);
  // Agent names for the AI filter: the agents seen in the last 14 days.
  const agents = useAsync(
    () => (ai ? perfApi.aiOverview(org.slug, project.slug, { period: "14d" }).then((o) => o.agents.map((a) => a.name)) : Promise.resolve([])),
    [org.slug, project.slug, ai],
  );
  const base = `/${org.slug}/${project.slug}/alerts`;

  const body: MetricAlertInput = {
    ...form,
    name: form.name.trim(),
    criticalThreshold: numOrNull(critical) ?? NaN,
    warningThreshold: numOrNull(warning),
    resolveThreshold: numOrNull(resolve),
  };
  const dirty = JSON.stringify(body) !== JSON.stringify(baseline);
  const { release } = useUnsavedChanges(admin && dirty, { what: alert ? `«${alert.name}»` : "la nueva alerta" });
  const above = form.thresholdType === "above";
  const set = <K extends keyof MetricAlertInput>(k: K, v: MetricAlertInput[K]) => setForm((f) => ({ ...f, [k]: v }));

  const problems = useMemo(() => {
    const out: string[] = [];
    if (!body.name) out.push("Ponle un nombre a la alerta.");
    if (!Number.isFinite(body.criticalThreshold) || body.criticalThreshold < 0) out.push("El umbral crítico debe ser un número ≥ 0.");
    if (warning.trim() && body.warningThreshold === null) out.push("El umbral de advertencia no es un número.");
    if (resolve.trim() && body.resolveThreshold === null) out.push("El umbral de resolución no es un número.");
    const c = body.criticalThreshold;
    const w = body.warningThreshold;
    const r = body.resolveThreshold;
    if (w !== null && Number.isFinite(c) && (above ? w >= c : w <= c))
      out.push(above ? "La advertencia debe ser menor que el umbral crítico." : "La advertencia debe ser mayor que el umbral crítico.");
    const trigger = w ?? c;
    if (r !== null && Number.isFinite(trigger) && (above ? r > trigger : r < trigger))
      out.push(above ? "La resolución no puede superar a la advertencia/crítico." : "La resolución no puede ser menor que la advertencia/crítico.");
    return [...out, ...actionProblems(form.actions)];
  }, [body.name, body.criticalThreshold, body.warningThreshold, body.resolveThreshold, warning, resolve, above, form.actions]);

  const criticalNum = Number.isFinite(body.criticalThreshold) ? body.criticalThreshold : null;
  const fired = alert ? wouldHaveFired(alert.series, criticalNum, above) : 0;
  const nameError = (nameTouched || tried) && !body.name ? "Ponle un nombre: lo verás en cada aviso." : null;
  const showProblems = admin && problems.length > 0 && (tried || dirty);
  const hasFilters = !!(form.query.environment || form.query.level || form.query.unresolvedOnly || form.query.agent);

  const save = async (e?: FormEvent) => {
    e?.preventDefault();
    setTried(true);
    if (problems.length) {
      if (!body.name) document.getElementById("m-name")?.focus();
      return;
    }
    setBusy("save");
    setError(null);
    try {
      const result = alert
        ? await alertingApi.saveMetricAlert(org.slug, project.slug, alert.id, body)
        : await alertingApi.createMetricAlert(org.slug, project.slug, body);
      toast.success(alert ? "Alerta guardada" : "Alerta creada. Se evaluará cada minuto.");
      setTried(false);
      if (alert) {
        setBaseline(body);
        onSaved();
      } else {
        release();
        navigate(`${base}/metrics/${result.id}`, { replace: true });
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const test = async () => {
    if (!alert) return;
    setBusy("test");
    try {
      await alertingApi.testMetricAlert(org.slug, project.slug, alert.id);
      toast.success("Prueba en cola. Debería llegar en unos segundos.");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const remove = async () => {
    if (!alert) return;
    const ok = await confirm({
      title: `¿Eliminar la alerta «${alert.name}»?`,
      body: "Se borrarán también sus incidentes y mediciones. Si sólo quieres pausarla, desactívala.",
      confirmLabel: "Eliminar alerta",
      danger: true,
    });
    if (!ok) return;
    setBusy("delete");
    try {
      await alertingApi.deleteMetricAlert(org.slug, project.slug, alert.id);
      toast.success("Alerta eliminada");
      release();
      navigate(`${base}?tab=metricas`, { replace: true });
    } catch (err) {
      toast.error(errorMessage(err));
      setBusy(null);
    }
  };

  const discard = () => {
    setForm(baseline);
    setCritical(String(baseline.criticalThreshold));
    setWarning(baseline.warningThreshold?.toString() ?? "");
    setResolve(baseline.resolveThreshold?.toString() ?? "");
    setTried(false);
    setNameTouched(false);
    setError(null);
  };

  const op = above ? ">" : "<";
  const summary = (
    <LiveSummary
      title={alert ? "Así funciona" : "Así funcionará"}
      footer={
        <div className="al-summary-foot">
          {alert && criticalNum !== null && alert.series.length > 0 && (
            <p className="al-backtest">
              <Icon name="history" size={14} />
              <span>
                Con este umbral, en las últimas 24 h se habría abierto{" "}
                <SummaryTerm value={fired}>{fired === 0 ? "ningún incidente" : fired === 1 ? "1 incidente" : `${fired} incidentes`}</SummaryTerm>.
              </span>
            </p>
          )}
          {showProblems && (
            <ul className="al-problems" aria-label="Falta completar">
              {problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          )}
          {admin && !alert && !problems.length && (
            <p className="al-ready">
              <Icon name="check" size={14} /> Lista para crear.
            </p>
          )}
          {admin && !alert && error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
          {admin && !alert && (
            <div className="al-summary-actions create-actions-wide">
              <Button type="submit" form={formId} disabled={busy !== null}>
                {busy === "save" && <Spinner size={14} />} Crear alerta
              </Button>
              <Link to={`${base}?tab=metricas`} className={buttonVariants({ variant: "ghost" })}>
                Cancelar
              </Link>
            </div>
          )}
          {alert && admin && (
            <div className="al-summary-actions">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={test}
                disabled={busy !== null || dirty || !alert.actions.length}
                title={dirty ? "Guarda los cambios antes de probar" : !alert.actions.length ? "Agrega una acción para poder probarla" : "Envía una notificación de prueba"}
              >
                {busy === "test" ? <Spinner size={14} /> : <Icon name="send" size={14} />} Enviar prueba
              </Button>
            </div>
          )}
        </div>
      }
    >
      <MetricSentence form={form} critical={criticalNum} warning={body.warningThreshold} resolve={body.resolveThreshold} members={members} />
    </LiveSummary>
  );

  return (
    <FormWithSummary summary={summary}>
      <form id={formId} onSubmit={save} className="al-form" noValidate>
        {!admin && (
          <p className="callout callout-sm">
            <Icon name="shield" size={14} /> Tienes acceso de lectura. Sólo administradores y propietarios pueden editar alertas.
          </p>
        )}
        <fieldset className="panel al-panel" disabled={!admin}>
          <legend className="panel-title">Configuración</legend>
          <div className="al-general">
            <Field label="Nombre" htmlFor="m-name">
              <Input
                id="m-name"
                value={form.name}
                maxLength={200}
                onChange={(e) => set("name", e.target.value)}
                onBlur={() => setNameTouched(true)}
                placeholder="p. ej. Pico de errores en producción"
                aria-invalid={nameError ? true : undefined}
                aria-describedby={nameError ? "m-name-err" : undefined}
                autoFocus={!alert && admin}
              />
              {nameError && (
                <p className="field-error" id="m-name-err">
                  <Icon name="alert" size={14} /> {nameError}
                </p>
              )}
            </Field>
            <div className="al-switch flex items-center gap-2">
              <Switch id="m-enabled" checked={form.enabled} onCheckedChange={(v) => set("enabled", v)} />
              <Label htmlFor="m-enabled">{form.enabled ? "Activa" : "Desactivada"}</Label>
            </div>
          </div>
          <div className="al-grid">
            <Field label="Métrica" htmlFor="m-agg">
              <NativeSelect
                id="m-agg"
                value={form.aggregate}
                onChange={(e) => {
                  const next = e.target.value as Aggregate;
                  // A new alert takes the suggested thresholds of the metric; an existing one keeps its own.
                  if (!alert && aggregatePreset(next)) {
                    const f = withPreset({ ...form, name: "" }, next);
                    setForm(f);
                    setCritical(String(f.criticalThreshold));
                    setWarning(f.warningThreshold?.toString() ?? "");
                  } else set("aggregate", next);
                }}
              >
                <optgroup label="Errores">
                  {AGGREGATES.filter((a) => a.group === "errores").map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label}
                    </option>
                  ))}
                </optgroup>
                <optgroup label="Agentes de IA">
                  {AGGREGATES.filter((a) => a.group === "ia").map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label}
                    </option>
                  ))}
                </optgroup>
              </NativeSelect>
            </Field>
            <Field label="Ventana de tiempo" htmlFor="m-window">
              <NativeSelect id="m-window" value={form.timeWindow} onChange={(e) => set("timeWindow", Number(e.target.value))}>
                {TIME_WINDOWS.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.label}
                  </option>
                ))}
              </NativeSelect>
            </Field>
          </div>
          <Disclosure
            variant="plain"
            icon="filter"
            title="Filtros (opcional)"
            hint={
              hasFilters
                ? [
                    form.query.environment && `entorno ${form.query.environment}`,
                    !ai && form.query.level && `nivel ${form.query.level}`,
                    !ai && form.query.unresolvedOnly && "sólo pendientes",
                    ai && form.query.agent && `agente ${form.query.agent}`,
                  ]
                    .filter(Boolean)
                    .join(" · ")
                : ai
                  ? "Limita la alerta a un entorno o a un agente. Sin filtros mira todas las ejecuciones."
                  : "Limita la alerta a un entorno, un nivel o a issues pendientes. Sin filtros cuenta todos los eventos."
            }
            defaultOpen={hasFilters}
          >
            <div className="al-grid">
              <Field label="Entorno" htmlFor="m-env" hint="Vacío = todos.">
                <NativeSelect id="m-env" value={form.query.environment} onChange={(e) => set("query", { ...form.query, environment: e.target.value })}>
                  <option value="">Todos los entornos</option>
                  {[...new Set([...(environments.data ?? []), ...(form.query.environment ? [form.query.environment] : [])])].map((env) => (
                    <option key={env} value={env}>
                      {env}
                    </option>
                  ))}
                </NativeSelect>
              </Field>
              {ai ? (
                <Field label="Agente" htmlFor="m-agent" hint="Vacío = todas las ejecuciones.">
                  <NativeSelect id="m-agent" value={form.query.agent} onChange={(e) => set("query", { ...form.query, agent: e.target.value })}>
                    <option value="">Todos los agentes</option>
                    {[...new Set([...(agents.data ?? []), ...(form.query.agent ? [form.query.agent] : [])])].map((name) => (
                      <option key={name} value={name}>
                        {name}
                      </option>
                    ))}
                  </NativeSelect>
                </Field>
              ) : (
                <Field label="Nivel" htmlFor="m-level">
                  <NativeSelect id="m-level" value={form.query.level} onChange={(e) => set("query", { ...form.query, level: e.target.value })}>
                    <option value="">Todos los niveles</option>
                    {LEVELS.map((l) => (
                      <option key={l.id} value={l.id}>
                        {l.label}
                      </option>
                    ))}
                  </NativeSelect>
                </Field>
              )}
            </div>
            {!ai && (
            <label className="check-row al-check" htmlFor="m-unresolved">
              <CheckboxInput
                id="m-unresolved"
                checked={form.query.unresolvedOnly}
                onChange={(e) => set("query", { ...form.query, unresolvedOnly: e.target.checked })}
              />
              <span>
                <span className="check-row-title">Sólo issues pendientes</span>
                <span className="check-row-hint">Ignora los eventos de issues corregidos o ignorados.</span>
              </span>
            </label>
            )}
          </Disclosure>
        </fieldset>

        <fieldset className="panel al-panel" disabled={!admin}>
          <legend className="panel-title">Umbrales</legend>
          <div className="al-sentence">
            Avisar cuando {aggregateFn(form.aggregate)} esté
            <NativeSelect
              size="sm"
              className="al-auto"
              value={form.thresholdType}
              onChange={(e) => set("thresholdType", e.target.value as "above" | "below")}
              aria-label="Comparación"
            >
              <option value="above">por encima de</option>
              <option value="below">por debajo de</option>
            </NativeSelect>
            los umbrales en {windowLabel(form.timeWindow)}:
          </div>
          <div className="al-grid al-thresholds">
            <Field
              label={
                <>
                  <ThresholdDot color="var(--lv-error)" />
                  Crítico ({op})
                </>
              }
              htmlFor="m-critical"
            >
              <Input id="m-critical" className="al-threshold tabular-nums" type="number" min={0} step="any" value={critical} onChange={(e) => setCritical(e.target.value)} required />
            </Field>
            <Field
              label={
                <>
                  <ThresholdDot color="var(--lv-warning)" />
                  Advertencia ({op}) · opcional
                </>
              }
              htmlFor="m-warning"
            >
              <Input
                id="m-warning"
                className="al-threshold tabular-nums"
                type="number"
                min={0}
                step="any"
                value={warning}
                onChange={(e) => setWarning(e.target.value)}
                placeholder="—"
              />
            </Field>
            <Field
              label={
                <>
                  <ThresholdDot color="var(--accent)" />
                  Resolver ({above ? "<" : ">"}) · opcional
                </>
              }
              htmlFor="m-resolve"
              hint="Vacío = se resuelve al dejar de cruzar los umbrales."
            >
              <Input
                id="m-resolve"
                className="al-threshold tabular-nums"
                type="number"
                min={0}
                step="any"
                value={resolve}
                onChange={(e) => setResolve(e.target.value)}
                placeholder="—"
              />
            </Field>
          </div>
          {alert ? (
            <figure className="al-preview">
              <figcaption className="al-preview-head">
                <strong>Vista previa · últimas 24 horas</strong>
                <span className="muted small">Las líneas siguen a los umbrales mientras los editas.</span>
              </figcaption>
              <MetricChart
                series={alert.series}
                alert={{
                  criticalThreshold: body.criticalThreshold,
                  warningThreshold: body.warningThreshold,
                  resolveThreshold: body.resolveThreshold,
                  thresholdType: form.thresholdType,
                }}
                incidents={alert.incidents}
                unit={aggregateUnit(alert.aggregate)}
              />
              <p className="muted small">
                Cada punto es el peor valor de {aggregateFn(alert.aggregate)} en ventanas de {windowLabel(alert.timeWindow)}, agrupado cada 5 minutos.
              </p>
            </figure>
          ) : (
            <p className="muted small al-preview-note">
              <Icon name="activity" size={14} /> Después de crearla verás aquí sus mediciones de las últimas 24 horas con los umbrales encima.
            </p>
          )}
        </fieldset>

        <fieldset className="panel al-panel" disabled={!admin}>
          <legend className="panel-title">Acciones al cambiar de estado</legend>
          <p className="muted small al-lead">Se notifican la apertura del incidente, los cambios entre advertencia y crítico, y la resolución.</p>
          <ActionsEditor actions={form.actions} onChange={(a) => set("actions", a)} members={members} disabled={!admin} />
        </fieldset>

        {admin && alert && (
          <section className="al-danger" aria-labelledby="m-danger">
            <div>
              <h2 id="m-danger" className="al-danger-title">
                Eliminar la alerta
              </h2>
              <p className="muted small">Borra la alerta con sus incidentes y mediciones. Para pausarla sin perder nada, desactívala arriba.</p>
            </div>
            <Button
              type="button"
              variant="ghost"
              className="text-destructive hover:bg-danger-soft hover:text-destructive"
              onClick={remove}
              disabled={busy !== null}
            >
              {busy === "delete" ? <Spinner size={14} /> : <Icon name="trash" size={15} />} Eliminar…
            </Button>
          </section>
        )}

        {admin && alert && (
          <SaveBar
            dirty={dirty}
            formId={formId}
            onDiscard={discard}
            busy={busy === "save"}
            canSave={problems.length === 0 && busy === null}
            error={error}
            message={problems.length ? `Falta: ${problems[0]}` : "Cambios sin guardar en la alerta"}
            saveLabel="Guardar alerta"
          />
        )}

        {admin && !alert && (
          <CreateBar
            formId={formId}
            label="Crear alerta"
            busy={busy === "save"}
            canSubmit={busy === null}
            ready={problems.length === 0}
            message={problems.length ? `Falta: ${problems[0]}` : "Lista para crear"}
            error={error}
            cancelTo={`${base}?tab=metricas`}
          />
        )}
      </form>
    </FormWithSummary>
  );
}
