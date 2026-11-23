import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { errorMessage } from "../../api";
import { useOrg, useProject } from "../../session";
import { Field, Spinner } from "../../components/ui";
import { Icon, type IconName } from "../../components/Icon";
import { useToast } from "../../components/feedback";
import { SaveBar } from "../../components/forms";
import { Disclosure } from "../../components/Disclosure";
import { useDebounced } from "../../lib/hooks";
import { SettingsCard } from "../../pages/ProjectSettings";
import { privacyApi, type CustomRule, type PrivacyInput, type PrivacySettings, type TestResult, type ToggleKey } from "./api";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import { Switch } from "../../components/ui/switch";
import { Label } from "../../components/ui/label";
import { CheckboxInput } from "../../components/ui/checkbox";

interface ToggleDef {
  key: ToggleKey;
  title: string;
  /** Short name for the "what is on" chips of a folded group. */
  short: string;
  hint: string;
  token?: string;
}

const TOGGLES: ToggleDef[] = [
  { key: "scrubEmails", title: "Correos electrónicos", short: "Correos", hint: "nombre@dominio.com, también codificados en URLs (%40).", token: "[email]" },
  {
    key: "scrubCards",
    title: "Números de tarjeta",
    short: "Tarjetas",
    hint: "13 a 19 dígitos, con o sin espacios o guiones, que pasan la verificación de Luhn. Así no se confunden con ids de pedido.",
    token: "[tarjeta]",
  },
  {
    key: "scrubPhones",
    title: "Teléfonos de Perú",
    short: "Teléfonos",
    hint: "Celulares 9xx xxx xxx (con o sin +51) y cualquier número con +51.",
    token: "[telefono]",
  },
  { key: "scrubRuc", title: "RUC", short: "RUC", hint: "11 dígitos que empiezan con 10, 15, 17 o 20.", token: "[ruc]" },
  {
    key: "scrubDni",
    title: "DNI (8 dígitos)",
    short: "DNI",
    hint: "Desactivado por defecto: cualquier número de 8 dígitos coincide, como ids de pedido o fechas (20261019). Actívalo sólo si tus eventos no llevan números así.",
    token: "[dni]",
  },
  {
    key: "scrubIpAddresses",
    title: "No guardar direcciones IP",
    short: "IP",
    hint: "Descarta la IP de quien envía el evento, user.ip_address y REMOTE_ADDR, y reemplaza las IPs que aparezcan en textos.",
    token: "[ip]",
  },
  {
    key: "scrubUserFields",
    title: "Datos del usuario",
    short: "Usuario",
    hint: "Quita user.email, user.username, user.name y user.geo. Se conserva user.id para contar usuarios afectados y poder borrarlos.",
  },
  {
    key: "scrubDenylist",
    title: "Claves bloqueadas",
    short: "Claves",
    hint: "Reemplaza el valor completo de estas claves en cualquier nivel del evento (sin distinguir mayúsculas), también dentro de JSON y query strings.",
    token: "[filtrado]",
  },
];
const TOGGLE_BY_KEY = Object.fromEntries(TOGGLES.map((t) => [t.key, t])) as Record<ToggleKey, ToggleDef>;

/** A6: the long list of built-in rules, folded into a few groups that say at a glance what is on. */
const GROUPS: { id: string; title: string; icon: IconName; keys: ToggleKey[] }[] = [
  { id: "identidad", title: "Identidad y contacto", icon: "user", keys: ["scrubEmails", "scrubPhones", "scrubDni", "scrubRuc", "scrubUserFields"] },
  { id: "pagos-red", title: "Pagos y red", icon: "globe", keys: ["scrubCards", "scrubIpAddresses"] },
];

type Toggles = Record<ToggleKey, boolean>;
/** `uid` is a stable React key for rules that have no server id yet. */
type DraftRule = CustomRule & { uid: number };

interface Form {
  toggles: Toggles;
  denylist: string;
  rules: DraftRule[];
}

let nextUid = 0;

const toForm = (s: PrivacySettings): Form => ({
  toggles: Object.fromEntries(TOGGLES.map((t) => [t.key, s[t.key]])) as Toggles,
  denylist: s.denylist.join("\n"),
  rules: s.customRules.map((r) => ({ ...r, uid: ++nextUid })),
});

