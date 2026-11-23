import { PatternTag } from "../access/people";
import { useId, useState } from "react";
import type { Member } from "../../api";
import { Icon } from "../../components/Icon";
import type { Action, ActionType, EmailTarget } from "./api";
import { ACTIONS, actionLabel, defaultAction } from "./labels";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import { NativeSelect } from "../../components/ui/native-select";
import { CheckboxInput } from "../../components/ui/checkbox";

const URL_HINTS: Record<Exclude<ActionType, "email">, { placeholder: string; hint: string }> = {
  slack: { placeholder: "https://hooks.slack.com/services/…", hint: "Incoming webhook de un canal de Slack." },
  teams: {
    placeholder: "https://…webhook.office.com/… o URL de un flujo de Power Automate",
    hint: "Webhook entrante de un canal de Teams (Workflows usa Adaptive Card).",
  },
  discord: { placeholder: "https://discord.com/api/webhooks/…", hint: "Webhook de un canal de Discord." },
  webhook: {
    placeholder: "https://…",
    hint: "Recibe un POST JSON con text, event, project, issue, url y los datos de la alerta.",
  },
};

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function parseEmails(text: string): string[] {
  return text
    .split(/[\s,;]+/)
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);
}

/** Problems that would make the API reject the actions (shown inline before saving). */
export function actionProblems(actions: Action[]): string[] {
  const out: string[] = [];
  actions.forEach((a, i) => {
    const n = `Acción ${i + 1}`;
    if (a.type === "email") {
      if (a.target === "members" && !a.userIds?.length) out.push(`${n}: elige al menos un miembro.`);
      if (a.target === "emails") {
        const emails = a.emails ?? [];
        if (!emails.length) out.push(`${n}: agrega al menos un correo.`);
        const bad = emails.filter((x) => !EMAIL_RE.test(x));
        if (bad.length) out.push(`${n}: correo inválido (${bad.join(", ")}).`);
      }
    } else if (!/^https?:\/\/\S+$/i.test(a.url.trim())) {
      out.push(`${n}: ingresa una URL que empiece con https://.`);
    }
  });
  return out;
}

export function ActionsEditor({
  actions,
  onChange,
  members,
  disabled,
}: {
  actions: Action[];
  onChange: (actions: Action[]) => void;
  members: Member[];
  disabled?: boolean;
}) {
  const [adding, setAdding] = useState<ActionType>("email");
  const addId = useId();
  const update = (i: number, a: Action) => onChange(actions.map((x, j) => (j === i ? a : x)));
  const remove = (i: number) => onChange(actions.filter((_, j) => j !== i));

  return (
    <div className="al-builder">
      {actions.length === 0 && <p className="muted small al-empty">Sin acciones: la alerta sólo quedará registrada en el historial.</p>}
      {actions.map((a, i) => (
        <div key={i} className="al-item">
          <div className="al-item-head">
            <span className="al-chip">{actionLabel(a.type)}</span>
            {!disabled && (
              <Button type="button" variant="ghost" size="icon-xs" onClick={() => remove(i)} aria-label={`Quitar acción ${i + 1}`}>
                <Icon name="x" size={14} />
              </Button>
            )}
          </div>
          {a.type === "email" ? (
            <EmailAction action={a} onChange={(x) => update(i, x)} members={members} disabled={disabled} index={i} />
          ) : (
            <UrlAction action={a} onChange={(x) => update(i, x)} disabled={disabled} index={i} />
          )}
        </div>
      ))}
      {!disabled && (
        <div className="al-add">
          <label htmlFor={addId} className="sr-only">
            Tipo de acción
          </label>
          <NativeSelect id={addId} size="sm" value={adding} onChange={(e) => setAdding(e.target.value as ActionType)}>
            {ACTIONS.map((x) => (
              <option key={x.id} value={x.id}>
                {x.label}
              </option>
            ))}
          </NativeSelect>
          <Button type="button" variant="outline" size="sm" onClick={() => onChange([...actions, defaultAction(adding)])}>
            <Icon name="plus" size={14} /> Agregar acción
          </Button>
        </div>
      )}
    </div>
  );
}

