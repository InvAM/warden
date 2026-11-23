// "Alertas de servidores": the organization's rules (thresholds, on/off), who gets notified, incidents and retention.
import { SectionTabs } from "../../components/SectionTabs";
import { useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { PageHeader } from "../../layout/AppShell";
import { useOrg } from "../../session";
import { errorMessage } from "../../api";
import { ErrorState, Field, LoadingBlock, RelTime } from "../../components/ui";
import { useToast } from "../../components/feedback";
import { SaveBar, useUnsavedChanges } from "../../components/forms";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { serversApi, type AlertAction, type AlertRule, type Incident, type RuleKind, type ServerSettings } from "./api";
import { formatNumber, formatPct } from "./shared";
import "./servers.css";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { DataCard, DataCardList } from "../../components/DataCard";
import { CheckboxInput } from "../../components/ui/checkbox";

/** What each rule's numbers mean, in plain words. */
const FIELDS: Record<RuleKind, { threshold?: string; warning?: boolean; minutes?: string; unit?: string }> = {
  cpu: { threshold: "Crítico sobre", warning: true, minutes: "Durante (min)", unit: "%" },
  memory: { threshold: "Crítico sobre", warning: true, minutes: "Durante (min)", unit: "%" },
  disk: { threshold: "Crítico sobre", warning: true, unit: "%" },
  unit_down: {},
  unit_restart: { minutes: "Máximo un aviso cada (min)" },
  silent: { threshold: "Sin datos por más de", unit: "min" },
  http_5xx: { threshold: "Crítico sobre", warning: true, minutes: "En una ventana de (min)", unit: "%" },
};

interface Channels {
  admins: boolean;
  everyone: boolean;
  emails: string;
  slack: string;
  webhook: string;
  /** Actions this page does not edit (Teams, Discord, chosen members): kept as they are. */
  other: AlertAction[];
}

function toChannels(actions: AlertAction[]): Channels {
  const c: Channels = { admins: false, everyone: false, emails: "", slack: "", webhook: "", other: [] };
  for (const a of actions) {
    if (a.type === "email" && a.target === "admins") c.admins = true;
    else if (a.type === "email" && a.target === "all_members") c.everyone = true;
    else if (a.type === "email" && a.target === "emails") c.emails = (a.emails ?? []).join(", ");
    else if (a.type === "slack" && !c.slack) c.slack = a.url ?? "";
    else if (a.type === "webhook" && !c.webhook) c.webhook = a.url ?? "";
    else c.other.push(a);
  }
  return c;
}

function fromChannels(c: Channels): AlertAction[] {
  const out: AlertAction[] = [];
  if (c.admins) out.push({ type: "email", target: "admins" });
  if (c.everyone) out.push({ type: "email", target: "all_members" });
  const emails = c.emails
    .split(/[\s,;]+/)
    .map((e) => e.trim())
    .filter(Boolean);
  if (emails.length) out.push({ type: "email", target: "emails", emails });
  if (c.slack.trim()) out.push({ type: "slack", url: c.slack.trim() });
  if (c.webhook.trim()) out.push({ type: "webhook", url: c.webhook.trim() });
  return [...out, ...c.other];
}

type Draft = Pick<AlertRule, "kind" | "enabled" | "threshold" | "warningThreshold" | "minutes" | "minRequests">;

/** Unsaved edits of the rules form, kept by the page: SectionTabs unmounts the hidden tab. */
interface RulesDraftStore {
  key: string;
  drafts: Draft[];
  channels: Channels;
}

const toDraft = ({ kind, enabled, threshold, warningThreshold, minutes, minRequests }: AlertRule): Draft => ({
  kind,
  enabled,
  threshold,
  warningThreshold,
  minutes,
  minRequests,
});

const rulesKey = (rules: AlertRule[]) => rules.map((r) => r.updatedAt).join();

function RulesForm({
  org,
  rules,
  canManage,
  onSaved,
  store,
  onDirtyChange,
}: {
  org: string;
  rules: AlertRule[];
  canManage: boolean;
  onSaved: (r: AlertRule[]) => void;
  store: MutableRefObject<RulesDraftStore | null>;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const toast = useToast();
  const key = rulesKey(rules);
  const kept = store.current?.key === key ? store.current : null;
  const initialDrafts = useMemo(() => rules.map(toDraft), [rules]);
  const initialChannels = useMemo(() => toChannels(rules[0]?.actions ?? []), [rules]);
  const [drafts, setDrafts] = useState<Draft[]>(() => kept?.drafts ?? initialDrafts);
  const [channels, setChannels] = useState<Channels>(() => kept?.channels ?? initialChannels);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const dirty =
    canManage &&
    (JSON.stringify(drafts) !== JSON.stringify(initialDrafts) ||
      JSON.stringify(fromChannels(channels)) !== JSON.stringify(fromChannels(initialChannels)));
  useEffect(() => {
    store.current = dirty ? { key, drafts, channels } : null;
    onDirtyChange(dirty);
  }, [dirty, key, drafts, channels, store, onDirtyChange]);
  const discard = () => {
    setDrafts(initialDrafts);
    setChannels(initialChannels);
  };
  const recipients = fromChannels(channels);
  const nobody = drafts.some((d) => d.enabled) && recipients.length === 0;
  const mixed = useMemo(() => new Set(rules.map((r) => JSON.stringify(r.actions))).size > 1, [rules]);
  const set = (i: number, patch: Partial<Draft>) => setDrafts((d) => d.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const num = (value: string) => (value.trim() === "" ? null : Number(value));

  const save = async () => {
    setSaving(true);
    // What was saved before, to undo with one click (each rule keeps its own recipients).
    const previous = rules.map((r) => ({ ...toDraft(r), actions: r.actions }));
    try {
      const actions = fromChannels(channels);
      const saved = await serversApi.saveAlerts(
        org,
        drafts.map((d) => ({ ...d, actions })),
      );
      store.current = null;
      onSaved(saved.rules);
      toast.success("Alertas de servidores guardadas", {
        action: {
          label: "Deshacer",
          onClick: () => {
            serversApi.saveAlerts(org, previous).then(
              (restored) => {
                onSaved(restored.rules);
                toast.info("Volvimos a las alertas de antes");
              },
              (err) => toast.error(errorMessage(err)),
            );
          },
        },
      });
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };
  const test = async () => {
    setTesting(true);
    try {
      await serversApi.testAlert(org, fromChannels(channels));
      toast.success("Notificación de prueba en camino");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setTesting(false);
    }
  };

  return (
    <>
      <section className="panel" aria-labelledby="srv-rules-title">
        <h2 id="srv-rules-title" className="panel-title">
          Cuándo avisar
        </h2>
        <ul className="srv-rules">
          {drafts.map((d, i) => {
            const rule = rules[i];
            const f = FIELDS[d.kind];
            return (
              <li key={d.kind} className={`srv-rule${d.enabled ? "" : " is-off"}`}>
                <label className="check-row srv-rule-toggle" htmlFor={`srv-rule-${d.kind}`}>
                  <CheckboxInput
                    id={`srv-rule-${d.kind}`}
                    checked={d.enabled}
                    disabled={!canManage}
                    onChange={(e) => set(i, { enabled: e.target.checked })}
                  />
                  <span>
                    <span className="check-row-title">{rule.label}</span>
                    <span className="check-row-hint">{rule.description}</span>
                  </span>
                </label>
                {(f.threshold || f.minutes) && (
                  <div className="srv-rule-fields">
                    {f.threshold && (
                      <Field label={`${f.threshold} (${f.unit})`} htmlFor={`srv-${d.kind}-t`}>
                        <Input
                          id={`srv-${d.kind}-t`}
                          className="h-8 px-2 text-[13px]"
                          type="number"
                          min={0}
                          step="any"
                          value={d.threshold}
                          disabled={!canManage || !d.enabled}
                          onChange={(e) => set(i, { threshold: Number(e.target.value) })}
                        />
                      </Field>
                    )}
                    {f.warning && (
                      <Field label={`Aviso sobre (${f.unit})`} htmlFor={`srv-${d.kind}-w`} hint="Vacío: sin aviso previo">
                        <Input
                          id={`srv-${d.kind}-w`}
                          className="h-8 px-2 text-[13px]"
                          type="number"
                          min={0}
                          step="any"
                          value={d.warningThreshold ?? ""}
                          disabled={!canManage || !d.enabled}
                          onChange={(e) => set(i, { warningThreshold: num(e.target.value) })}
                        />
                      </Field>
                    )}
                    {f.minutes && (
                      <Field label={f.minutes} htmlFor={`srv-${d.kind}-m`}>
                        <Input
                          id={`srv-${d.kind}-m`}
                          className="h-8 px-2 text-[13px]"
                          type="number"
                          min={0}
                          step={1}
                          value={d.minutes}
                          disabled={!canManage || !d.enabled}
                          onChange={(e) => set(i, { minutes: Number(e.target.value) })}
                        />
                      </Field>
                    )}
                    {d.kind === "http_5xx" && (
                      <Field label="Mínimo de peticiones" htmlFor="srv-5xx-min" hint="Con menos tráfico no se evalúa">
                        <Input
                          id="srv-5xx-min"
                          className="h-8 px-2 text-[13px]"
                          type="number"
                          min={0}
                          step={1}
                          value={d.minRequests}
                          disabled={!canManage || !d.enabled}
                          onChange={(e) => set(i, { minRequests: Number(e.target.value) })}
                        />
                      </Field>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      <section className="panel" aria-labelledby="srv-channels-title">
        <h2 id="srv-channels-title" className="panel-title">
          A quién avisar
        </h2>
        <p className="muted small srv-panel-intro">
          Se avisa al abrirse una alerta, si empeora a crítica y cuando se resuelve.
          {mixed && " Las reglas tienen canales distintos: al guardar, estos se aplican a todas."}
        </p>
        <div className="check-group">
          <label className="check-row" htmlFor="srv-ch-admins">
            <CheckboxInput
              id="srv-ch-admins"
              checked={channels.admins}
              disabled={!canManage}
              onChange={(e) => setChannels((c) => ({ ...c, admins: e.target.checked }))}
            />
            <span>
              <span className="check-row-title">Correo a los administradores</span>
              <span className="check-row-hint">Admins y owners de la organización.</span>
            </span>
          </label>
          <label className="check-row" htmlFor="srv-ch-all">
            <CheckboxInput
              id="srv-ch-all"
              checked={channels.everyone}
              disabled={!canManage}
              onChange={(e) => setChannels((c) => ({ ...c, everyone: e.target.checked }))}
            />
            <span>
              <span className="check-row-title">Correo a todos los miembros</span>
              <span className="check-row-hint">Útil en equipos pequeños.</span>
            </span>
          </label>
        </div>
        <div className="srv-channel-fields">
          <Field label="Otros correos" htmlFor="srv-ch-emails" hint="Separados por coma">
            <Input
              id="srv-ch-emails"
              value={channels.emails}
              disabled={!canManage}
              placeholder="soporte@pattern.pe"
              onChange={(e) => setChannels((c) => ({ ...c, emails: e.target.value }))}
            />
          </Field>
          <Field label="Slack (incoming webhook)" htmlFor="srv-ch-slack">
            <Input
              id="srv-ch-slack"
              className="font-mono text-[13px]"
              value={channels.slack}
              disabled={!canManage}
              placeholder="https://hooks.slack.com/services/…"
              onChange={(e) => setChannels((c) => ({ ...c, slack: e.target.value }))}
            />
          </Field>
          <Field label="Webhook (JSON)" htmlFor="srv-ch-webhook">
            <Input
              id="srv-ch-webhook"
              className="font-mono text-[13px]"
              value={channels.webhook}
              disabled={!canManage}
              placeholder="https://…"
              onChange={(e) => setChannels((c) => ({ ...c, webhook: e.target.value }))}
            />
          </Field>
        </div>
        {channels.other.length > 0 && (
          <p className="muted small">También: {channels.other.map((a) => a.type).join(", ")} (se mantienen).</p>
        )}
        {nobody && (
          <div className="srv-nobody" role="alert">
            <Icon name="alert" size={15} />
            <span>
              <strong>Nadie recibirá avisos.</strong> Hay reglas activas pero ningún canal elegido.
            </span>
            {canManage && (
              <Button type="button" variant="outline" size="sm" onClick={() => setChannels((c) => ({ ...c, admins: true }))}>
                Avisar a los administradores
              </Button>
            )}
          </div>
        )}
        {canManage ? (
          <div className="srv-form-actions">
            <Button type="button" variant="outline" onClick={test} disabled={testing || saving || recipients.length === 0}>
              {testing ? "Enviando…" : "Enviar prueba"}
            </Button>
            {!dirty && <span className="muted small">Sin cambios por guardar.</span>}
          </div>
        ) : (
          <p className="muted small">Solo los administradores pueden cambiar las alertas.</p>
        )}
      </section>
      <SaveBar
        dirty={dirty}
        onSave={() => void save()}
        onDiscard={discard}
        busy={saving}
        saveLabel="Guardar alertas"
        message={nobody ? "Cambios sin guardar · nadie recibirá avisos" : "Cambios sin guardar"}
      />
    </>
  );
}

function IncidentsPanel({ org }: { org: string }) {
  const [status, setStatus] = useState<"open" | "all">("open");
  const state = useAsync(() => serversApi.incidents(org, status), [org, status]);
  const rows: Incident[] = state.data?.results ?? [];
  return (
    <section className="panel" aria-labelledby="srv-history-title">
      <div className="srv-panel-head">
        <h2 id="srv-history-title" className="panel-title">
          Alertas
        </h2>
        <Tabs
          idPrefix="srv-inc"
          label="Estado"
          value={status}
          onChange={setStatus}
          variant="segmented"
          tabs={[
            { id: "open", label: "Activas" },
            { id: "all", label: "Historial" },
          ]}
        />
      </div>
      {state.error && <ErrorState message={state.error} onRetry={state.reload} />}
      {!state.data && state.loading && <LoadingBlock rows={2} />}
      {state.data && rows.length === 0 && (
        <p className="muted small">{status === "open" ? "Ninguna alerta activa. Todo en orden." : "Sin alertas registradas."}</p>
      )}
      {rows.length > 0 && (
        <>
          <DataCardList label="Alertas">
            {rows.map((i) => (
              <DataCard
                key={i.id}
                title={i.title}
                subtitle={
                  <>
                    <Link to={`/${org}/servers/${i.host.id}`}>{i.host.name}</Link>
                    {i.project && ` · ${i.project.name}`}
                  </>
                }
                aside={<span className={`srv-sev srv-sev-${i.severity}`}>{i.severity === "critical" ? "Crítico" : "Advertencia"}</span>}
                fields={[
                  [
                    "Valor (máx.)",
                    i.kind === "unit_down" ? "–" : i.kind === "silent" ? `${formatNumber(i.peakValue)} min` : formatPct(i.peakValue, 1),
                  ],
                  ["Desde", <RelTime value={i.startedAt} />],
                  ["Resuelta", i.resolvedAt ? <RelTime value={i.resolvedAt} /> : <span className="srv-text-bad">Activa</span>],
                ]}
              />
            ))}
          </DataCardList>
          <div className="table-scroll hidden sm:block">
            <table className="data-table srv-table">
              <thead>
                <tr>
                  <th scope="col">Alerta</th>
                  <th scope="col">Servidor</th>
                  <th scope="col">Nivel</th>
                  <th scope="col" className="num">
                    Valor (máx.)
                  </th>
                  <th scope="col">Desde</th>
                  <th scope="col">Resuelta</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((i) => (
                  <tr key={i.id}>
                    <td>
                      {i.title}
                      {i.project && <span className="muted"> · {i.project.name}</span>}
                    </td>
                    <td>
                      <Link to={`/${org}/servers/${i.host.id}`}>{i.host.name}</Link>
                    </td>
                    <td>
                      <span className={`srv-sev srv-sev-${i.severity}`}>{i.severity === "critical" ? "Crítico" : "Advertencia"}</span>
                    </td>
                    <td className="num">
                      {i.kind === "unit_down" ? "–" : i.kind === "silent" ? `${formatNumber(i.peakValue)} min` : formatPct(i.peakValue, 1)}
                    </td>
                    <td>
                      <RelTime value={i.startedAt} />
                    </td>
                    <td>{i.resolvedAt ? <RelTime value={i.resolvedAt} /> : <span className="srv-text-bad">Activa</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

function RetentionPanel({ org }: { org: string }) {
  const [saving, setSaving] = useState(false);
  const toast = useToast();
  const state = useAsync(() => serversApi.settings(org), [org]);
  const [form, setForm] = useState<{ minute: string; hour: string } | null>(null);
  const s: ServerSettings | null = state.data ?? null;
  useEffect(() => {
    if (s) setForm({ minute: s.minuteRetentionDays?.toString() ?? "", hour: s.hourRetentionDays?.toString() ?? "" });
  }, [s]);
  if (!s || !form) return null;
  const dirty =
    form.minute.trim() !== (s.minuteRetentionDays?.toString() ?? "") || form.hour.trim() !== (s.hourRetentionDays?.toString() ?? "");
  const save = async () => {
    setSaving(true);
    try {
      await serversApi.saveSettings(org, {
        minuteRetentionDays: form.minute.trim() ? Number(form.minute) : null,
        hourRetentionDays: form.hour.trim() ? Number(form.hour) : null,
      });
      toast.success("Retención guardada");
      state.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };
  return (
    <section className="panel" aria-labelledby="srv-retention-title">
      <h2 id="srv-retention-title" className="panel-title">
        Cuánto tiempo guardar
      </h2>
      <p className="muted small srv-panel-intro">
        Los datos minuto a minuto se guardan {s.minuteRetentionDays ?? s.defaults.minuteRetentionDays} días; los resúmenes por hora,{" "}
        {s.hourRetentionDays ?? s.defaults.hourRetentionDays} días. Un servidor sin datos por más tiempo que eso se olvida.
      </p>
      <div className="srv-channel-fields">
        <Field label="Minuto a minuto (días)" htmlFor="srv-ret-min" hint={`Por defecto ${s.defaults.minuteRetentionDays}`}>
          <Input
            id="srv-ret-min"
            className="h-8 px-2 text-[13px]"
            type="number"
            min={1}
            max={s.maxRetentionDays}
            value={form.minute}
            disabled={!s.canManage}
            onChange={(e) => setForm({ ...form, minute: e.target.value })}
          />
        </Field>
        <Field label="Por hora (días)" htmlFor="srv-ret-hour" hint={`Por defecto ${s.defaults.hourRetentionDays}`}>
          <Input
            id="srv-ret-hour"
            className="h-8 px-2 text-[13px]"
            type="number"
            min={1}
            max={s.maxRetentionDays}
            value={form.hour}
            disabled={!s.canManage}
            onChange={(e) => setForm({ ...form, hour: e.target.value })}
          />
        </Field>
      </div>
      {s.canManage && (
        <div className="srv-form-actions">
          <Button type="button" variant="outline" onClick={save} disabled={!dirty || saving}>
            {saving ? "Guardando…" : "Guardar retención"}
          </Button>
        </div>
      )}
    </section>
  );
}

export function AlertsPage() {
  const { org } = useOrg();
  useDocumentTitle(`Alertas de servidores · ${org.name}`);
  const state = useAsync(() => serversApi.alerts(org.slug), [org.slug]);
  const [rules, setRules] = useState<AlertRule[] | null>(null);
  const shown = rules ?? state.data?.rules ?? null;
  // Rule edits survive a tab switch (kept here) and leaving the page with them asks first.
  const draftStore = useRef<RulesDraftStore | null>(null);
  const [rulesDirty, setRulesDirty] = useState(false);
  useUnsavedChanges(rulesDirty, { what: "las alertas de servidores" });
  const location = useLocation();
  const navigate = useNavigate();
  const onRulesTab = location.hash === "#reglas";
  // N2: the number of active alerts on the "Alertas" tab, visible from every tab.
  const open = useAsync(() => serversApi.incidents(org.slug, "open"), [org.slug]);
  const openCount = open.data?.results.length;
  return (
    <div className="page page-wide srv-page">
      <PageHeader
        title="Alertas de servidores"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: "Servidores", to: `/${org.slug}/servers` }, { label: "Alertas" }]}
        description="Warden revisa cada minuto los datos del agente y avisa cuando algo se sale de lo normal: CPU, memoria, disco, servicios caídos o errores 5xx."
      />
      <SectionTabs
        label="Alertas de servidores"
        tabs={[
          {
            id: "alertas",
            label: "Alertas",
            icon: "bellRing",
            count: openCount ? openCount : undefined,
            content: <IncidentsPanel org={org.slug} />,
          },
          {
            id: "reglas",
            label: "Cuándo y a quién avisar",
            icon: "sliders",
            content: (
              <>
                {state.error && !state.data && <ErrorState message={state.error} onRetry={state.reload} />}
                {!shown && state.loading && <LoadingBlock rows={5} />}
                {shown && state.data && (
                  <RulesForm
                    key={rulesKey(shown)}
                    org={org.slug}
                    rules={shown}
                    canManage={state.data.canManage}
                    onSaved={setRules}
                    store={draftStore}
                    onDirtyChange={setRulesDirty}
                  />
                )}
              </>
            ),
          },
          { id: "retencion", label: "Cuánto tiempo guardar", icon: "clock", content: <RetentionPanel org={org.slug} /> },
        ]}
      />
      {/* Edits of the rules are kept while another tab is open: say so, and offer the way back. */}
      <SaveBar
        dirty={rulesDirty && !onRulesTab}
        message="Cambios sin guardar en «Cuándo y a quién avisar»"
        saveLabel="Volver a las reglas"
        onSave={() => navigate({ pathname: location.pathname, search: location.search, hash: "reglas" }, { replace: true })}
        onDiscard={() => {
          draftStore.current = null;
          setRulesDirty(false);
        }}
      />
    </div>
  );
}
