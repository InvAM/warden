import { Disclosure } from "../../components/Disclosure";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { Field, Spinner } from "../../components/ui";
import { useToast } from "../../components/feedback";
import { CreateBar, FormWithSummary, LiveSummary, SaveBar, SummaryTerm, useUnsavedChanges } from "../../components/forms";
import { useDebounced, useDocumentTitle } from "../../lib/hooks";
import { slugify } from "../../lib/format";
import { absoluteTime } from "../../lib/time";
import { monitorsApi, type AlertTargets, type CronMonitor, type CronMonitorInput, type IntervalUnit, type Schedule } from "./api";
import { AlertTargetsFields, describeSchedule, describeTargets, plural, useMembers } from "./components";
import "./monitors.css";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { CheckboxInput } from "../../components/ui/checkbox";

const PRESETS: { label: string; value: string }[] = [
  { label: "Cada 5 min", value: "*/5 * * * *" },
  { label: "Cada hora", value: "0 * * * *" },
  { label: "Diario 03:00", value: "0 3 * * *" },
  { label: "Lun–Vie 08:00", value: "0 8 * * 1-5" },
  { label: "Semanal (lunes)", value: "0 6 * * 1" },
  { label: "Mensual (día 1)", value: "0 0 1 * *" },
];

const UNITS: { id: IntervalUnit; label: string }[] = [
  { id: "minute", label: "minutos" },
  { id: "hour", label: "horas" },
  { id: "day", label: "días" },
  { id: "week", label: "semanas" },
  { id: "month", label: "meses" },
  { id: "year", label: "años" },
];

function timezones(): string[] {
  const fn = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf;
  const list = fn ? fn("timeZone") : [];
  return ["UTC", ...list.filter((z) => z !== "UTC")];
}

interface FormState extends AlertTargets {
  name: string;
  slug: string;
  scheduleType: "crontab" | "interval";
  crontab: string;
  intervalValue: string;
  intervalUnit: IntervalUnit;
  timezone: string;
  checkinMargin: string;
  maxRuntime: string;
  failureIssueThreshold: string;
  recoveryThreshold: string;
  ownerId: string;
  paused: boolean;
  muted: boolean;
}

function initialState(monitor?: CronMonitor): FormState {
  const browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  if (!monitor) {
    return {
      name: "",
      slug: "",
      scheduleType: "crontab",
      crontab: "0 * * * *",
      intervalValue: "1",
      intervalUnit: "hour",
      timezone: browserTz,
      checkinMargin: "5",
      maxRuntime: "30",
      failureIssueThreshold: "1",
      recoveryThreshold: "1",
      ownerId: "",
      paused: false,
      muted: false,
      // A2: a new monitor emails the whole organization unless the user says otherwise; silence must be a choice.
      notifyAllMembers: true,
      notifyUserIds: [],
      slackWebhookUrl: "",
      webhookUrl: "",
    };
  }
  const s = monitor.schedule;
  return {
    name: monitor.name,
    slug: monitor.slug,
    scheduleType: s.type,
    crontab: s.type === "crontab" ? s.value : "0 * * * *",
    intervalValue: s.type === "interval" ? String(s.value) : "1",
    intervalUnit: s.type === "interval" ? s.unit : "hour",
    timezone: monitor.timezone,
    checkinMargin: String(monitor.checkinMargin),
    maxRuntime: String(monitor.maxRuntime),
    failureIssueThreshold: String(monitor.failureIssueThreshold),
    recoveryThreshold: String(monitor.recoveryThreshold),
    ownerId: monitor.owner ? String(monitor.owner.id) : "",
    paused: monitor.status === "paused",
    muted: monitor.muted,
    notifyAllMembers: monitor.notifyAllMembers,
    notifyUserIds: monitor.notifyUserIds,
    slackWebhookUrl: monitor.slackWebhookUrl,
    webhookUrl: monitor.webhookUrl,
  };
}

function scheduleOf(f: FormState): Schedule {
  return f.scheduleType === "crontab"
    ? { type: "crontab", value: f.crontab.trim() }
    : { type: "interval", value: Number(f.intervalValue), unit: f.intervalUnit };
}