function EmailAction({
  action,
  onChange,
  members,
  disabled,
  index,
}: {
  action: Extract<Action, { type: "email" }>;
  onChange: (a: Action) => void;
  members: Member[];
  disabled?: boolean;
  index: number;
}) {
  const [text, setText] = useState((action.emails ?? []).join("\n"));
  const id = `act-${index}`;
  const setTarget = (target: EmailTarget) => {
    if (target === "all_members") onChange({ type: "email", target });
    else if (target === "members") onChange({ type: "email", target, userIds: action.userIds ?? [] });
    else onChange({ type: "email", target, emails: parseEmails(text) });
  };
  const selected = new Set(action.userIds ?? []);
  return (
    <div className="al-fields">
      <div className="al-row">
        <label htmlFor={`${id}-target`} className="al-inline-label">
          Enviar a
        </label>
        <NativeSelect
          id={`${id}-target`}
          size="sm" className="al-grow"
          value={action.target}
          onChange={(e) => setTarget(e.target.value as EmailTarget)}
          disabled={disabled}
        >
          <option value="all_members">Todos los miembros de la organización</option>
          <option value="members">Miembros específicos</option>
          <option value="emails">Otros correos</option>
        </NativeSelect>
      </div>
      {action.target === "members" && (
        <fieldset className="al-members" disabled={disabled}>
          <legend className="sr-only">Miembros</legend>
          {members.map((m) => (
            <label key={m.userId} className="al-member">
              <CheckboxInput
                checked={selected.has(m.userId)}
                onChange={(e) => {
                  const next = new Set(selected);
                  if (e.target.checked) next.add(m.userId);
                  else next.delete(m.userId);
                  onChange({ ...action, userIds: [...next].sort((x, y) => x - y) });
                }}
              />
              <span className="truncate">{m.name || m.email}</span>
              {m.name && <span className="muted small truncate">{m.email}</span>}
              {m.platformRole && <PatternTag role={m.platformRole} />}
            </label>
          ))}
          {members.length === 0 && <p className="muted small">No se pudieron cargar los miembros.</p>}
        </fieldset>
      )}
      {action.target === "emails" && (
        <>
          <label htmlFor={`${id}-emails`} className="sr-only">
            Correos
          </label>
          <Textarea
            id={`${id}-emails`}
            
            rows={2}
            value={text}
            disabled={disabled}
            placeholder={"guardia@pattern.pe\nequipo-pagos@pattern.pe"}
            onChange={(e) => {
              setText(e.target.value);
              onChange({ ...action, emails: parseEmails(e.target.value) });
            }}
          />
          <p className="field-hint">Un correo por línea o separados por comas.</p>
        </>
      )}
    </div>
  );
}

function UrlAction({
  action,
  onChange,
  disabled,
  index,
}: {
  action: Exclude<Action, { type: "email" }>;
  onChange: (a: Action) => void;
  disabled?: boolean;
  index: number;
}) {
  const hint = URL_HINTS[action.type];
  const id = `act-${index}`;
  return (
    <div className="al-fields">
      <label htmlFor={`${id}-url`} className="sr-only">
        URL del webhook
      </label>
      <Input
        id={`${id}-url`}
        className="h-8 px-2 text-[13px] font-mono text-[13px]"
        type="url"
        value={action.url}
        disabled={disabled}
        placeholder={hint.placeholder}
        onChange={(e) => onChange({ ...action, url: e.target.value } as Action)}
      />
      <div className="al-row">
        <p className="field-hint al-grow">{hint.hint}</p>
        {action.type === "teams" && (
          <>
            <label htmlFor={`${id}-fmt`} className="al-inline-label">
              Formato
            </label>
            <NativeSelect
              id={`${id}-fmt`}
              size="sm" className="al-auto"
              value={action.format}
              disabled={disabled}
              onChange={(e) => onChange({ ...action, format: e.target.value as "adaptive" | "messagecard" })}
            >
              <option value="adaptive">Adaptive Card (Workflows)</option>
              <option value="messagecard">MessageCard (conector O365)</option>
            </NativeSelect>
          </>
        )}
      </div>
    </div>
  );
}
