import { Disclosure } from "../../components/Disclosure";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { Field, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useToast } from "../../components/feedback";
import { CreateBar, FormWithSummary, LiveSummary, SaveBar, SummaryTerm, useUnsavedChanges } from "../../components/forms";
import { useDocumentTitle } from "../../lib/hooks";
import { absoluteTime } from "../../lib/time";
import { monitorsApi, type UptimeConfig, type UptimeMonitor, type UptimeTestResult } from "./api";
import { AlertTargetsFields, UptimeBadge, describeTargets, formatMs, plural, useMembers } from "./components";
import "./monitors.css";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import { NativeSelect } from "../../components/ui/native-select";
import { CheckboxInput } from "../../components/ui/checkbox";

const METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"];
const INTERVALS = [1, 5, 10, 30, 60];

const intervalShort = (i: number) => (i === 60 ? "1 h" : `${i} min`);
const intervalWords = (i: number) => (i === 1 ? "cada minuto" : i === 60 ? "cada hora" : `cada ${i} minutos`);

interface FormState extends Omit<UptimeConfig, "headers" | "environment" | "timeoutSeconds" | "failureThreshold" | "recoveryThreshold" | "sslWarningDays"> {
  headers: { key: string; value: string }[];
  environment: string;
  timeoutSeconds: string;
  failureThreshold: string;
  recoveryThreshold: string;
  sslWarningDays: string;
}

function initialState(monitor?: UptimeMonitor, url?: string | null): FormState {
  return {
    name: monitor?.name ?? "",
    url: monitor?.url ?? (url || "https://"),
    method: monitor?.method ?? "GET",
    headers: Object.entries(monitor?.headers ?? {}).map(([key, value]) => ({ key, value })),
    body: monitor?.body ?? "",
    intervalMinutes: monitor?.intervalMinutes ?? 5,
    timeoutSeconds: String(monitor?.timeoutSeconds ?? 10),
    expectedStatus: monitor?.expectedStatus ?? "2xx",
    responseContains: monitor?.responseContains ?? "",
    followRedirects: monitor?.followRedirects ?? true,
    environment: monitor?.environment ?? "",
    active: monitor?.active ?? true,
    failureThreshold: String(monitor?.failureThreshold ?? 1),
    recoveryThreshold: String(monitor?.recoveryThreshold ?? 1),
    sslWarningDays: String(monitor?.sslWarningDays ?? 14),
    // A2: a new monitor emails the whole organization unless the user says otherwise; silence must be a choice.
    notifyAllMembers: monitor?.notifyAllMembers ?? true,
    notifyUserIds: monitor?.notifyUserIds ?? [],
    slackWebhookUrl: monitor?.slackWebhookUrl ?? "",
    webhookUrl: monitor?.webhookUrl ?? "",
  };
}

function toPayload(f: FormState, maskedHeaders: boolean): Partial<UptimeConfig> {
  const payload: Partial<UptimeConfig> = {
    name: f.name.trim(),
    url: f.url.trim(),
    method: f.method,
    body: ["GET", "HEAD"].includes(f.method) ? "" : f.body,
    intervalMinutes: f.intervalMinutes,
    timeoutSeconds: Number(f.timeoutSeconds),
    expectedStatus: f.expectedStatus.trim(),
    responseContains: f.responseContains,
    followRedirects: f.followRedirects,
    environment: f.environment.trim(),
    active: f.active,
    failureThreshold: Number(f.failureThreshold),
    recoveryThreshold: Number(f.recoveryThreshold),
    sslWarningDays: Number(f.sslWarningDays),
    notifyAllMembers: f.notifyAllMembers,
    notifyUserIds: f.notifyUserIds,
    slackWebhookUrl: f.slackWebhookUrl.trim(),
    webhookUrl: f.webhookUrl.trim(),
  };
  if (!maskedHeaders) {
    payload.headers = Object.fromEntries(f.headers.filter((h) => h.key.trim()).map((h) => [h.key.trim(), h.value]));
  }
  return payload;
}

const sameForm = (a: FormState, b: FormState) => JSON.stringify(a) === JSON.stringify(b);

/** "api.example.com/health" for the summary, or null while the URL is not valid yet. */
function shortUrl(raw: string): string | null {
  try {
    const u = new URL(raw.trim());
    if (!/^https?:$/.test(u.protocol) || !u.hostname.includes(".")) return null;
    const path = u.pathname === "/" ? "" : u.pathname;
    return `${u.host}${path}${u.search}`;
  } catch {
    return null;
  }
}