/** Create (no `monitor`) or edit a cron monitor, with a live summary of what it will do. */
export function CronEditorForm({
  monitor,
  onSaved,
  onDirtyChange,
}: {
  monitor?: CronMonitor;
  onSaved: (m: CronMonitor) => void;
  /** Tells the detail page whether the form holds unsaved edits (dot on the "Configuración" tab). */
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const { org, role } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const admin = isAdmin(role);
  const baseline = useMemo(() => initialState(monitor), [monitor]);
  const [form, setForm] = useState<FormState>(baseline);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [preview, setPreview] = useState<{ runs: string[]; error: string | null }>({ runs: [], error: null });
  const members = useMembers(org.slug);
  const zones = useMemo(timezones, []);
  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => setForm((f) => ({ ...f, [k]: v }));
  const dirty = admin && JSON.stringify(form) !== JSON.stringify(baseline);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const { release } = useUnsavedChanges(dirty, { what: monitor ? `«${monitor.name}»` : "el nuevo monitor" });
  useEffect(() => onDirtyChange?.(dirty), [dirty, onDirtyChange]);
  const formId = monitor ? `cron-form-${monitor.id}` : "cron-form-new";

  // The detail page refreshes every 30 s: follow the server while nothing is being edited. While editing, still take
  // server-side changes to the fields the user hasn't touched (e.g. Pausar/Activar in the header), so saving the
  // form doesn't revert them.
  const prevBaseline = useRef(baseline);
  useEffect(() => {
    const prev = prevBaseline.current;
    prevBaseline.current = baseline;
    if (!dirtyRef.current) return setForm(baseline);
    setForm((f) => {
      const next = { ...f };
      for (const k of Object.keys(baseline) as (keyof FormState)[]) {
        if (JSON.stringify(f[k]) === JSON.stringify(prev[k])) (next as Record<keyof FormState, unknown>)[k] = baseline[k];
      }
      return next;
    });
  }, [baseline]);

  const schedule = scheduleOf(form);
  const scheduleKey = useDebounced(JSON.stringify([schedule, form.timezone]), 400);
  useEffect(() => {
    const [s, tz] = JSON.parse(scheduleKey) as [Schedule, string];
    let cancelled = false;
    monitorsApi.schedulePreview(org.slug, project.slug, s, tz).then(
      (r) => !cancelled && setPreview({ runs: r.nextRuns, error: null }),
      (err) => !cancelled && setPreview({ runs: [], error: errorMessage(err) }),
    );
    return () => {
      cancelled = true;
    };
  }, [scheduleKey, org.slug, project.slug]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const body: CronMonitorInput = {
      name: form.name.trim(),
      schedule,
      timezone: form.timezone,
      checkinMargin: Number(form.checkinMargin),
      maxRuntime: Number(form.maxRuntime),
      failureIssueThreshold: Number(form.failureIssueThreshold),
      recoveryThreshold: Number(form.recoveryThreshold),
      ownerId: form.ownerId ? Number(form.ownerId) : null,
      notifyAllMembers: form.notifyAllMembers,
      notifyUserIds: form.notifyUserIds,
      slackWebhookUrl: form.slackWebhookUrl.trim(),
      webhookUrl: form.webhookUrl.trim(),
    };
    if (monitor) {
      body.status = form.paused ? "paused" : "active";
      body.muted = form.muted;
      if (form.slug && form.slug !== monitor.slug) body.slug = form.slug;
    } else if (form.slug.trim()) {
      body.slug = form.slug.trim();
    }
    try {
      const saved = monitor
        ? await monitorsApi.updateCron(org.slug, project.slug, monitor.slug, body)
        : await monitorsApi.createCron(org.slug, project.slug, body);
      toast.success(monitor ? "Monitor actualizado" : "Monitor creado");
      setForm(initialState(saved));
      release();
      onSaved(saved);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const slugPlaceholder = slugify(form.name) || "mi-tarea";
  const margin = Number(form.checkinMargin) || 0;
  const runtime = Number(form.maxRuntime) || 0;
  const fail = Number(form.failureIssueThreshold) || 1;
  const recover = Number(form.recoveryThreshold) || 1;
  const owner = members.data?.find((m) => String(m.userId) === form.ownerId);
  const ownerName = owner ? owner.name || owner.email : null;
  const targets = describeTargets(form, ownerName, { orgName: org.name, byEmail: true, members: members.data });
  const when = preview.error ? null : describeSchedule(schedule);
  const whenText = when ? (/^[A-ZÁÉÍÓÚ][a-záéíóúñ]/.test(when) ? when[0].toLowerCase() + when.slice(1) : when) : null;
  const named = !!form.name.trim();

  const summary = (
    <LiveSummary
      title={monitor ? "Así funciona este monitor" : "Así funcionará"}
      footer={
        preview.runs.length > 0 && !preview.error ? (
          <span>
            Próxima ejecución: <strong>{absoluteTime(preview.runs[0])}</strong> <span className="muted">(tu hora local)</span>
          </span>
        ) : preview.error ? (
          <span className="mon-text-bad">Revisa el horario: {preview.error}</span>
        ) : undefined
      }
    >
      {monitor && form.paused ? (
        <p>
          El monitor está <SummaryTerm value="pausado">pausado</SummaryTerm>: ignoramos sus check-ins y no detectamos ejecuciones perdidas.
        </p>
      ) : (
        <>
          <p>
            Esperamos un check-in de{" "}
            <SummaryTerm value={form.name.trim()} muted={!named}>
              {form.name.trim() || "tu tarea"}
            </SummaryTerm>{" "}
            <SummaryTerm value={whenText} muted={!whenText}>
              {whenText ?? "según el horario"}
            </SummaryTerm>{" "}
            (<SummaryTerm value={form.timezone} />
            ), con <SummaryTerm value={margin}>{plural(margin, "minuto", "minutos")}</SummaryTerm> de margen. Si una ejecución dura más de{" "}
            <SummaryTerm value={runtime}>{plural(runtime, "minuto", "minutos")}</SummaryTerm>, la marcamos como timeout.
          </p>
          <p>
            Tras <SummaryTerm value={fail}>{fail === 1 ? "un fallo" : `${fail} fallos seguidos`}</SummaryTerm> abrimos un incidente y{" "}
            {form.muted ? (
              <>
                <SummaryTerm value="silenciado">no avisamos</SummaryTerm> (está silenciado)
              </>
            ) : targets === "nadie" ? (
              <SummaryTerm value="nadie" warn>
                nadie recibirá avisos
              </SummaryTerm>
            ) : (
              <>
                avisamos a <SummaryTerm value={targets}>{targets}</SummaryTerm>
              </>
            )}
            ; lo cerramos tras <SummaryTerm value={recover}>{plural(recover, "check-in correcto", "check-ins correctos")}</SummaryTerm>.
          </p>
        </>
      )}
    </LiveSummary>
  );

  return (
    <FormWithSummary summary={summary} className="mon-editor">
      <form id={formId} className="mon-form" onSubmit={submit}>
        <fieldset className="mon-form-section" disabled={!admin}>
          <legend>General</legend>
          <div className="mon-form-row">
            <Field label="Nombre" htmlFor="cron-name">
              <Input
                id="cron-name"
                value={form.name}
                onChange={(e) => set("name", e.target.value)}
                maxLength={128}
                required
                placeholder="Respaldo nocturno"
                autoFocus={!monitor}
              />
            </Field>
            <Field label="Slug" htmlFor="cron-slug" hint="Identificador que usa el SDK (monitor_slug).">
              <Input
                id="cron-slug"
                className="font-mono text-[13px]"
                value={form.slug}
                onChange={(e) => set("slug", slugify(e.target.value))}
                placeholder={slugPlaceholder}
                maxLength={50}
              />
            </Field>
          </div>
          <Field label="Responsable" htmlFor="cron-owner" hint="Recibe las notificaciones por correo además de los destinos elegidos.">
            <NativeSelect id="cron-owner" value={form.ownerId} onChange={(e) => set("ownerId", e.target.value)}>
              <option value="">Sin responsable</option>
              {members.data
                ?.filter((m) => m.platformRole !== "supervisor")
                .map((m) => (
                  <option key={m.userId} value={m.userId}>
                    {m.name || m.email}
                    {m.platformRole ? " · Pattern" : ""}
                  </option>
                ))}
            </NativeSelect>
          </Field>
        </fieldset>

        <fieldset className="mon-form-section" disabled={!admin}>
          <legend>Horario</legend>
          <div className="tabs tabs-segmented mon-seg" role="radiogroup" aria-label="Tipo de horario">
            {(["crontab", "interval"] as const).map((t) => (
              <button
                key={t}
                type="button"
                role="radio"
                aria-checked={form.scheduleType === t}
                className={`tab${form.scheduleType === t ? " is-selected" : ""}`}
                onClick={() => set("scheduleType", t)}
              >
                {t === "crontab" ? "Crontab" : "Intervalo"}
              </button>
            ))}
          </div>
          {form.scheduleType === "crontab" ? (
            <>
              <Field label="Expresión crontab" htmlFor="cron-expr" hint="minuto · hora · día del mes · mes · día de la semana">
                <Input
                  id="cron-expr"
                  className="mon-cron-input font-mono text-[13px]"
                  value={form.crontab}
                  onChange={(e) => set("crontab", e.target.value)}
                  required
                  spellCheck={false}
                />
              </Field>
              <div className="mon-presets" aria-label="Atajos">
                {PRESETS.map((p) => (
                  <button
                    key={p.value}
                    type="button"
                    className={`mon-chip${form.crontab.trim() === p.value ? " is-on" : ""}`}
                    aria-pressed={form.crontab.trim() === p.value}
                    onClick={() => set("crontab", p.value)}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            </>
          ) : (
            <div className="mon-form-row mon-interval">
              <Field label="Cada" htmlFor="cron-every">
                <Input id="cron-every" type="number" min={1} step={1} value={form.intervalValue} onChange={(e) => set("intervalValue", e.target.value)} required />
              </Field>
              <Field label="Unidad" htmlFor="cron-unit">
                <NativeSelect id="cron-unit" value={form.intervalUnit} onChange={(e) => set("intervalUnit", e.target.value as IntervalUnit)}>
                  {UNITS.map((u) => (
                    <option key={u.id} value={u.id}>
                      {u.label}
                    </option>
                  ))}
                </NativeSelect>
              </Field>
            </div>
          )}
          <Field label="Zona horaria" htmlFor="cron-tz">
            <NativeSelect id="cron-tz" value={form.timezone} onChange={(e) => set("timezone", e.target.value)}>
              {!zones.includes(form.timezone) && <option value={form.timezone}>{form.timezone}</option>}
              {zones.map((z) => (
                <option key={z} value={z}>
                  {z}
                </option>
              ))}
            </NativeSelect>
          </Field>
          <div className={`mon-preview${preview.error ? " is-error" : ""}`} aria-live="polite">
            {preview.error ? (
              <span>{preview.error}</span>
            ) : (
              <>
                <strong>{describeSchedule(schedule)}</strong>
                {preview.runs.length > 0 && (
                  <ol>
                    {preview.runs.map((r) => (
                      <li key={r}>{absoluteTime(r)}</li>
                    ))}
                  </ol>
                )}
                <span className="muted small">Próximas ejecuciones en tu hora local.</span>
              </>
            )}
          </div>
        </fieldset>

        <Disclosure
          icon="sliders"
          title="Tolerancias y umbrales"
          hint={
            <span className="mon-adv-summary">
              margen {margin} min · máx. {runtime} min · incidente tras {plural(fail, "fallo", "fallos")} · cierre tras {recover} OK
            </span>
          }
        >
          <fieldset className="mon-form-section" disabled={!admin}>
            <legend className="sr-only">Tolerancias y umbrales</legend>
            <div className="mon-form-row">
              <Field label="Margen de check-in (min)" htmlFor="cron-margin" hint="Espera tras la hora prevista antes de marcarlo como perdido.">
                <Input id="cron-margin" type="number" min={1} value={form.checkinMargin} onChange={(e) => set("checkinMargin", e.target.value)} required />
              </Field>
              <Field label="Duración máxima (min)" htmlFor="cron-runtime" hint="Un check-in en curso más largo pasa a timeout.">
                <Input id="cron-runtime" type="number" min={1} value={form.maxRuntime} onChange={(e) => set("maxRuntime", e.target.value)} required />
              </Field>
            </div>
            <div className="mon-form-row">
              <Field label="Fallos para abrir incidente" htmlFor="cron-fail" hint="Errores, perdidos o timeouts consecutivos.">
                <Input
                  id="cron-fail"
                  type="number"
                  min={1}
                  max={720}
                  value={form.failureIssueThreshold}
                  onChange={(e) => set("failureIssueThreshold", e.target.value)}
                  required
                />
              </Field>
              <Field label="OK para cerrar incidente" htmlFor="cron-ok" hint="Check-ins OK consecutivos.">
                <Input id="cron-ok" type="number" min={1} max={720} value={form.recoveryThreshold} onChange={(e) => set("recoveryThreshold", e.target.value)} required />
              </Field>
            </div>
          </fieldset>
        </Disclosure>

        {monitor && (
          <fieldset className="mon-form-section" disabled={!admin}>
            <legend>Estado</legend>
            <div className="mon-form-row">
              <label className="check-row">
                <CheckboxInput checked={form.paused} onChange={(e) => set("paused", e.target.checked)} />
                <span>
                  <span className="check-row-title">Pausado</span>
                  <span className="check-row-hint">Ignora los check-ins y no detecta perdidos.</span>
                </span>
              </label>
              <label className="check-row">
                <CheckboxInput checked={form.muted} onChange={(e) => set("muted", e.target.checked)} />
                <span>
                  <span className="check-row-title">Silenciado</span>
                  <span className="check-row-hint">Registra incidentes sin notificar.</span>
                </span>
              </label>
            </div>
          </fieldset>
        )}

        <div className="mon-form-section">
          <AlertTargetsFields
            org={org.slug}
            orgName={org.name}
            disabled={!admin}
            members={members}
            value={form}
            onChange={(v) => setForm((f) => ({ ...f, ...v }))}
            alsoNotified={!!form.ownerId}
          />
        </div>

        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        {admin && !monitor && (
          <div className="form-actions mon-form-actions create-actions-wide">
            <Button type="submit" disabled={busy || !named}>
              {busy && <Spinner size={14} />} Crear monitor
            </Button>
          </div>
        )}
        {admin && monitor && (
          <SaveBar
            dirty={dirty}
            formId={formId}
            busy={busy}
            canSave={named}
            error={error}
            saveLabel="Guardar cambios"
            onDiscard={() => {
              setForm(baseline);
              setError(null);
            }}
          />
        )}
        {admin && !monitor && (
          <CreateBar
            formId={formId}
            label="Crear monitor"
            busy={busy}
            canSubmit={named}
            ready={named}
            message={named ? "Listo para crear" : "Falta: ponle un nombre al monitor."}
            error={error}
            cancelTo={`/${org.slug}/${project.slug}/crons`}
          />
        )}
      </form>
    </FormWithSummary>
  );
}

export function CronNewPage() {
  const { org } = useOrg();
  const { project } = useProject();
  const navigate = useNavigate();
  useDocumentTitle(`Nuevo cron · ${project.name}`);
  const base = `/${org.slug}/${project.slug}/crons`;
  return (
    <div className="page mon-page">
      <PageHeader
        title="Nuevo monitor cron"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Crons", to: base },
          { label: "Nuevo" },
        ]}
      >
        <p className="page-sub">
          También puedes crearlo desde el código: el SDK envía <code>monitor_config</code> y Warden crea o actualiza el monitor en el primer
          check-in.
        </p>
      </PageHeader>
      <section className="panel">
        <CronEditorForm onSaved={(m) => navigate(`${base}/${m.slug}?tab=instalacion`)} />
      </section>
    </div>
  );
}
