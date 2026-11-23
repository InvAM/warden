"""AI / agent monitoring: gen_ai spans and agent runs extracted from a transaction at ingestion.

The sentry-python AI integrations (anthropic, openai, openai-agents, langchain, ...) emit spans with ops such as
`gen_ai.chat`, `gen_ai.invoke_agent` and `gen_ai.execute_tool` and data such as `gen_ai.request.model`,
`gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`,
`gen_ai.usage.input_tokens.cached`, `gen_ai.usage.total_tokens`, `gen_ai.agent.name` and `gen_ai.tool.name`
(names checked against sentry-sdk 2.72 `consts.SPANDATA` / `consts.OP`). Only counters and names are read:
prompt / response content is not read here: when the project stores it, it lives in `Span.data["_ai"]` (see
`normalize.AI_CONTENT_KEYS`).

Token accounting avoids double counting: LLM-call spans (`chat`, `text_completion`, `responses`, ...) always count;
an agent span counts its own usage only when it has no LLM-call span below it (some integrations put the run's
aggregate usage on `invoke_agent`); tool spans never count their own usage. "Tokens of a tool" are the tokens of the
LLM calls made *inside* that tool (nearest `execute_tool` ancestor).

A **run** is a top-level `invoke_agent` span (no `invoke_agent` ancestor in the same transaction), or, for gen_ai
spans outside any agent span, the transaction itself (`kind="transaction"`).
"""

import math
from dataclasses import dataclass, field

from .normalize import NON_FAILURE_STATUSES, NormalizedSpan, NormalizedTransaction

KIND_AGENT = "agent"
KIND_TOOL = "tool"
KIND_LLM = "llm"
KIND_EMBEDDING = "embedding"
KIND_OTHER = "other"

_LLM_OPERATIONS = {
    "chat",
    "text_completion",
    "completion",
    "responses",
    "generate_content",
    "generate_text",
    "messages",
    "invoke_model",
}
MAX_RUN_SPAN_IDS = 2000


def _int(value) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)) and math.isfinite(value):
        return max(0, int(value))
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _str(value, limit: int = 200) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def is_gen_ai_span(span: NormalizedSpan) -> bool:
    if span.op.startswith("gen_ai."):
        return True
    # Legacy (sentry-sdk 1.x) `ai.*` ops, or spans that only carry gen_ai data.
    return span.op.startswith("ai.") or any(k.startswith("gen_ai.usage.") for k in span.data)


def span_kind(span: NormalizedSpan) -> str:
    operation = _str(span.data.get("gen_ai.operation.name"), 64) or span.op.removeprefix("gen_ai.")
    if operation == "invoke_agent":
        return KIND_AGENT
    if operation == "execute_tool":
        return KIND_TOOL
    if operation in {"embeddings", "embedding"}:
        return KIND_EMBEDDING
    if operation in _LLM_OPERATIONS or span.op.startswith("ai."):
        return KIND_LLM
    if span.op in {"gen_ai.handoff", "gen_ai.create_agent", "gen_ai.evaluate"}:
        return KIND_OTHER
    # Unknown gen_ai op with usage: treat as an LLM call.
    return KIND_LLM if any(k.startswith("gen_ai.usage.") for k in span.data) else KIND_OTHER


@dataclass
class Usage:
    input: int = 0
    output: int = 0
    cached: int = 0
    cache_write: int = 0
    reasoning: int = 0
    total: int = 0

    def add(self, other: "Usage") -> None:
        self.input += other.input
        self.output += other.output
        self.cached += other.cached
        self.cache_write += other.cache_write
        self.reasoning += other.reasoning
        self.total += other.total

    @property
    def empty(self) -> bool:
        return not (self.input or self.output or self.total)


def usage(data: dict) -> Usage:
    """Token counters of a span. `input` includes cached tokens (as sentry-sdk reports them)."""
    found = Usage(
        input=_int(data.get("gen_ai.usage.input_tokens")) or _int(data.get("ai.prompt_tokens.used")),
        output=_int(data.get("gen_ai.usage.output_tokens")) or _int(data.get("ai.completion_tokens.used")),
        cached=_int(data.get("gen_ai.usage.input_tokens.cached"))
        or _int(data.get("gen_ai.usage.cache_read.input_tokens")),
        cache_write=_int(data.get("gen_ai.usage.input_tokens.cache_write"))
        or _int(data.get("gen_ai.usage.cache_creation.input_tokens")),
        reasoning=_int(data.get("gen_ai.usage.output_tokens.reasoning"))
        or _int(data.get("gen_ai.usage.reasoning.output_tokens")),
        total=_int(data.get("gen_ai.usage.total_tokens")) or _int(data.get("ai.total_tokens.used")),
    )
    if not found.total:
        found.total = found.input + found.output
    return found


def is_failure_status(status: str) -> bool:
    return bool(status) and status not in NON_FAILURE_STATUSES


@dataclass
class GenAiCall:
    span: NormalizedSpan
    kind: str
    operation: str
    model: str
    agent_name: str
    tool_name: str
    within_agent: str = ""
    within_tool: str = ""
    usage: Usage = field(default_factory=Usage)
    counts_tokens: bool = False

    @property
    def is_failure(self) -> bool:
        return is_failure_status(self.span.status)


