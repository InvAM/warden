// Any trace (AI or not) in the shape the run diagram draws, so one tree, one story and one replay serve every
// kind of operation. Transactions become "request" steps; spans keep their kind (agent, model, tool, db, http…).
import type { AgentRunDetail, RunStep, StepKind, Trace } from "../performance/api";
import type { Scenario } from "./api";

const OK = new Set(["ok", "cancelled", "unknown", ""]);
const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : 0);
const str = (v: unknown) => (typeof v === "string" && v ? v : null);

function kindOf(op: string, data: Record<string, unknown>): StepKind {
  if (op.startsWith("gen_ai.") || op.startsWith("ai.")) {
    const operation = str(data["gen_ai.operation.name"]) ?? op.replace(/^gen_ai\./, "");
    if (operation === "invoke_agent") return "agent";
    if (operation === "execute_tool") return "tool";
    if (operation.startsWith("embedding")) return "embedding";
    return "llm";
  }
  return op.split(".", 1)[0] || "other";
}

function finishReason(v: unknown): string | null {
  const first = Array.isArray(v) ? v[0] : v;
  return typeof first === "string" ? first.replace(/[[\]"']/g, "").split(",")[0] || null : null;
}

/** The trace as a run. The root is the transaction in focus when it has no parent in the trace, else the earliest
 * top-level transaction; everything else hangs from its real parent (or from the root when the parent is missing). */
export function traceToRun(trace: Trace, scenario: Scenario): AgentRunDetail {
  const t0 = Date.parse(trace.startTimestamp);
  const steps: RunStep[] = [];
  const spanIds = new Set<string>([...trace.transactions.map((t) => t.spanId), ...trace.spans.map((s) => s.spanId)]);
  const tops = trace.transactions.filter((t) => !t.parentSpanId || !spanIds.has(t.parentSpanId));
  const focus = trace.transactions.find((t) => t.eventId === scenario.focus.id);
  const root = (focus && tops.includes(focus) ? focus : tops[0]) ?? trace.transactions[0];
  const rootId = root?.spanId ?? "trace-root";
  if (!root) {
    steps.push({ spanId: rootId, parentSpanId: null, kind: "request", op: "trace", label: scenario.focus.name, offsetMs: 0, durationMs: trace.durationMs, status: null, isFailure: false });
  }
  const txnSpan = new Map(trace.transactions.map((t) => [t.eventId, t.spanId]));
  for (const t of trace.transactions) {
    steps.push({
      spanId: t.spanId,
      parentSpanId: t === root ? null : t.parentSpanId,
      kind: "request",
      op: t.op || "transaction",
      label: trace.projects.length > 1 ? `${t.name} · ${t.projectSlug}` : t.name,
      offsetMs: Math.max(0, Date.parse(t.startTimestamp) - t0),
      durationMs: t.durationMs,
      status: t.status,
      isFailure: t.isFailure,
    });
  }
  for (const s of trace.spans) {
    const d = s.data ?? {};
    const kind = kindOf(s.op, d);
    const ai = kind === "agent" || kind === "llm" || kind === "tool" || kind === "embedding";
    const model = str(d["gen_ai.response.model"]) ?? str(d["gen_ai.request.model"]);
    const tool = str(d["gen_ai.tool.name"]);
    const agent = str(d["gen_ai.agent.name"]);
    const input = num(d["gen_ai.usage.input_tokens"]);
    const output = num(d["gen_ai.usage.output_tokens"]);
    const ttft = d["gen_ai.response.time_to_first_token"];
    steps.push({
      spanId: s.spanId,
      // A span whose parent is not stored hangs from its own transaction.
      parentSpanId: s.parentSpanId && spanIds.has(s.parentSpanId) ? s.parentSpanId : (s.transactionEventId && txnSpan.get(s.transactionEventId)) || rootId,
      kind,
      op: s.op,
      label: (ai ? (kind === "tool" ? tool : kind === "agent" ? agent : model) : null) ?? (s.description || s.op),
      offsetMs: Math.max(0, Date.parse(s.startTimestamp) - t0),
      durationMs: s.durationMs,
      status: s.status,
      isFailure: !OK.has(s.status ?? ""),
      ...(ai
        ? {
            model,
            tool,
            agent,
            inputTokens: input,
            outputTokens: output,
            cachedTokens: num(d["gen_ai.usage.input_tokens.cached"]),
            totalTokens: num(d["gen_ai.usage.total_tokens"]) || input + output,
            countsTokens: kind === "llm" || kind === "embedding",
            finishReason: finishReason(d["gen_ai.response.finish_reasons"]),
            ttftMs: typeof ttft === "number" ? Math.round(ttft * 1000) : null,
          }
        : {}),
    });
  }
  const failed = steps.some((s) => s.isFailure) || scenario.errors.length > 0;
  const llm = steps.filter((s) => s.kind === "llm");
  return {
    id: 0,
    traceId: trace.traceId,
    spanId: rootId,
    kind: "transaction",
    name: root?.name ?? scenario.focus.name,
    transaction: root?.name ?? "",
    transactionEventId: root?.eventId ?? "",
    timestamp: trace.startTimestamp,
    durationMs: trace.durationMs,
    status: root?.status ?? null,
    isFailure: failed,
    errorCount: scenario.errors.length,
    llmCalls: llm.length,
    toolCalls: steps.filter((s) => s.kind === "tool").length,
    inputTokens: llm.reduce((n, s) => n + (s.inputTokens ?? 0), 0),
    outputTokens: llm.reduce((n, s) => n + (s.outputTokens ?? 0), 0),
    cachedTokens: llm.reduce((n, s) => n + (s.cachedTokens ?? 0), 0),
    totalTokens: llm.reduce((n, s) => n + (s.totalTokens ?? 0), 0),
    models: [...new Set(llm.map((s) => s.model).filter((m): m is string => !!m))],
    tools: [],
    environment: root?.environment ?? "",
    release: root?.release ?? null,
    tags: [],
    scores: { count: 0, positive: 0, negative: 0, average: null },
    steps,
    stepsTruncated: trace.truncated,
    rootSpanId: rootId,
    errors: scenario.errors.map((e) => ({
      eventId: e.eventId,
      issueId: e.issueId,
      projectSlug: e.projectSlug,
      title: e.title,
      level: e.level,
      timestamp: e.timestamp,
      spanId: e.spanId,
    })),
    scoreList: [],
  };
}
