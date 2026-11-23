// G3: natural-language sentences for the rule / metric-alert editors' LiveSummary.
import { Fragment } from "react";
import type { Member } from "../../api";
import { SummaryTerm } from "../../components/forms";
import type { AlertRuleInput, MetricAlertInput } from "./api";
import { actionPhrase, aggregateUnit, aggregateWhat, conditionPhrase, filterPhrase, formatValue, frequencyLabel, levelLabel, windowLabel } from "./labels";

/** "a, b y c" / "a, b o c", each part its own flashing term. */
function TermList({ items, word = "y" }: { items: string[]; word?: "y" | "o" }) {
  return (
    <>
      {items.map((t, i) => (
        <Fragment key={i}>
          {i > 0 && (i === items.length - 1 ? ` ${word} ` : ", ")}
          <SummaryTerm value={t} muted={t.includes("…")} />
        </Fragment>
      ))}
    </>
  );
}

export function RuleSentence({ form, members }: { form: AlertRuleInput; members: Member[] }) {
  const conds = form.conditions.map(conditionPhrase);
  const filters = form.filters.map(filterPhrase);
  const actions = form.actions.map((a) => actionPhrase(a, members));
  return (
    <>
      <p>
        {actions.length ? (
          <>
            Te avisaremos por <TermList items={actions} />
          </>
        ) : (
          <>
            <SummaryTerm value="Sólo registraremos en el historial" muted />
          </>
        )}{" "}
        cuando {conds.length ? <TermList items={conds} word={form.match === "all" ? "y" : "o"} /> : <SummaryTerm value="… (elige una condición)" muted />}
        {filters.length > 0 && (
          <>
            , siempre que <TermList items={filters} word={form.filterMatch === "all" ? "y" : "o"} />
          </>
        )}
        .
      </p>
      <p className="al-summary-more">
        {form.frequency === 0 ? (
          <>
            Avisaremos <SummaryTerm value="cada vez" /> que ocurra, sin espera.
          </>
        ) : (
          <>
            Después, no repetiremos el aviso del mismo issue durante <SummaryTerm value={frequencyLabel(form.frequency)} />.
          </>
        )}
      </p>
      {!form.enabled && (
        <p className="al-summary-off">
          La regla está <SummaryTerm value="desactivada" />: no enviará avisos hasta que la actives.
        </p>
      )}
    </>
  );
}

export function MetricSentence({
  form,
  critical,
  warning,
  resolve,
  members,
}: {
  form: MetricAlertInput;
  critical: number | null;
  warning: number | null;
  resolve: number | null;
  members: Member[];
}) {
  const above = form.thresholdType === "above";
  const what = aggregateWhat(form.aggregate);
  const scope: string[] = [];
  if (form.query.environment) scope.push(`en ${form.query.environment}`);
  if (form.query.level) scope.push(`de nivel ${levelLabel(form.query.level).toLowerCase()}`);
  if (form.query.unresolvedOnly) scope.push("de issues pendientes");
  if (form.query.agent) scope.push(`del agente ${form.query.agent}`);
  const verb = above ? "superen" : "bajen de";
  const actions = form.actions.map((a) => actionPhrase(a, members));
  const unit = aggregateUnit(form.aggregate);
  const num = (v: number | null) => (v === null ? "…" : formatValue(v));
  return (
    <>
      <p>
        Abriremos un incidente <SummaryTerm value="crítico" /> cuando <SummaryTerm value={what} />
        {scope.length > 0 && (
          <>
            {" "}
            <TermList items={scope} />
          </>
        )}{" "}
        {verb} <SummaryTerm value={num(critical)} muted={critical === null} /> en <SummaryTerm value={windowLabel(form.timeWindow)} />.
      </p>
      {warning !== null && (
        <p className="al-summary-more">
          Antes, pasará a <SummaryTerm value="advertencia" /> al {above ? "superar" : "bajar de"} <SummaryTerm value={num(warning)} /> {unit}.
        </p>
      )}
      <p className="al-summary-more">
        {resolve !== null ? (
          <>
            Se resolverá cuando {above ? "baje de" : "supere"} <SummaryTerm value={num(resolve)} /> {unit}.
          </>
        ) : (
          <>Se resolverá en cuanto deje de cruzar los umbrales.</>
        )}{" "}
        {actions.length ? (
          <>
            Avisaremos de cada cambio por <TermList items={actions} />.
          </>
        ) : (
          <>Sin acciones: sólo quedará el registro del incidente.</>
        )}
      </p>
      {!form.enabled && (
        <p className="al-summary-off">
          La alerta está <SummaryTerm value="desactivada" />: no se evaluará hasta que la actives.
        </p>
      )}
    </>
  );
}