function urlProblem(raw: string): string | null {
  const v = raw.trim();
  if (!v || v === "https://" || v === "http://") return "Escribe la URL que quieres vigilar.";
  if (!/^https?:\/\//i.test(v)) return "Debe empezar por https:// o http://.";
  return shortUrl(v) ? null : "No parece una URL válida (falta el dominio).";
}

/**
 * Create (no `monitor`) or edit an uptime monitor. URL, name and frequency up front; the rest folds into
 * "Opciones avanzadas", whose closed row says what is chosen inside. A live summary explains the result.
 */
export function UptimeEditorForm({
  monitor,
  onSaved,
  initialUrl,
  onDirtyChange,
}: {
  monitor?: UptimeMonitor;
  onSaved: (m: UptimeMonitor) => void;
  initialUrl?: string | null;
  /** Tells the detail page whether the form holds unsaved edits (dot on the "Configuración" tab). */
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const { org, role } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const admin = isAdmin(role);
  const members = useMembers(org.slug);
  const baseline = useMemo(() => initialState(monitor, initialUrl), [monitor, initialUrl]);
  const [form, setForm] = useState<FormState>(baseline);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [test, setTest] = useState<UptimeTestResult | null>(null);
  const [urlTouched, setUrlTouched] = useState(false);
  // "Opciones avanzadas" unmounts while closed, so the browser can't validate the fields inside it: check them here.
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => setForm((f) => ({ ...f, [k]: v }));
  const dirty = admin && !sameForm(form, baseline);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const { release } = useUnsavedChanges(dirty, { what: monitor ? `«${monitor.name}»` : "el nuevo monitor" });
  useEffect(() => onDirtyChange?.(dirty), [dirty, onDirtyChange]);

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

  const hasBody = !["GET", "HEAD"].includes(form.method);
  const urlError = urlTouched ? urlProblem(form.url) : null;
  const formId = monitor ? `uptime-form-${monitor.id}` : "uptime-form-new";

  const advancedProblem = (): { id: string; message: string } | null => {
    const num = (v: unknown, min: number, max: number) => {
      const s = String(v).trim();
      const n = Number(s);
      return s !== "" && Number.isInteger(n) && n >= min && n <= max;
    };
    if (!String(form.expectedStatus).trim()) return { id: "up-status", message: "Indica los códigos esperados (p. ej. 2xx)." };
    if (!num(form.timeoutSeconds, 1, 30)) return { id: "up-timeout", message: "El timeout debe ser un número entero entre 1 y 30 segundos." };
    if (!num(form.failureThreshold, 1, 20)) return { id: "up-fail", message: "«Fallos para abrir incidente» debe estar entre 1 y 20." };
    if (!num(form.recoveryThreshold, 1, 20)) return { id: "up-ok", message: "«Éxitos para cerrarlo» debe estar entre 1 y 20." };
    if (!num(form.sslWarningDays, 0, 365)) return { id: "up-ssl", message: "El aviso de certificado debe estar entre 0 y 365 días." };
    return null;
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (urlProblem(form.url)) {
      setUrlTouched(true);
      document.getElementById("up-url")?.focus();
      return;
    }
    const adv = advancedProblem();
    if (adv) {
      setError(adv.message);
      setAdvancedOpen(true);
      requestAnimationFrame(() => document.getElementById(adv.id)?.focus());
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const body = toPayload(form, false);
      const saved = monitor
        ? await monitorsApi.updateUptime(org.slug, project.slug, monitor.id, body)
        : await monitorsApi.createUptime(org.slug, project.slug, body);
      toast.success(monitor ? "Monitor actualizado" : "Monitor creado. La primera comprobación sale en segundos.");
      setForm(initialState(saved));
      release();
      onSaved(saved);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const runTest = async () => {
    if (urlProblem(form.url)) {
      setUrlTouched(true);
      document.getElementById("up-url")?.focus();
      return;
    }
    setTesting(true);
    setTest(null);
    setError(null);
    try {
      setTest(await monitorsApi.testUptime(org.slug, project.slug, toPayload(form, false)));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setTesting(false);
    }
  };

  const setHeader = (i: number, key: "key" | "value", v: string) =>
    set(
      "headers",
      form.headers.map((h, j) => (j === i ? { ...h, [key]: v } : h)),
    );

  const fail = Number(form.failureThreshold) || 1;
  const recover = Number(form.recoveryThreshold) || 1;
  const ssl = Number(form.sslWarningDays) || 0;
  const headerCount = form.headers.filter((h) => h.key.trim()).length;
  const advancedSummary = [
    form.method,
    form.expectedStatus.trim() || "2xx",
    form.followRedirects ? "sigue redirecciones" : "sin redirecciones",
    `timeout ${form.timeoutSeconds || "?"} s`,
    `incidente tras ${plural(fail, "fallo", "fallos")}`,
    headerCount ? plural(headerCount, "encabezado", "encabezados") : null,
    form.environment.trim() ? form.environment.trim() : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const targets = describeTargets(form, null, { orgName: org.name, byEmail: true, members: members.data });
  const target = shortUrl(form.url);
  const domainName = target ? target.split("/")[0] : "";
  const missing = urlProblem(form.url);

  const summary = (
    <LiveSummary
      title={monitor ? "Así funciona este monitor" : "Así funcionará"}
      footer={
        admin && (
          <div className="mon-summary-test">
            <Button type="button" variant="outline" size="sm" onClick={runTest} disabled={testing || busy}>
              {testing ? <Spinner size={14} /> : <Icon name="send" size={14} />} Probar ahora
            </Button>
            <span className="muted small">Hace una comprobación real sin guardar nada.</span>
            {test && (
              <div className={`mon-test-result is-${test.status}`} role="status">
                <UptimeBadge status={test.status} />
                <span>
                  {test.statusCode ? `HTTP ${test.statusCode}` : "Sin respuesta"} · {formatMs(test.responseTimeMs)}
                </span>
                {test.error && <span className="mon-text-bad">{test.error}</span>}
                {test.sslExpiresAt && (
                  <span className="muted">
                    Certificado vence {absoluteTime(test.sslExpiresAt)} ({test.sslDaysLeft} días)
                  </span>
                )}
              </div>
            )}
          </div>
        )
      }
    >
      {monitor && !form.active ? (
        <p>
          El monitor está <SummaryTerm value="pausado">pausado</SummaryTerm>: no haremos comprobaciones hasta que lo reanudes.
        </p>
      ) : (
        <>
          <p>
            Revisaremos{" "}
            <SummaryTerm value={target} muted={!target}>
              {target ?? "tu URL"}
            </SummaryTerm>{" "}
            <SummaryTerm value={form.intervalMinutes}>{intervalWords(form.intervalMinutes)}</SummaryTerm> con una petición{" "}
            <SummaryTerm value={form.method} />. Si no responde <SummaryTerm value={form.expectedStatus.trim() || "2xx"} /> en{" "}
            <SummaryTerm value={form.timeoutSeconds}>{form.timeoutSeconds || "?"} s</SummaryTerm>{" "}
            <SummaryTerm value={fail}>{fail === 1 ? "una vez" : `${fail} veces seguidas`}</SummaryTerm>, abriremos un incidente{" "}
            {targets === "nadie" ? (
              <>
                pero{" "}
                <SummaryTerm value="nadie" warn>
                  nadie recibirá avisos
                </SummaryTerm>
              </>
            ) : (
              <>
                y avisaremos a <SummaryTerm value={targets}>{targets}</SummaryTerm>
              </>
            )}
            .
          </p>
          <p>
            Lo cerraremos tras <SummaryTerm value={recover}>{plural(recover, "comprobación correcta", "comprobaciones correctas")}</SummaryTerm>
            {target && form.url.trim().toLowerCase().startsWith("https") && ssl > 0 ? (
              <>
                {" "}
                y te avisaremos <SummaryTerm value={ssl}>{plural(ssl, "día", "días")}</SummaryTerm> antes de que venza el certificado
              </>
            ) : null}
            .
          </p>
        </>
      )}
    </LiveSummary>
  );

  return (
    <FormWithSummary summary={summary} className="mon-editor">
      <form id={formId} className="mon-form" onSubmit={submit} noValidate>
        <fieldset className="mon-form-section mon-essentials" disabled={!admin}>
          <legend>Qué vigilamos</legend>
          <Field label="URL" htmlFor="up-url" hint={!urlError && "Sólo direcciones públicas: las IP privadas, locales o de metadatos se rechazan."}>
            <Input
              id="up-url"
              className="mon-url-input font-mono"
              type="url"
              value={form.url}
              onChange={(e) => set("url", e.target.value)}
              onBlur={() => setUrlTouched(true)}
              required
              maxLength={2000}
              aria-invalid={!!urlError}
              aria-describedby={urlError ? "up-url-error" : undefined}
              autoFocus={!monitor}
              spellCheck={false}
            />
            {urlError && (
              <p className="field-error mon-field-error" id="up-url-error" role="alert">
                <Icon name="alert" size={13} /> {urlError}
              </p>
            )}
          </Field>
          <Field label="Nombre" htmlFor="up-name" hint="Si lo dejas vacío usamos el dominio.">
            <Input id="up-name" value={form.name} onChange={(e) => set("name", e.target.value)} maxLength={128} placeholder={domainName || "API pública"} />
          </Field>
          <fieldset className="mon-interval-field">
            <legend className="field-label">Frecuencia</legend>
            <div className="mon-radio-chips">
              {INTERVALS.map((i) => (
                <label key={i} className={`mon-radio-chip${form.intervalMinutes === i ? " is-on" : ""}`}>
                  <input
                    type="radio"
                    name={`${formId}-interval`}
                    value={i}
                    checked={form.intervalMinutes === i}
                    onChange={() => set("intervalMinutes", i)}
                    aria-label={intervalWords(i)}
                  />
                  <span aria-hidden="true">{intervalShort(i)}</span>
                </label>
              ))}
            </div>
          </fieldset>
        </fieldset>

        <Disclosure icon="sliders" title="Opciones avanzadas" open={advancedOpen} onOpenChange={setAdvancedOpen} hint={<span className="mon-adv-summary">{advancedSummary}</span>}>
          <fieldset className="mon-form-section" disabled={!admin}>
            <legend>Solicitud</legend>
            <Field label="Método" htmlFor="up-method">
              <NativeSelect id="up-method" className="mon-select-auto" value={form.method} onChange={(e) => set("method", e.target.value)}>
                {METHODS.map((m) => (
                  <option key={m}>{m}</option>
                ))}
              </NativeSelect>
            </Field>
            <div className="mon-headers">
              <span className="field-label">Encabezados</span>
              {form.headers.map((h, i) => (
                <div key={i} className="mon-header-row">
                  <Input
                    className="h-8 px-2 font-mono text-[13px]"
                    aria-label="Nombre del encabezado"
                    placeholder="Authorization"
                    value={h.key}
                    onChange={(e) => setHeader(i, "key", e.target.value)}
                  />
                  <Input
                    className="h-8 px-2 font-mono text-[13px]"
                    aria-label="Valor del encabezado"
                    placeholder="Bearer …"
                    value={h.value}
                    onChange={(e) => setHeader(i, "value", e.target.value)}
                  />
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    aria-label="Quitar encabezado"
                    onClick={() =>
                      set(
                        "headers",
                        form.headers.filter((_, j) => j !== i),
                      )
                    }
                  >
                    <Icon name="x" size={14} />
                  </Button>
                </div>
              ))}
              <Button type="button" variant="outline" size="sm" className="mon-add" onClick={() => set("headers", [...form.headers, { key: "", value: "" }])}>
                <Icon name="plus" size={14} /> Añadir encabezado
              </Button>
            </div>
            {hasBody && (
              <Field label="Cuerpo" htmlFor="up-body" hint="Se envía tal cual; añade Content-Type en los encabezados si hace falta.">
                <Textarea id="up-body" className="font-mono" rows={4} value={form.body} onChange={(e) => set("body", e.target.value)} maxLength={10000} />
              </Field>
            )}
          </fieldset>

          <fieldset className="mon-form-section" disabled={!admin}>
            <legend>Respuesta esperada</legend>
            <div className="mon-form-row">
              <Field label="Códigos esperados" htmlFor="up-status" hint="Ej.: 2xx · 200-299,301 · 200,204">
                <Input
                  id="up-status"
                  className="font-mono text-[13px]"
                  value={form.expectedStatus}
                  onChange={(e) => set("expectedStatus", e.target.value)}
                  required
                  maxLength={100}
                />
              </Field>
              <Field label="La respuesta contiene" htmlFor="up-contains" hint="Opcional. Texto que debe aparecer en el cuerpo (primer MB).">
                <Input id="up-contains" value={form.responseContains} onChange={(e) => set("responseContains", e.target.value)} maxLength={500} />
              </Field>
            </div>
            <label className="check-row">
              <CheckboxInput checked={form.followRedirects} onChange={(e) => set("followRedirects", e.target.checked)} />
              <span>
                <span className="check-row-title">Seguir redirecciones</span>
                <span className="check-row-hint">Hasta 5 saltos; cada destino se vuelve a validar y no reenviamos credenciales a otro dominio.</span>
              </span>
            </label>
          </fieldset>

          <fieldset className="mon-form-section" disabled={!admin}>
            <legend>Umbrales</legend>
            <div className="mon-form-row mon-form-row-3">
              <Field label="Timeout (s)" htmlFor="up-timeout">
                <Input id="up-timeout" type="number" min={1} max={30} value={form.timeoutSeconds} onChange={(e) => set("timeoutSeconds", e.target.value)} required />
              </Field>
              <Field label="Fallos para abrir incidente" htmlFor="up-fail">
                <Input id="up-fail" type="number" min={1} max={20} value={form.failureThreshold} onChange={(e) => set("failureThreshold", e.target.value)} required />
              </Field>
              <Field label="Éxitos para cerrarlo" htmlFor="up-ok">
                <Input id="up-ok" type="number" min={1} max={20} value={form.recoveryThreshold} onChange={(e) => set("recoveryThreshold", e.target.value)} required />
              </Field>
            </div>
            <div className="mon-form-row">
              <Field label="Aviso de certificado (días)" htmlFor="up-ssl" hint="0 = sin aviso.">
                <Input id="up-ssl" type="number" min={0} max={365} value={form.sslWarningDays} onChange={(e) => set("sslWarningDays", e.target.value)} required />
              </Field>
              <Field label="Entorno" htmlFor="up-env" hint="Etiqueta opcional.">
                <Input id="up-env" value={form.environment} onChange={(e) => set("environment", e.target.value)} maxLength={64} placeholder="production" />
              </Field>
            </div>
          </fieldset>
        </Disclosure>

        {monitor && (
          <fieldset className="mon-form-section" disabled={!admin}>
            <legend>Estado</legend>
            <label className="check-row">
              <CheckboxInput checked={form.active} onChange={(e) => set("active", e.target.checked)} />
              <span>
                <span className="check-row-title">Activo</span>
                <span className="check-row-hint">Desmárcalo para pausar las comprobaciones.</span>
              </span>
            </label>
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
          />
        </div>

        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        {admin && !monitor && (
          <div className="form-actions mon-form-actions create-actions-wide">
            <Button type="submit" disabled={busy || testing}>
              {busy && <Spinner size={14} />} Crear monitor
            </Button>
          </div>
        )}
        {admin && monitor && (
          <SaveBar
            dirty={dirty}
            formId={formId}
            busy={busy}
            canSave={!testing}
            error={error}
            saveLabel="Guardar cambios"
            onDiscard={() => {
              setForm(baseline);
              setError(null);
              setUrlTouched(false);
            }}
          />
        )}
        {admin && !monitor && (
          <CreateBar
            formId={formId}
            label="Crear monitor"
            busy={busy}
            canSubmit={!testing}
            ready={!missing}
            message={missing ? "Falta: la URL que quieres vigilar." : "Listo para crear"}
            error={error}
            cancelTo={`/${org.slug}/${project.slug}/uptime`}
          />
        )}
      </form>
    </FormWithSummary>
  );
}

export function UptimeNewPage() {
  const { org } = useOrg();
  const { project } = useProject();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  useDocumentTitle(`Nuevo uptime · ${project.name}`);
  const base = `/${org.slug}/${project.slug}/uptime`;
  return (
    <div className="page mon-page">
      <PageHeader
        title="Nuevo monitor de uptime"
        description="Basta con la URL: los valores por defecto sirven para casi todo y puedes ajustarlos después."
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Uptime", to: base },
          { label: "Nuevo" },
        ]}
      />
      <section className="panel">
        <UptimeEditorForm initialUrl={params.get("url")} onSaved={(m) => navigate(`${base}/${m.id}`)} />
      </section>
    </div>
  );
}
