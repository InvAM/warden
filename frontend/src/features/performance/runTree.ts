// Turns the flat steps of an agent run into the tree the run page draws, plus the plain-Spanish story of what
// happened. Pure functions: no React, so the rules are easy to read and test.
import type { AgentRunDetail, RunError, RunStep, StepKind } from "./api";
import type { IconName } from "../../components/Icon";
import { formatMs, formatTokens } from "./shared";

export const AI_KINDS = new Set<StepKind>(["agent", "llm", "tool", "embedding"]);

export interface KindMeta {
  /** Name shown on the node ("Modelo de IA"). */
  name: string;
  icon: IconName;
  /** CSS modifier: rt-k-<tone>. */
  tone: "agent" | "llm" | "tool" | "io" | "request";
}

const KIND_META: Record<string, KindMeta> = {
  agent: { name: "Agente", icon: "bot", tone: "agent" },
  llm: { name: "Modelo de IA", icon: "message", tone: "llm" },
  tool: { name: "Herramienta", icon: "wrench", tone: "tool" },
  embedding: { name: "Embeddings", icon: "layers", tone: "llm" },
  request: { name: "Petición", icon: "navigation", tone: "request" },
  http: { name: "Otro servicio", icon: "globe", tone: "io" },
  db: { name: "Base de datos", icon: "database", tone: "io" },
  cache: { name: "Caché", icon: "box", tone: "io" },
  function: { name: "Función", icon: "braces", tone: "request" },
  middleware: { name: "Paso previo", icon: "braces", tone: "request" },
  queue: { name: "Cola de tareas", icon: "layers", tone: "io" },
  file: { name: "Archivo", icon: "book", tone: "io" },
  template: { name: "Plantilla", icon: "book", tone: "io" },
  serialize: { name: "Respuesta", icon: "braces", tone: "request" },
  resource: { name: "Archivo de la página", icon: "box", tone: "io" },
  browser: { name: "Navegador", icon: "globe", tone: "request" },
  ui: { name: "Pantalla", icon: "box", tone: "request" },
};

