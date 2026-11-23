import { pickableMembers } from "../access/people";
import { useEffect, useId, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, errorMessage, isAdmin, type Member } from "../../api";
import { PageHeader } from "../../layout/AppShell";
import { useOrg, useProject } from "../../session";
import { ErrorState, Field, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useConfirm, useToast } from "../../components/feedback";
import { CreateBar, FormWithSummary, LiveSummary, SaveBar, useUnsavedChanges } from "../../components/forms";
import { LoadSwap } from "../../components/motion";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { alertingApi, type AlertRule, type AlertRuleInput, type Condition, type ConditionType, type FilterType, type RuleFilter } from "./api";
import { ActionsEditor, actionProblems } from "./ActionsEditor";
import { AGE_UNITS, CONDITIONS, FILTERS, FREQUENCIES, INTERVALS, LEVELS, TAG_MATCHES, defaultCondition, defaultFilter } from "./labels";
import { RuleSentence } from "./Summary";
import "./alerting.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { Switch } from "../../components/ui/switch";
import { Label } from "../../components/ui/label";

const EMPTY: AlertRuleInput = {
  name: "",
  enabled: true,
  match: "any",
  filterMatch: "all",
  conditions: [{ type: "first_seen" }],
  filters: [],
  actions: [{ type: "email", target: "all_members" }],
  frequency: 30,
};

const toInput = (r: AlertRule): AlertRuleInput => ({
  name: r.name,
  enabled: r.enabled,
  match: r.match,
  filterMatch: r.filterMatch,
  conditions: r.conditions,
  filters: r.filters,
  actions: r.actions,
  frequency: r.frequency,
});

export function RuleEditorPage() {
  const { ruleId } = useParams();
  const { org } = useOrg();
  const { project } = useProject();
  const isNew = !ruleId || ruleId === "new";
  const state = useAsync(
    () => (isNew ? Promise.resolve(null) : alertingApi.rule(org.slug, project.slug, ruleId!)),
    [org.slug, project.slug, ruleId],
  );
  const members = useAsync(() => api.members(org.slug), [org.slug]);
  useDocumentTitle(isNew ? "Nueva regla de alerta" : state.data ? `Regla · ${state.data.name}` : "Regla de alerta");
  const base = `/${org.slug}/${project.slug}/alerts`;

  return (
    <div className="page alerting al-editor-page">
      <PageHeader
        title={isNew ? "Nueva regla de alerta" : state.data?.name ?? "Regla de alerta"}
        description="Una regla se lee como una frase: cuando pasa algo, si el evento cumple los filtros, entonces avisamos."
        crumbs={[
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Alertas", to: base },
          { label: isNew ? "Nueva regla" : "Regla" },
        ]}
      />
      {state.error ? (
        <ErrorState message={state.error} onRetry={state.reload} />
      ) : (
        <LoadSwap loading={state.loading} skeleton={<LoadingBlock rows={8} label="Cargando la regla…" />}>
          <RuleForm key={ruleId ?? "new"} rule={state.data ?? null} members={pickableMembers(members.data)} />
        </LoadSwap>
      )}
    </div>
  );
}

/** One numbered step of the Cuando → Si → Entonces flow. The connector under it lights when this step and the ones before are done. */
function FlowStep({
  n,
  title,
  done,
  lit,
  disabled,
  children,
}: {
  n: number;
  title: string;
  done: boolean;
  lit: boolean;
  disabled: boolean;
  children: ReactNode;
}) {
  return (
    <li className={`al-flow-step${done ? " is-done" : ""}${lit ? " is-lit" : ""}`}>
      <span className="al-flow-node" aria-hidden="true">
        <span className="al-flow-n">{n}</span>
        <Icon name="check" size={14} className="al-flow-check" />
      </span>
      <fieldset className="panel al-panel" disabled={disabled}>
        <legend className="panel-title">
          {title}
          <span className="sr-only">{done ? " (completo)" : " (incompleto)"}</span>
        </legend>
        {children}
      </fieldset>
    </li>
  );
}