@dataclass
class Run:
    kind: str  # "agent" | "transaction"
    span_id: str
    name: str
    start: float
    duration_ms: float
    status: str
    is_failure: bool
    llm_calls: int = 0
    tool_calls: int = 0
    usage: Usage = field(default_factory=Usage)
    models: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    span_ids: list[str] = field(default_factory=list)


def _model(span: NormalizedSpan) -> str:
    data = span.data
    return (
        _str(data.get("gen_ai.response.model"), 100)
        or _str(data.get("gen_ai.request.model"), 100)
        or _str(data.get("ai.model_id"), 100)
    )


def extract(txn: NormalizedTransaction) -> tuple[list[GenAiCall], list[Run]]:
    """gen_ai calls and agent runs of a normalized transaction (empty lists when it has no gen_ai span)."""
    spans = [s for s in txn.spans if is_gen_ai_span(s)]
    if not spans:
        return [], []
    by_id = {s.span_id: s for s in txn.spans}
    children: dict[str, list[NormalizedSpan]] = {}
    for span in txn.spans:
        children.setdefault(span.parent_span_id, []).append(span)

    calls: dict[str, GenAiCall] = {}
    for span in spans:
        kind = span_kind(span)
        calls[span.span_id] = GenAiCall(
            span=span,
            kind=kind,
            operation=(_str(span.data.get("gen_ai.operation.name"), 64) or span.op.removeprefix("gen_ai."))[:64],
            model=_model(span),
            agent_name=_str(span.data.get("gen_ai.agent.name"), 200),
            tool_name=_str(span.data.get("gen_ai.tool.name"), 200),
            usage=usage(span.data),
        )

    def ancestors(span: NormalizedSpan):
        seen = set()
        parent = by_id.get(span.parent_span_id)
        while parent is not None and parent.span_id not in seen:
            seen.add(parent.span_id)
            yield parent
            parent = by_id.get(parent.parent_span_id)

    for call in calls.values():
        for parent in ancestors(call.span):
            parent_call = calls.get(parent.span_id)
            if parent_call is None:
                continue
            if parent_call.kind == KIND_TOOL and not call.within_tool:
                call.within_tool = parent_call.tool_name or parent.description[:200]
            if parent_call.kind == KIND_AGENT and not call.within_agent:
                call.within_agent = parent_call.agent_name or parent.description[:200]

    def subtree(root: NormalizedSpan) -> list[NormalizedSpan]:
        out, stack, seen = [], [root], {root.span_id}
        while stack:
            node = stack.pop()
            out.append(node)
            for child in children.get(node.span_id, []):
                if child.span_id not in seen:
                    seen.add(child.span_id)
                    stack.append(child)
        return out

    # Agent spans count their own usage only when no LLM call below them reports usage.
    for call in calls.values():
        if call.kind in (KIND_LLM, KIND_EMBEDDING):
            call.counts_tokens = True
        elif call.kind == KIND_AGENT:
            below = [calls[s.span_id] for s in subtree(call.span)[1:] if s.span_id in calls]
            call.counts_tokens = not any(c.kind in (KIND_LLM, KIND_EMBEDDING) and not c.usage.empty for c in below)

    runs: list[Run] = []
    covered: set[str] = set()
    for call in sorted(calls.values(), key=lambda c: c.span.start):
        if call.kind != KIND_AGENT or any(
            calls.get(p.span_id) and calls[p.span_id].kind == KIND_AGENT for p in ancestors(call.span)
        ):
            continue
        members = subtree(call.span)
        covered.update(s.span_id for s in members)
        member_calls = [calls[s.span_id] for s in members if s.span_id in calls]
        runs.append(
            _run(
                KIND_AGENT,
                call.span.span_id,
                call.agent_name or call.span.description[:200] or "<agente>",
                call.span.start,
                call.span.duration_ms,
                call.span.status or "ok",
                member_calls,
                [s.span_id for s in members],
            )
        )
    orphans = [c for c in calls.values() if c.span.span_id not in covered and c.kind in (KIND_LLM, KIND_TOOL)]
    if orphans:
        runs.append(
            _run(
                "transaction",
                txn.span_id,
                txn.name,
                txn.start,
                txn.duration_ms,
                txn.status,
                orphans,
                [txn.span_id] + [s.span_id for s in txn.spans if s.span_id not in covered],
            )
        )
    return list(calls.values()), runs


def _run(kind, span_id, name, start, duration_ms, status, members: list[GenAiCall], span_ids: list[str]) -> Run:
    run = Run(
        kind=kind,
        span_id=span_id,
        name=name[:200],
        start=start,
        duration_ms=duration_ms,
        status=status,
        is_failure=is_failure_status(status) or any(c.is_failure for c in members),
        span_ids=span_ids[:MAX_RUN_SPAN_IDS],
    )
    models, tools = [], []
    for call in members:
        if call.kind == KIND_LLM:
            run.llm_calls += 1
            if call.model and call.model not in models:
                models.append(call.model)
        elif call.kind == KIND_TOOL:
            run.tool_calls += 1
            if call.tool_name and call.tool_name not in tools:
                tools.append(call.tool_name)
        if call.counts_tokens:
            run.usage.add(call.usage)
    run.models = models[:20]
    run.tools = tools[:50]
    return run