/** "almacen.example.com" from "GET https://almacen.example.com/api/…"; null when the label has no host. */
export function hostOf(label: string): string | null {
  const m = /https?:\/\/([^/\s?#]+)/i.exec(label);
  return m ? m[1] : null;
}

/** What a SQL statement does, in plain words: ["Leyó de", "inventario_stock"]. */
function sqlAction(label: string): [string, string | null] {
  const table = /\b(?:FROM|INTO|UPDATE)\s+([\w.]+)/i.exec(label)?.[1] ?? null;
  const verb = /^\s*(\w+)/.exec(label)?.[1]?.toUpperCase();
  if (verb === "INSERT") return ["Guardó en", table];
  if (verb === "UPDATE") return ["Actualizó", table];
  if (verb === "DELETE") return ["Borró de", table];
  return ["Leyó de", table];
}

export function kindMeta(kind: StepKind): KindMeta {
  return KIND_META[kind] ?? { name: "Paso", icon: "dot", tone: "io" };
}

export interface RunNode {
  /** Span id, or `group:<first span id>` for grouped siblings. */
  id: string;
  step: RunStep;
  /** Consecutive leaf siblings of the same non-AI kind folded into this node (≥ 2). */
  group: RunStep[] | null;
  children: RunNode[];
  depth: number;
  start: number;
  end: number;
  failed: boolean;
  /** Error events linked to this step (or to any step of the group). */
  errors: RunError[];
}

/** A node of the tree in draw order, with what the connector lines on its left need. */
export interface RunRow {
  node: RunNode;
  /** For each ancestor level (root excluded): does a later sibling continue the line below this row? */
  guides: boolean[];
  isLast: boolean;
}

const GROUP_NOUN: Record<string, [string, string]> = {
  db: ["consulta a la base de datos", "consultas a la base de datos"],
  http: ["llamada a otro servicio", "llamadas a otros servicios"],
  cache: ["lectura de la caché", "lecturas de la caché"],
};

function noun(kind: StepKind, n: number): string {
  const pair = GROUP_NOUN[kind] ?? ["paso", "pasos"];
  return `${n} ${n === 1 ? pair[0] : pair[1]}`;
}

/** Builds the tree. Orphan steps (parent outside the run) hang from the root, like the API already does. */
export function buildRunTree(run: AgentRunDetail): RunNode | null {
  const errorsBySpan = new Map<string, RunError[]>();
  for (const err of run.errors) {
    if (!err.spanId) continue;
    errorsBySpan.set(err.spanId, [...(errorsBySpan.get(err.spanId) ?? []), err]);
  }
  const ids = new Set(run.steps.map((s) => s.spanId));
  const kids = new Map<string, RunStep[]>();
  let root: RunStep | undefined;
  for (const step of run.steps) {
    if (step.spanId === run.rootSpanId) {
      root = step;
      continue;
    }
    const parent = step.parentSpanId && ids.has(step.parentSpanId) ? step.parentSpanId : run.rootSpanId;
    kids.set(parent, [...(kids.get(parent) ?? []), step]);
  }
  if (!root) return null;

  const seen = new Set<string>();
  const make = (step: RunStep, depth: number): RunNode => {
    seen.add(step.spanId);
    const children = foldSiblings(
      (kids.get(step.spanId) ?? []).filter((c) => !seen.has(c.spanId)).sort((a, b) => a.offsetMs - b.offsetMs),
      depth + 1,
    );
    return {
      id: step.spanId,
      step,
      group: null,
      children,
      depth,
      start: step.offsetMs,
      end: step.offsetMs + step.durationMs,
      failed: step.isFailure,
      errors: errorsBySpan.get(step.spanId) ?? [],
    };
  };

  const foldSiblings = (steps: RunStep[], depth: number): RunNode[] => {
    const out: RunNode[] = [];
    let i = 0;
    while (i < steps.length) {
      const step = steps[i];
      const leaf = (s: RunStep) => !(kids.get(s.spanId)?.length) && !AI_KINDS.has(s.kind) && s.kind !== "request";
      let j = i;
      while (j < steps.length && leaf(steps[j]) && steps[j].kind === step.kind) j++;
      if (j - i >= 2) {
        const members = steps.slice(i, j);
        members.forEach((m) => seen.add(m.spanId));
        const start = Math.min(...members.map((m) => m.offsetMs));
        const end = Math.max(...members.map((m) => m.offsetMs + m.durationMs));
        out.push({
          id: `group:${step.spanId}`,
          step: { ...step, label: noun(step.kind, members.length), durationMs: end - start, offsetMs: start },
          group: members,
          children: [],
          depth,
          start,
          end,
          failed: members.some((m) => m.isFailure),
          errors: members.flatMap((m) => errorsBySpan.get(m.spanId) ?? []),
        });
        i = j;
      } else {
        out.push(make(step, depth));
        i++;
      }
    }
    return out;
  };

  return make(root, 0);
}

/** Draw order (depth first, by start time) with connector info. */
export function flattenTree(root: RunNode): RunRow[] {
  const rows: RunRow[] = [];
  const walk = (node: RunNode, guides: boolean[], isLast: boolean) => {
    rows.push({ node, guides, isLast });
    node.children.forEach((child, i) => {
      const last = i === node.children.length - 1;
      walk(child, node.depth === 0 ? [] : [...guides, !isLast], last);
    });
  };
  walk(root, [], true);
  return rows;
}

export function findNode(root: RunNode, id: string): RunNode | null {
  if (root.id === id || root.group?.some((s) => s.spanId === id)) return root;
  for (const child of root.children) {
    const hit = findNode(child, id);
    if (hit) return hit;
  }
  return null;
}

// ---------------------------------------------------------------- What happened, in words

export interface StorySentence {
  nodeId: string;
  /** `{name}` marks where `name` goes. */
  text: string;
  /** Short, emphasised part (model, tool or agent name). */
  name?: string;
  tone: "ok" | "bad" | "warn" | "neutral";
}

/** What the model's stop reason means for a person (OpenAI / Anthropic / Google spellings). */
export function finishReasonText(reason: string | null | undefined): { text: string; tone: StorySentence["tone"] } | null {
  if (!reason) return null;
  const r = reason.toLowerCase();
  if (["tool_use", "tool_calls", "function_call"].includes(r)) return { text: "decidió usar una herramienta", tone: "neutral" };
  if (["stop", "end_turn", "stop_sequence", "eos"].includes(r)) return { text: "respondió", tone: "ok" };
  if (["length", "max_tokens", "max_output_tokens"].includes(r))
    return { text: "se quedó sin espacio para terminar la respuesta (llegó al límite de tokens)", tone: "warn" };
  if (["content_filter", "safety", "refusal", "recitation"].includes(r)) return { text: "el proveedor bloqueó la respuesta", tone: "bad" };
  return { text: `terminó con «${reason}»`, tone: "neutral" };
}

function tokensOf(step: RunStep): number {
  return step.totalTokens || (step.inputTokens ?? 0) + (step.outputTokens ?? 0);
}

function sentenceFor(node: RunNode, isRoot: boolean): StorySentence | null {
  const s = node.step;
  const dur = formatMs(node.end - node.start);
  if (node.group) {
    return { nodeId: node.id, text: `Hizo ${s.label} (${dur} en total)${node.failed ? "; alguna falló" : ""}.`, tone: node.failed ? "bad" : "neutral" };
  }
  switch (s.kind) {
    case "request":
      return { nodeId: node.id, text: "Llegó la petición {name}.", name: s.label, tone: "neutral" };
    case "agent":
      return isRoot
        ? { nodeId: node.id, text: "El agente {name} se puso a trabajar.", name: s.agent || s.label, tone: "neutral" }
        : { nodeId: node.id, text: "Delegó parte del trabajo en el agente {name}.", name: s.agent || s.label, tone: node.failed ? "bad" : "neutral" };
    case "llm":
    case "embedding": {
      const verb = s.kind === "embedding" ? "Convirtió texto en vectores con" : "Consultó al modelo";
      const tokens = tokensOf(s);
      const reason = finishReasonText(s.finishReason);
      const tail = [dur, tokens ? `${formatTokens(tokens)} tokens` : null].filter(Boolean).join(" · ");
      const outcome = node.failed ? "y la llamada falló" : reason ? `y ${reason.text}` : "";
      return {
        nodeId: node.id,
        text: `${verb} {name} (${tail})${outcome ? ` ${outcome}` : ""}.`,
        name: s.model || s.label,
        tone: node.failed ? "bad" : reason?.tone === "warn" || reason?.tone === "bad" ? reason.tone : "neutral",
      };
    }
    case "tool":
      return {
        nodeId: node.id,
        text: `Usó la herramienta {name} (${dur})${node.failed ? ", que falló" : ""}.`,
        name: s.tool || s.label,
        tone: node.failed ? "bad" : "neutral",
      };
    case "http": {
      const host = hostOf(s.label);
      const bad = node.failed ? ", que no respondió bien" : "";
      return host
        ? { nodeId: node.id, text: `Llamó al servicio {name} (${dur})${bad}.`, name: host, tone: node.failed ? "bad" : "neutral" }
        : { nodeId: node.id, text: `Llamó a otro servicio (${dur})${bad}.`, tone: node.failed ? "bad" : "neutral" };
    }
    case "db": {
      const [verb, table] = sqlAction(s.label);
      const bad = node.failed ? ", con error" : "";
      return table
        ? { nodeId: node.id, text: `${verb} la tabla {name} (${dur})${bad}.`, name: table, tone: node.failed ? "bad" : "neutral" }
        : { nodeId: node.id, text: `Consultó la base de datos (${dur})${bad}.`, tone: node.failed ? "bad" : "neutral" };
    }
    case "function":
    case "middleware":
      return {
        nodeId: node.id,
        text: `Ejecutó {name} (${dur})${node.failed ? ", que falló" : ""}.`,
        name: s.label,
        tone: node.failed ? "bad" : "neutral",
      };
    case "queue":
      return {
        nodeId: node.id,
        text: `${s.op.endsWith("publish") ? "Dejó en cola la tarea" : "Tomó de la cola la tarea"} {name}${node.failed ? ", con error" : ""}.`,
        name: s.label,
        tone: node.failed ? "bad" : "neutral",
      };
    case "file":
      return { nodeId: node.id, text: `Leyó el archivo {name} (${dur})${node.failed ? ", con error" : ""}.`, name: s.label, tone: node.failed ? "bad" : "neutral" };
    case "cache":
      // Reads and writes of the cache are noise in the story unless they break.
      return node.failed ? { nodeId: node.id, text: "Falló al usar la caché ({name}).", name: s.label, tone: "bad" } : null;
    default:
      return node.failed ? { nodeId: node.id, text: "El paso {name} falló.", name: s.label || s.op, tone: "bad" } : null;
  }
}

const MAX_SENTENCES = 14;

/** Numbered sentences in the order things happened, plus the closing line. */
export function tellStory(root: RunNode, run: AgentRunDetail): { sentences: StorySentence[]; hidden: number; ending: StorySentence } {
  const all: StorySentence[] = [];
  const walk = (node: RunNode, isRoot: boolean) => {
    const s = sentenceFor(node, isRoot);
    if (s) all.push(s);
    node.children.forEach((c) => walk(c, false));
  };
  walk(root, true);
  // Keep every failure and the AI steps first when there are too many sentences.
  let sentences = all;
  let hidden = 0;
  if (all.length > MAX_SENTENCES) {
    const keep = new Set<StorySentence>();
    for (const s of all) if (s.tone === "bad" || s.tone === "warn") keep.add(s);
    for (const s of all) if (keep.size < MAX_SENTENCES) keep.add(s);
    sentences = all.filter((s) => keep.has(s));
    hidden = all.length - sentences.length;
  }
  const failed = run.isFailure || run.errorCount > 0;
  const ending: StorySentence = failed
    ? {
        nodeId: root.id,
        text: `Terminó con problemas en ${formatMs(run.durationMs)}${run.errorCount ? `: ${run.errorCount} error${run.errorCount === 1 ? "" : "es"} registrado${run.errorCount === 1 ? "" : "s"}` : ""}.`,
        tone: "bad",
      }
    : { nodeId: root.id, text: `Terminó bien en ${formatMs(run.durationMs)}.`, tone: "ok" };
  return { sentences, hidden, ending };
}

/** The step that kept the run waiting the longest (own time, children excluded), when it is worth pointing at. */
export function slowestStep(root: RunNode): { node: RunNode; share: number } | null {
  const total = root.end - root.start;
  if (total <= 0) return null;
  let best: { node: RunNode; own: number } | null = null;
  const walk = (node: RunNode) => {
    if (node !== root) {
      const covered = mergedLength(node.children.map((c) => [c.start, c.end] as [number, number]));
      const own = node.end - node.start - covered;
      if (!best || own > best.own) best = { node, own };
    }
    node.children.forEach(walk);
  };
  walk(root);
  const found = best as { node: RunNode; own: number } | null;
  if (!found || found.own / total < 0.25) return null;
  return { node: found.node, share: Math.min(1, found.own / total) };
}

function mergedLength(intervals: [number, number][]): number {
  const sorted = [...intervals].sort((a, b) => a[0] - b[0]);
  let total = 0;
  let cur: [number, number] | null = null;
  for (const [lo, hi] of sorted) {
    if (!cur || lo > cur[1]) {
      if (cur) total += cur[1] - cur[0];
      cur = [lo, hi];
    } else cur[1] = Math.max(cur[1], hi);
  }
  if (cur) total += cur[1] - cur[0];
  return total;
}

// ---------------------------------------------------------------- Playback

export type NodePhase = "pending" | "active" | "done" | "failed";

export function phaseAt(node: RunNode, t: number): NodePhase {
  if (t < node.start) return "pending";
  if (t < node.end) return "active";
  return node.failed ? "failed" : "done";
}

/** Tokens spent by the steps finished at time `t` (only steps whose usage counts, so nothing is counted twice). */
export function tokensAt(run: AgentRunDetail, t: number): number {
  let total = 0;
  for (const s of run.steps) if (s.countsTokens && s.offsetMs + s.durationMs <= t) total += tokensOf(s);
  return total;
}

/** How long the replay lasts on screen: about 1.5 s per AI step so each one can be followed, 6–18 s in total.
 * Run time maps onto it linearly, so relative durations stay true. */
export function playbackLength(run: AgentRunDetail): number {
  const aiSteps = run.steps.filter((s) => AI_KINDS.has(s.kind)).length;
  return Math.min(18_000, Math.max(6_000, aiSteps * 1_500));
}

/** "el modelo gpt-5-mini", "la herramienta buscar_pedido": how a step is named inside a sentence. */
export function stepPhrase(node: RunNode): string {
  const s = node.step;
  if (node.group) return s.label;
  switch (s.kind) {
    case "agent":
      return `el agente ${s.agent || s.label}`;
    case "llm":
    case "embedding":
      return `el modelo ${s.model || s.label}`;
    case "tool":
      return `la herramienta ${s.tool || s.label}`;
    case "http":
      return hostOf(s.label) ? `la llamada al servicio ${hostOf(s.label)}` : "la llamada a otro servicio";
    case "db":
      return sqlAction(s.label)[1] ? `la consulta a la tabla ${sqlAction(s.label)[1]}` : "la consulta a la base de datos";
    default:
      return s.label;
  }
}
