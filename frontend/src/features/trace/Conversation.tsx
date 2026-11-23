// What was said in one AI step: the instructions, the messages sent to the model, its answer, and for tools their
// arguments and result. Fetched when the step is opened (the trace response does not carry conversations).
// The content went through the project's privacy rules before being stored, so e-mails, cards, etc. show masked.
import { ErrorState, LoadingBlock } from "../../components/ui";
import { Disclosure } from "../../components/Disclosure";
import { useAsync } from "../../lib/hooks";
import { cn } from "../../lib/cn";
import type { StepKind } from "../performance/api";
import { traceApi } from "./api";

const ROLE: Record<string, string> = {
  system: "Instrucciones",
  developer: "Instrucciones",
  user: "Usuario",
  human: "Usuario",
  assistant: "Modelo",
  ai: "Modelo",
  model: "Modelo",
  tool: "Resultado de herramienta",
  function: "Resultado de herramienta",
};

interface Message {
  role: string;
  text: string;
  code: boolean;
}

const pretty = (value: unknown) => (typeof value === "string" ? value : JSON.stringify(value, null, 2));

/** Text of a message `content`: a string, or the parts ({type: "text", text}) some providers use. */
function textOf(content: unknown): { text: string; code: boolean } {
  if (typeof content === "string") return { text: content, code: false };
  if (Array.isArray(content)) {
    const parts = content.map((part) =>
      typeof part === "string" ? part : part && typeof part === "object" && typeof (part as { text?: unknown }).text === "string" ? (part as { text: string }).text : null,
    );
    if (parts.every((p) => p !== null)) return { text: parts.join("\n"), code: false };
  }
  return { text: pretty(content), code: true };
}

/** Messages out of whatever shape the SDK sent: a list of {role, content}, a list of texts, or one text. */
function messages(value: unknown, fallbackRole: string): Message[] {
  if (value == null) return [];
  const list = Array.isArray(value) ? value : [value];
  return list.map((item) => {
    if (item && typeof item === "object" && !Array.isArray(item)) {
      const m = item as { role?: unknown; content?: unknown; text?: unknown };
      if (m.content !== undefined || typeof m.text === "string") {
        return { role: typeof m.role === "string" ? m.role.toLowerCase() : fallbackRole, ...textOf(m.content ?? m.text) };
      }
    }
    return { role: fallbackRole, ...textOf(item) };
  });
}

function Bubble({ label, text, code, tone }: { label: string; text: string; code?: boolean; tone?: "assistant" | "tool" }) {
  return (
    <div className={cn("tz-msg", tone && `is-${tone}`)}>
      <span className="tz-msg-role">{label}</span>
      <pre className={cn("tz-msg-text", code && "is-code")}>{text}</pre>
    </div>
  );
}

export function Conversation({ org, project, traceId, spanId, kind }: { org: string; project: string; traceId: string; spanId: string; kind: StepKind }) {
  const state = useAsync(() => traceApi.aiContent(org, project, traceId, spanId), [org, project, traceId, spanId]);
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={2} />;
  const c = state.data.content;
  const title = kind === "tool" ? "Qué recibió y qué devolvió" : "Qué se dijo";
  if (!c) {
    if (kind === "agent") return null;
    return (
      <div className="tz-conv">
        <h4 className="tz-h">{title}</h4>
        <p className="muted small tz-conv-note">
          {state.data.stored ? (
            <>
              La app no envió el contenido de este paso. Para verlo, activa <code>send_default_pii=True</code> en el SDK.
            </>
          ) : (
            "Este proyecto no guarda conversaciones (se puede activar en Trazabilidad › IA)."
          )}
        </p>
      </div>
    );
  }
  const input = messages(c.input, "user");
  const output = messages(c.output, "assistant");
  const calls = Array.isArray(c.toolCalls) ? c.toolCalls : c.toolCalls != null ? [c.toolCalls] : [];
  const tools = Array.isArray(c.tools) ? c.tools : [];
  return (
    <div className="tz-conv">
      <h4 className="tz-h">{title}</h4>
      {c.truncated && <p className="muted small tz-conv-note">Era muy largo: se guardó solo la parte más reciente.</p>}
      {c.system != null && (
        <Disclosure variant="plain" icon="book" title="Instrucciones del sistema">
          <Bubble label="Instrucciones" {...textOf(c.system)} />
        </Disclosure>
      )}
      {input.map((m, i) => (
        <Bubble
          key={`in-${i}`}
          label={ROLE[m.role] ?? m.role}
          text={m.text}
          code={m.code}
          tone={ROLE[m.role] === "Modelo" ? "assistant" : ROLE[m.role] === "Resultado de herramienta" ? "tool" : undefined}
        />
      ))}
      {c.toolInput != null && <Bubble label="Recibió" text={pretty(c.toolInput)} code />}
      {c.toolOutput != null && <Bubble label="Devolvió" text={pretty(c.toolOutput)} code tone="tool" />}
      {output.map((m, i) => (
        <Bubble key={`out-${i}`} label="Respuesta del modelo" text={m.text} code={m.code} tone="assistant" />
      ))}
      {calls.map((call, i) => {
        const named = call && typeof call === "object" ? (call as { name?: unknown; function?: { name?: unknown } }) : null;
        const name = typeof named?.name === "string" ? named.name : typeof named?.function?.name === "string" ? named.function.name : null;
        return <Bubble key={`call-${i}`} label={name ? `Pidió usar la herramienta ${name}` : "Pidió usar una herramienta"} text={pretty(call)} code tone="assistant" />;
      })}
      {tools.length > 0 && (
        <Disclosure variant="plain" icon="sliders" title={`Herramientas que podía usar (${tools.length})`}>
          <Bubble label="Herramientas" text={pretty(tools)} code />
        </Disclosure>
      )}
    </div>
  );
}