function RuleForm({ rule, members }: { rule: AlertRule | null; members: Member[] }) {
  const { org, role } = useOrg();
  const { project } = useProject();
  const admin = isAdmin(role);
  const navigate = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const formId = useId();
  const [form, setForm] = useState<AlertRuleInput>(rule ? toInput(rule) : EMPTY);
  const [saved, setSaved] = useState<AlertRuleInput>(rule ? toInput(rule) : EMPTY);
  const [busy, setBusy] = useState<"save" | "test" | "delete" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [nameTouched, setNameTouched] = useState(false);
  const [tried, setTried] = useState(false);
  const environments = useAsync(() => api.environments(org.slug, project.slug), [org.slug, project.slug]);
  const base = `/${org.slug}/${project.slug}/alerts`;
  const dirty = JSON.stringify(form) !== JSON.stringify(saved);
  const { release } = useUnsavedChanges(admin && dirty, { what: rule ? `«${rule.name}»` : "la nueva regla" });

  useEffect(() => {
    if (rule) {
      setForm(toInput(rule));
      setSaved(toInput(rule));
    }
  }, [rule]);

  const set = <K extends keyof AlertRuleInput>(k: K, v: AlertRuleInput[K]) => setForm((f) => ({ ...f, [k]: v }));

  const { problems, whenDone, ifDone, thenDone } = useMemo(() => {
    const filterProblems: string[] = [];
    form.filters.forEach((f, i) => {
      if (f.type === "tag" && !f.key.trim()) filterProblems.push(`Filtro ${i + 1}: indica la clave del tag.`);
      if (f.type === "tag" && f.match !== "is_set" && f.match !== "not_set" && !f.value.trim()) filterProblems.push(`Filtro ${i + 1}: indica el valor del tag.`);
      if ((f.type === "environment" || f.type === "release") && !f.value.trim()) filterProblems.push(`Filtro ${i + 1}: completa el valor.`);
    });
    const actionIssues = [...(form.actions.length ? [] : ["Agrega al menos una acción."]), ...actionProblems(form.actions)];
    const out: string[] = [];
    if (!form.name.trim()) out.push("Ponle un nombre a la regla.");
    if (!form.conditions.length) out.push("Agrega al menos una condición.");
    return {
      problems: [...out, ...filterProblems, ...actionIssues],
      whenDone: form.conditions.length > 0,
      ifDone: filterProblems.length === 0,
      thenDone: actionIssues.length === 0,
    };
  }, [form]);

  const nameError = (nameTouched || tried) && !form.name.trim() ? "Ponle un nombre: así la reconocerás en el historial y en los avisos." : null;
  const showProblems = admin && problems.length > 0 && (tried || dirty);

  const save = async (e?: FormEvent) => {
    e?.preventDefault();
    setTried(true);
    if (problems.length) {
      if (!form.name.trim()) document.getElementById("r-name")?.focus();
      return;
    }
    setBusy("save");
    setError(null);
    try {
      const body = { ...form, name: form.name.trim() };
      const result = rule
        ? await alertingApi.saveRule(org.slug, project.slug, rule.id, body)
        : await alertingApi.createRule(org.slug, project.slug, body);
      toast.success(rule ? "Regla guardada" : "Regla creada. Ya vigila los eventos nuevos.");
      setSaved(toInput(result));
      setForm(toInput(result));
      setTried(false);
      if (!rule) {
        release();
        navigate(`${base}/rules/${result.id}`, { replace: true });
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const test = async () => {
    if (!rule) return;
    setBusy("test");
    try {
      await alertingApi.testRule(org.slug, project.slug, rule.id);
      toast.success("Prueba en cola. Debería llegar en unos segundos.");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const remove = async () => {
    if (!rule) return;
    const ok = await confirm({
      title: `¿Eliminar la regla «${rule.name}»?`,
      body: "Dejará de enviar alertas y se borrará su historial. Si sólo quieres pausarla, desactívala.",
      confirmLabel: "Eliminar regla",
      danger: true,
    });
    if (!ok) return;
    setBusy("delete");
    try {
      await alertingApi.deleteRule(org.slug, project.slug, rule.id);
      toast.success("Regla eliminada");
      release();
      navigate(base, { replace: true });
    } catch (err) {
      toast.error(errorMessage(err));
      setBusy(null);
    }
  };

  const discard = () => {
    setForm(saved);
    setTried(false);
    setNameTouched(false);
    setError(null);
  };

  const summary = (
    <LiveSummary
      title={rule ? "Así funciona" : "Así funcionará"}
      footer={
        <div className="al-summary-foot">
          {showProblems && (
            <ul className="al-problems" aria-label="Falta completar">
              {problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          )}
          {admin && !rule && !problems.length && (
            <p className="al-ready">
              <Icon name="check" size={14} /> Lista para crear.
            </p>
          )}
          {admin && !rule && error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
          {admin && !rule && (
            <div className="al-summary-actions create-actions-wide">
              <Button type="submit" form={formId} disabled={busy !== null}>
                {busy === "save" && <Spinner size={14} />} Crear regla
              </Button>
              <Link to={base} className={buttonVariants({ variant: "ghost" })}>
                Cancelar
              </Link>
            </div>
          )}
          {rule && (
            <div className="al-summary-actions">
              {admin && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={test}
                  disabled={busy !== null || dirty || !rule.actions.length}
                  title={dirty ? "Guarda los cambios antes de probar" : "Envía una notificación de prueba a las acciones de la regla"}
                >
                  {busy === "test" ? <Spinner size={14} /> : <Icon name="send" size={14} />} Enviar prueba
                </Button>
              )}
              <Link to={`${base}?tab=historial&rule=${rule.id}`} className={buttonVariants({ variant: "ghost", size: "sm" })}>
                <Icon name="history" size={14} /> Historial
              </Link>
            </div>
          )}
          {rule && (
            <p className="muted small al-summary-meta">
              {rule.lastFired ? (
                <>
                  Último aviso <RelTime value={rule.lastFired} />
                </>
              ) : (
                "Aún no se ha disparado."
              )}
              {rule.createdBy && <> · creada por {rule.createdBy.name || rule.createdBy.email}</>}
            </p>
          )}
        </div>
      }
    >
      <RuleSentence form={form} members={members} />
    </LiveSummary>
  );

  return (
    <FormWithSummary summary={summary}>
      <form id={formId} onSubmit={save} className="al-form" noValidate>
        {!admin && (
          <p className="callout callout-sm">
            <Icon name="shield" size={14} /> Tienes acceso de lectura. Sólo administradores y propietarios pueden editar reglas.
          </p>
        )}

        <fieldset className="panel al-panel" disabled={!admin}>
          <legend className="panel-title">General</legend>
          <div className="al-general">
            <Field label="Nombre" htmlFor="r-name">
              <Input
                id="r-name"
                value={form.name}
                maxLength={200}
                onChange={(e) => set("name", e.target.value)}
                onBlur={() => setNameTouched(true)}
                placeholder="p. ej. Errores nuevos en producción"
                aria-invalid={nameError ? true : undefined}
                aria-describedby={nameError ? "r-name-err" : undefined}
                autoFocus={!rule && admin}
              />
              {nameError && (
                <p className="field-error" id="r-name-err">
                  <Icon name="alert" size={14} /> {nameError}
                </p>
              )}
            </Field>
            <div className="al-switch flex items-center gap-2">
              <Switch id="r-enabled" checked={form.enabled} onCheckedChange={(v) => set("enabled", v)} />
              <Label htmlFor="r-enabled">{form.enabled ? "Activa" : "Desactivada"}</Label>
            </div>
          </div>
        </fieldset>

        <ol className="al-flow" aria-label="Pasos de la regla">
          <FlowStep n={1} title="Cuando" done={whenDone} lit={whenDone} disabled={!admin}>
            <div className="al-sentence">
              Se cumple
              <NativeSelect size="sm" className="al-auto" value={form.match} onChange={(e) => set("match", e.target.value as "all" | "any")} aria-label="Modo de las condiciones">
                <option value="any">cualquiera</option>
                <option value="all">todas</option>
              </NativeSelect>
              de estas condiciones:
            </div>
            <ConditionsBuilder conditions={form.conditions} onChange={(c) => set("conditions", c)} disabled={!admin} />
          </FlowStep>

          <FlowStep n={2} title="Si" done={ifDone} lit={whenDone && ifDone} disabled={!admin}>
            <div className="al-sentence">
              El evento cumple
              <NativeSelect
                size="sm"
                className="al-auto"
                value={form.filterMatch}
                onChange={(e) => set("filterMatch", e.target.value as "all" | "any")}
                aria-label="Modo de los filtros"
              >
                <option value="all">todos</option>
                <option value="any">cualquiera</option>
              </NativeSelect>
              de estos filtros{form.filters.length === 0 && <span className="muted"> (opcional: sin filtros aplica a todos los eventos)</span>}:
            </div>
            <FiltersBuilder filters={form.filters} onChange={(f) => set("filters", f)} disabled={!admin} environments={environments.data ?? []} />
          </FlowStep>

          <FlowStep n={3} title="Entonces" done={thenDone} lit={whenDone && ifDone && thenDone} disabled={!admin}>
            <ActionsEditor actions={form.actions} onChange={(a) => set("actions", a)} members={members} disabled={!admin} />
            <div className="al-row al-frequency">
              <label htmlFor="r-frequency" className="al-inline-label">
                No volver a avisar del mismo issue durante
              </label>
              <NativeSelect id="r-frequency" size="sm" className="al-auto" value={form.frequency} onChange={(e) => set("frequency", Number(e.target.value))}>
                {FREQUENCIES.some((f) => f.id === form.frequency) ? null : <option value={form.frequency}>{form.frequency} minutos</option>}
                {FREQUENCIES.map((f) => (
                  <option key={f.id} value={f.id}>
                    {f.label}
                  </option>
                ))}
              </NativeSelect>
            </div>
          </FlowStep>
        </ol>

        {admin && rule && (
          <section className="al-danger" aria-labelledby="r-danger">
            <div>
              <h2 id="r-danger" className="al-danger-title">
                Eliminar la regla
              </h2>
              <p className="muted small">Borra la regla y su historial. Para pausarla sin perder nada, desactívala arriba.</p>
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

        {admin && rule && (
          <SaveBar
            dirty={dirty}
            formId={formId}
            onDiscard={discard}
            busy={busy === "save"}
            canSave={problems.length === 0 && busy === null}
            error={error}
            message={problems.length ? `Falta: ${problems[0]}` : "Cambios sin guardar en la regla"}
            saveLabel="Guardar regla"
          />
        )}

        {admin && !rule && (
          <CreateBar
            formId={formId}
            label="Crear regla"
            busy={busy === "save"}
            canSubmit={busy === null}
            ready={problems.length === 0}
            message={problems.length ? `Falta: ${problems[0]}` : "Lista para crear"}
            error={error}
            cancelTo={base}
          />
        )}
      </form>
    </FormWithSummary>
  );
}

function ConditionsBuilder({ conditions, onChange, disabled }: { conditions: Condition[]; onChange: (c: Condition[]) => void; disabled: boolean }) {
  const used = new Set(conditions.map((c) => c.type));
  const available = CONDITIONS.filter((c) => !used.has(c.id) || c.id === "event_frequency" || c.id === "event_unique_users");
  const [adding, setAdding] = useState<ConditionType>(available[0]?.id ?? "event_frequency");
  const update = (i: number, c: Condition) => onChange(conditions.map((x, j) => (j === i ? c : x)));
  const addType = available.some((a) => a.id === adding) ? adding : available[0]?.id;

  return (
    <div className="al-builder">
      {conditions.map((c, i) => (
        <div key={i} className="al-item al-item-row">
          <div className="al-grow">
            <strong className="al-item-title">{CONDITIONS.find((x) => x.id === c.type)?.label}</strong>
            {(c.type === "event_frequency" || c.type === "event_unique_users") && (
              <div className="al-sentence al-sentence-sm">
                más de
                <Input
                  className="h-8 px-2 text-[13px] al-num"
                  type="number"
                  min={0}
                  step={1}
                  value={c.value}
                  aria-label="Umbral"
                  onChange={(e) => update(i, { ...c, value: Math.max(0, Math.floor(Number(e.target.value) || 0)) })}
                />
                {c.type === "event_frequency" ? "eventos" : "usuarios"} en
                <NativeSelect size="sm" className="al-auto" value={c.interval} aria-label="Intervalo" onChange={(e) => update(i, { ...c, interval: e.target.value as typeof c.interval })}>
                  {INTERVALS.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.label}
                    </option>
                  ))}
                </NativeSelect>
              </div>
            )}
            {c.type !== "event_frequency" && c.type !== "event_unique_users" && (
              <span className="muted small">{CONDITIONS.find((x) => x.id === c.type)?.hint}</span>
            )}
          </div>
          {!disabled && (
            <Button type="button" variant="ghost" size="icon-xs" onClick={() => onChange(conditions.filter((_, j) => j !== i))} aria-label={`Quitar condición ${i + 1}`}>
              <Icon name="x" size={14} />
            </Button>
          )}
        </div>
      ))}
      {conditions.length === 0 && <p className="muted small al-empty">Agrega al menos una condición.</p>}
      {!disabled && addType && (
        <div className="al-add">
          <NativeSelect size="sm" value={addType} onChange={(e) => setAdding(e.target.value as ConditionType)} aria-label="Tipo de condición">
            {available.map((x) => (
              <option key={x.id} value={x.id}>
                {x.label}
              </option>
            ))}
          </NativeSelect>
          <Button type="button" variant="outline" size="sm" onClick={() => onChange([...conditions, defaultCondition(addType)])}>
            <Icon name="plus" size={14} /> Agregar condición
          </Button>
        </div>
      )}
    </div>
  );
}

function FiltersBuilder({
  filters,
  onChange,
  disabled,
  environments,
}: {
  filters: RuleFilter[];
  onChange: (f: RuleFilter[]) => void;
  disabled: boolean;
  environments: string[];
}) {
  const [adding, setAdding] = useState<FilterType>("environment");
  const update = (i: number, f: RuleFilter) => onChange(filters.map((x, j) => (j === i ? f : x)));
  return (
    <div className="al-builder">
      {filters.map((f, i) => (
        <div key={i} className="al-item al-item-row">
          <div className="al-sentence al-sentence-sm al-grow">
            <strong className="al-item-title">{FILTERS.find((x) => x.id === f.type)?.label}</strong>
            <FilterFields filter={f} onChange={(x) => update(i, x)} environments={environments} index={i} />
          </div>
          {!disabled && (
            <Button type="button" variant="ghost" size="icon-xs" onClick={() => onChange(filters.filter((_, j) => j !== i))} aria-label={`Quitar filtro ${i + 1}`}>
              <Icon name="x" size={14} />
            </Button>
          )}
        </div>
      ))}
      {!disabled && (
        <div className="al-add">
          <NativeSelect size="sm" value={adding} onChange={(e) => setAdding(e.target.value as FilterType)} aria-label="Tipo de filtro">
            {FILTERS.map((x) => (
              <option key={x.id} value={x.id}>
                {x.label}
              </option>
            ))}
          </NativeSelect>
          <Button type="button" variant="outline" size="sm" onClick={() => onChange([...filters, defaultFilter(adding)])}>
            <Icon name="plus" size={14} /> Agregar filtro
          </Button>
        </div>
      )}
    </div>
  );
}

function FilterFields({ filter: f, onChange, environments, index }: { filter: RuleFilter; onChange: (f: RuleFilter) => void; environments: string[]; index: number }) {
  const listId = `envs-${index}`;
  switch (f.type) {
    case "environment":
      return (
        <>
          es
          <Input className="h-8 px-2 text-[13px] al-text" list={listId} value={f.value} aria-label="Entorno" onChange={(e) => onChange({ ...f, value: e.target.value })} />
          <datalist id={listId}>
            {environments.map((env) => (
              <option key={env} value={env} />
            ))}
          </datalist>
        </>
      );
    case "level":
      return (
        <>
          <NativeSelect size="sm" className="al-auto" value={f.match} aria-label="Comparación" onChange={(e) => onChange({ ...f, match: e.target.value as typeof f.match })}>
            <option value="gte">es al menos</option>
            <option value="eq">es</option>
            <option value="lte">es como máximo</option>
          </NativeSelect>
          <NativeSelect size="sm" className="al-auto" value={f.value} aria-label="Nivel" onChange={(e) => onChange({ ...f, value: e.target.value })}>
            {LEVELS.map((l) => (
              <option key={l.id} value={l.id}>
                {l.label}
              </option>
            ))}
          </NativeSelect>
        </>
      );
    case "tag":
      return (
        <>
          <Input className="h-8 px-2 text-[13px] al-text-sm font-mono text-[13px]" value={f.key} placeholder="clave" aria-label="Clave del tag" onChange={(e) => onChange({ ...f, key: e.target.value })} />
          <NativeSelect size="sm" className="al-auto" value={f.match} aria-label="Operador" onChange={(e) => onChange({ ...f, match: e.target.value as typeof f.match })}>
            {TAG_MATCHES.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </NativeSelect>
          {f.match !== "is_set" && f.match !== "not_set" && (
            <Input className="h-8 px-2 text-[13px] al-text font-mono text-[13px]" value={f.value} placeholder="valor" aria-label="Valor del tag" onChange={(e) => onChange({ ...f, value: e.target.value })} />
          )}
        </>
      );
    case "release":
      return (
        <>
          contiene
          <Input className="h-8 px-2 text-[13px] al-text font-mono text-[13px]" value={f.value} placeholder="p. ej. 2.4" aria-label="Release" onChange={(e) => onChange({ ...f, value: e.target.value })} />
        </>
      );
    case "issue_age":
      return (
        <>
          <NativeSelect size="sm" className="al-auto" value={f.comparison} aria-label="Comparación" onChange={(e) => onChange({ ...f, comparison: e.target.value as typeof f.comparison })}>
            <option value="newer">tiene menos de</option>
            <option value="older">tiene más de</option>
          </NativeSelect>
          <Input
            className="h-8 px-2 text-[13px] al-num"
            type="number"
            min={0}
            value={f.value}
            aria-label="Antigüedad"
            onChange={(e) => onChange({ ...f, value: Math.max(0, Math.floor(Number(e.target.value) || 0)) })}
          />
          <NativeSelect size="sm" className="al-auto" value={f.unit} aria-label="Unidad" onChange={(e) => onChange({ ...f, unit: e.target.value as typeof f.unit })}>
            {AGE_UNITS.map((u) => (
              <option key={u.id} value={u.id}>
                {u.label}
              </option>
            ))}
          </NativeSelect>
        </>
      );
    case "issue_category":
      return (
        <>
          es
          <NativeSelect size="sm" className="al-auto" value={f.value} aria-label="Categoría" onChange={(e) => onChange({ ...f, value: e.target.value as typeof f.value })}>
            <option value="error">error (con excepción)</option>
            <option value="message">mensaje</option>
          </NativeSelect>
        </>
      );
  }
}