const toInput = (f: Form): PrivacyInput => ({
  ...f.toggles,
  denylist: f.denylist
    .split("\n")
    .map((k) => k.trim())
    .filter(Boolean),
  customRules: f.rules.map(({ id, name, pattern, replacement, enabled }) => ({ id: id || undefined, name, pattern, replacement, enabled })),
});

// ---------------------------------------------------------------- form state (lifted to the page)

export interface RulesFormApi {
  form: Form | null;
  setForm: (update: (f: Form) => Form) => void;
  input: PrivacyInput | null;
  dirty: boolean;
  saving: boolean;
  error: string | null;
  save: () => Promise<void>;
  discard: () => void;
}

/**
 * A6: the rules draft lives on the page, not in the tab: Privacidad's sections are tabs that unmount, and switching
 * to "Retención" must not silently drop unsaved rules. The page feeds `dirty` to its one `useUnsavedChanges` and
 * shows one SaveBar on every tab.
 */
export function useRulesForm(settings: PrivacySettings | undefined, onSaved: (s: PrivacySettings) => void): RulesFormApi {
  const { org } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const [form, setFormState] = useState<Form | null>(() => (settings ? toForm(settings) : null));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Only the rules part of the settings resets the draft (saving the retention must not discard it).
  const savedKey = settings ? JSON.stringify(toInput(toForm(settings))) : "";
  useEffect(() => {
    setFormState(settings ? toForm(settings) : null);
    setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [savedKey]);

  const input = useMemo(() => (form ? toInput(form) : null), [form]);
  const dirty = !!settings?.canEdit && !!input && JSON.stringify(input) !== savedKey;
  const setForm = useCallback((update: (f: Form) => Form) => setFormState((f) => (f ? update(f) : f)), []);

  const save = async () => {
    if (!input) return;
    setSaving(true);
    setError(null);
    try {
      onSaved(await privacyApi.save(org.slug, project.slug, input));
      toast.success("Reglas de privacidad guardadas");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };
  const discard = () => {
    if (settings) setFormState(toForm(settings));
    setError(null);
  };
  return { form, setForm, input, dirty, saving, error, save, discard };
}

/** The page-level "Reglas sin guardar · Descartar · Guardar" bar (⌘/Ctrl+S). */
export function RulesSaveBar({ rules }: { rules: RulesFormApi }) {
  return (
    <SaveBar
      dirty={rules.dirty}
      onSave={() => void rules.save()}
      onDiscard={rules.discard}
      busy={rules.saving}
      error={rules.error}
      message="Reglas de limpieza sin guardar · la prueba ya las usa"
      saveLabel="Guardar reglas"
    />
  );
}

// ---------------------------------------------------------------- card

function OnCount({ on, total }: { on: number; total: number }) {
  return (
    <span className={`pv-oncount${on === 0 ? " is-none" : on === total ? " is-all" : ""}`}>
      {on === total ? "Todas activas" : on === 0 ? "Ninguna activa" : `${on} de ${total} activas`}
    </span>
  );
}

export function RulesCard({ settings, rules }: { settings: PrivacySettings; rules: RulesFormApi }) {
  const toast = useToast();
  const { form, setForm, input, dirty } = rules;
  const canEdit = settings.canEdit;
  if (!form) return null;

  const setToggle = (key: ToggleKey, value: boolean) => setForm((f) => ({ ...f, toggles: { ...f.toggles, [key]: value } }));
  const setRule = (index: number, patch: Partial<CustomRule>) =>
    setForm((f) => ({ ...f, rules: f.rules.map((r, i) => (i === index ? { ...r, ...patch } : r)) }));
  const addRule = () =>
    setForm((f) => ({
      ...f,
      rules: [...f.rules, { id: "", name: `Regla ${f.rules.length + 1}`, pattern: "", replacement: "[filtrado]", enabled: true, uid: ++nextUid }],
    }));
  // P1: removing a rule is a draft edit: one click, with Deshacer (it only takes effect on Guardar).
  const removeRule = (index: number) => {
    const removed = form.rules[index];
    setForm((f) => ({ ...f, rules: f.rules.filter((r) => r.uid !== removed.uid) }));
    toast.info(`Regla «${removed.name || "sin nombre"}» quitada. Se aplica al guardar.`, {
      action: {
        label: "Deshacer",
        onClick: () =>
          setForm((f) => {
            if (f.rules.some((r) => r.uid === removed.uid)) return f;
            const next = [...f.rules];
            next.splice(Math.min(index, next.length), 0, removed);
            return { ...f, rules: next };
          }),
      },
    });
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (dirty) void rules.save();
  };

  const denyCount = input?.denylist?.length ?? 0;
  const customOn = form.rules.filter((r) => r.enabled).length;

  const toggleRow = (t: ToggleDef) => (
    <label key={t.key} className="check-row" htmlFor={`pv-${t.key}`}>
      <CheckboxInput id={`pv-${t.key}`} checked={form.toggles[t.key]} onChange={(e) => setToggle(t.key, e.target.checked)} />
      <span>
        <span className="check-row-title">
          {t.title}
          {t.token && <code className="pv-token">{t.token}</code>}
        </span>
        <span className="check-row-hint">{t.hint}</span>
      </span>
    </label>
  );

  return (
    <SettingsCard
      id="reglas"
      title="Limpieza de datos personales"
      description="Se aplica en el servidor a cada evento antes de guardarlo. Los valores detectados se reemplazan; los campos de agrupación (tipo de excepción, archivo, función, línea, release, entorno, fingerprint) no se tocan."
    >
      {/* A6: the sandbox comes first. Seeing a real string get masked explains the rules better than any hint. */}
      <Sandbox draft={dirty && input ? input : undefined} maxLength={settings.limits.maxTestText} tokens={tokensOf(form)} />

      <form id="pv-rules-form" onSubmit={submit} className="pv-form">
        {/* Not one disabled fieldset around everything: read-only viewers must still be able to unfold the groups. */}
        <div className="pv-groups" role="group" aria-labelledby="pv-groups-label">
          <span id="pv-groups-label" className="field-label">
            Reglas
          </span>
          {GROUPS.map((g) => {
            const on = g.keys.filter((k) => form.toggles[k]);
            return (
              <Disclosure
                key={g.id}
                icon={g.icon}
                title={g.title}
                hint={
                  <span className="pv-group-sum">
                    <OnCount on={on.length} total={g.keys.length} />
                    <span className="pv-group-chips" aria-hidden="true">
                      {g.keys.map((k) => (
                        <span key={k} className={`pv-mini${form.toggles[k] ? " is-on" : ""}`}>
                          {TOGGLE_BY_KEY[k].short}
                        </span>
                      ))}
                    </span>
                  </span>
                }
              >
                <fieldset className="check-group" disabled={!canEdit}>
                  <legend className="sr-only">{g.title}</legend>
                  {g.keys.map((k) => toggleRow(TOGGLE_BY_KEY[k]))}
                </fieldset>
              </Disclosure>
            );
          })}

          <Disclosure
            icon="key"
            title="Claves bloqueadas"
            hint={
              <span className={`pv-oncount${form.toggles.scrubDenylist ? " is-all" : " is-none"}`}>
                {form.toggles.scrubDenylist ? `${denyCount} ${denyCount === 1 ? "clave" : "claves"}` : "Desactivadas"}
              </span>
            }
          >
            <fieldset className="check-group" disabled={!canEdit}>
              <legend className="sr-only">Claves bloqueadas</legend>
              {toggleRow(TOGGLE_BY_KEY.scrubDenylist)}
            </fieldset>
            <fieldset className="check-group" disabled={!canEdit || !form.toggles.scrubDenylist}>
              <Field
                label="Claves"
                htmlFor="pv-denylist"
                hint={
                  <>
                    Una por línea, hasta {settings.limits.maxDenylist}. Por defecto bloquea prompts y respuestas de LLM (<code>messages</code>,{" "}
                    <code>gen_ai.request.messages</code>…).{" "}
                    {canEdit && (
                      <button
                        type="button"
                        className="pv-link"
                        onClick={() => setForm((f) => ({ ...f, denylist: settings.defaultDenylist.join("\n") }))}
                      >
                        Restaurar la lista por defecto
                      </button>
                    )}
                  </>
                }
              >
                <Textarea
                  id="pv-denylist"
                  rows={6}
                  value={form.denylist}
                  onChange={(e) => setForm((f) => ({ ...f, denylist: e.target.value }))}
                  spellCheck={false}
                />
              </Field>
            </fieldset>
          </Disclosure>

          <Disclosure
            icon="code"
            title="Reglas personalizadas"
            hint={
              <span className={`pv-oncount${form.rules.length === 0 ? " is-none" : ""}`}>
                {form.rules.length === 0
                  ? "Ninguna"
                  : `${form.rules.length} ${form.rules.length === 1 ? "regla" : "reglas"}${customOn < form.rules.length ? ` · ${customOn} activas` : ""}`}
              </span>
            }
          >
            <fieldset className="check-group" disabled={!canEdit}>
              <legend className="sr-only">Reglas personalizadas</legend>
              <p className="field-hint">
                Expresiones regulares (sintaxis de Python) que se reemplazan por el texto que elijas. Se validan al guardar: si una regla
                tardara demasiado con un evento, el evento se descarta en lugar de guardarse sin limpiar. Pruébalas arriba antes de guardar.
              </p>
              {form.rules.length === 0 && <p className="muted small">Sin reglas personalizadas.</p>}
              <ul className="pv-rules">
                {form.rules.map((rule, i) => (
                  <li key={rule.uid} className={`pv-rule${rule.enabled ? "" : " is-off"}`}>
                    <div className="pv-rule-grid">
                      <Field label="Nombre" htmlFor={`pv-rule-name-${i}`}>
                        <Input
                          id={`pv-rule-name-${i}`}
                          className="h-8 px-2 text-[13px]"
                          value={rule.name}
                          maxLength={64}
                          onChange={(e) => setRule(i, { name: e.target.value })}
                        />
                      </Field>
                      <Field label="Patrón" htmlFor={`pv-rule-pattern-${i}`}>
                        <Input
                          id={`pv-rule-pattern-${i}`}
                          className="h-8 px-2 font-mono text-[13px]"
                          value={rule.pattern}
                          maxLength={settings.limits.maxPatternLength}
                          placeholder="ORD-\d{6}"
                          spellCheck={false}
                          onChange={(e) => setRule(i, { pattern: e.target.value })}
                        />
                      </Field>
                      <Field label="Reemplazo" htmlFor={`pv-rule-repl-${i}`}>
                        <Input
                          id={`pv-rule-repl-${i}`}
                          className="h-8 px-2 font-mono text-[13px]"
                          value={rule.replacement}
                          maxLength={64}
                          onChange={(e) => setRule(i, { replacement: e.target.value })}
                        />
                      </Field>
                    </div>
                    <div className="pv-rule-actions">
                      <div className="flex items-center gap-2">
                        <Switch id={`pv-rule-on-${i}`} checked={rule.enabled} onCheckedChange={(v) => setRule(i, { enabled: v })} />
                        <Label htmlFor={`pv-rule-on-${i}`}>{rule.enabled ? "Activa" : "Inactiva"}</Label>
                      </div>
                      {canEdit && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="text-destructive hover:bg-danger-soft hover:text-destructive"
                          onClick={() => removeRule(i)}
                          aria-label={`Eliminar la regla ${rule.name}`}
                        >
                          <Icon name="trash" size={15} /> Eliminar
                        </Button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
              {canEdit && form.rules.length < settings.limits.maxCustomRules && (
                <div>
                  <Button type="button" variant="outline" size="sm" onClick={addRule}>
                    <Icon name="plus" size={15} /> Agregar regla
                  </Button>
                </div>
              )}
            </fieldset>
          </Disclosure>
        </div>
      </form>
    </SettingsCard>
  );
}

// ---------------------------------------------------------------- live sandbox

/** Replacement tokens the current form can produce, to highlight them in the sandbox output. */
function tokensOf(form: Form): string[] {
  const builtin = TOGGLES.filter((t) => t.token && form.toggles[t.key]).map((t) => t.token!);
  const custom = form.rules.filter((r) => r.enabled && r.replacement).map((r) => r.replacement);
  return [...new Set([...builtin, ...custom])].sort((a, b) => b.length - a.length);
}

/** Splits `text` into plain parts and `tokens` (masked values) so they can be highlighted. */
function highlight(text: string, tokens: string[]): ReactNode[] {
  if (!tokens.length) return [text];
  const re = new RegExp(`(${tokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "g");
  return text.split(re).map((part, i) =>
    i % 2 === 1 ? (
      <mark key={i} className="pv-masked">
        {part}
      </mark>
    ) : (
      part
    ),
  );
}

const SAMPLE =
  'Pedido ORD-123456 de ana.perez@gmail.com (cel. 987 654 321, RUC 20123456789) pagó con 4111 1111 1111 1111 desde 200.48.1.2 {"messages": [{"role": "user", "content": "hola"}]}';

/**
 * A6: "Probar" as a live sandbox. Type (or paste an event) on the left and see, as you type, what Warden would
 * store. It uses the unsaved rules of the form, so you can try a pattern before saving it. Nothing is stored.
 */
function Sandbox({ draft, maxLength, tokens }: { draft: PrivacyInput | undefined; maxLength: number; tokens: string[] }) {
  const { org } = useOrg();
  const { project } = useProject();
  const [text, setText] = useState(SAMPLE);
  const [result, setResult] = useState<TestResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const draftKey = JSON.stringify(draft ?? null);
  const debouncedText = useDebounced(text, 450);
  const debouncedDraft = useDebounced(draftKey, 450);
  const seq = useRef(0);

  useEffect(() => {
    if (!debouncedText.trim()) {
      setResult(null);
      setBusy(false);
      return;
    }
    const n = ++seq.current;
    setBusy(true);
    setError(null);
    const d = JSON.parse(debouncedDraft) as PrivacyInput | null;
    privacyApi
      .test(org.slug, project.slug, debouncedText, d ?? undefined)
      .then((r) => {
        if (n === seq.current) setResult(r);
      })
      .catch((err) => {
        if (n !== seq.current) return;
        setResult(null);
        setError(errorMessage(err));
      })
      .finally(() => {
        if (n === seq.current) setBusy(false);
      });
  }, [debouncedText, debouncedDraft, org.slug, project.slug]);

  return (
    <section className="pv-sandbox" aria-labelledby="pv-sandbox-title">
      <div className="pv-sandbox-head">
        <h3 id="pv-sandbox-title" className="sub-title">
          <Icon name="eye" size={15} /> Prueba tus reglas
        </h3>
        <span className="pv-sandbox-status muted small" aria-live="polite">
          {busy ? (
            <>
              <Spinner size={12} /> Aplicando…
            </>
          ) : draft ? (
            "Con tus cambios sin guardar"
          ) : (
            "Con las reglas guardadas"
          )}
        </span>
      </div>
      <div className="pv-sandbox-grid">
        <div className="pv-sandbox-col">
          <label htmlFor="pv-sandbox-in" className="pv-sandbox-label">
            Lo que envía tu app
          </label>
          <Textarea
            id="pv-sandbox-in"
            className="pv-sandbox-in min-h-[132px] font-mono text-[12.5px] leading-relaxed"
            rows={5}
            value={text}
            maxLength={maxLength}
            onChange={(e) => setText(e.target.value)}
            spellCheck={false}
          />
          {text !== SAMPLE && (
            <button type="button" className="pv-link small" onClick={() => setText(SAMPLE)}>
              Restaurar el ejemplo
            </button>
          )}
        </div>
        <div className="pv-sandbox-col">
          <span className="pv-sandbox-label" id="pv-sandbox-out-label">
            Lo que guarda Warden
          </span>
          <pre className={`pv-sandbox-out${busy ? " is-busy" : ""}`} tabIndex={0} aria-labelledby="pv-sandbox-out-label">
            <code>{result ? highlight(result.result, tokens) : text.trim() ? "…" : ""}</code>
          </pre>
          {error ? (
            <p className="form-error" role="alert">
              {error}
            </p>
          ) : result && result.total === 0 ? (
            <p className="muted small">No se detectaron datos personales en este texto.</p>
          ) : result ? (
            <ul className="pv-chips" aria-label="Valores reemplazados">
              {result.matches.map((m) => (
                <li key={m.rule}>
                  {m.label} <strong>{m.count}</strong>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      </div>
    </section>
  );
}
