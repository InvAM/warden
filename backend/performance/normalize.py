"""Normalization of Sentry transaction payloads and spans.

Accepts what the official SDKs send:
- `transaction` items (`sentry-python` sends ISO timestamps, the JavaScript SDKs float epoch seconds), with
  `contexts.trace` (trace/span/parent ids, op, status, data), `spans`, `measurements`, `transaction_info.source`.
- standalone `span` items: a single span JSON (v1, e.g. browser INP interactions with `measurements.inp`) or a
  span-v2 container `{"items": [{..., "name", "end_timestamp", "attributes": {k: {type, value}}}]}`.
"""

import hashlib
import json
import math
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlsplit

from ingest.normalize import (
    _clean,
    _normalize_contexts,
    _normalize_request,
    _normalize_tags,
    _normalize_user,
    _scrub,
    _text,
    _user_key,
    normalize_event_id,
)

MAX_DESCRIPTION = 2000
MAX_NORMALIZED = 1000
MAX_DATA_KEYS = 64
MAX_DATA_STRING = 1024
MAX_MEASUREMENTS = 64
MAX_BREADCRUMBS = 50

# Statuses that do not count as failures (same definition as Sentry's `failure_rate()`).
NON_FAILURE_STATUSES = {"ok", "cancelled", "unknown"}

# Vitals stored as `WebVitalSample` rows (browser Web Vitals + mobile app start).
VITALS = {"lcp", "fcp", "cls", "inp", "fid", "ttfb", "app_start_cold", "app_start_warm"}

_HEX16 = re.compile(r"^[0-9a-f]{16}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HTTP_STATUS_TO_SPAN_STATUS = {
    400: "invalid_argument",
    401: "unauthenticated",
    403: "permission_denied",
    404: "not_found",
    409: "already_exists",
    429: "resource_exhausted",
    499: "cancelled",
    500: "internal_error",
    501: "unimplemented",
    503: "unavailable",
    504: "deadline_exceeded",
}


@dataclass
class NormalizedSpan:
    span_id: str
    parent_span_id: str
    trace_id: str
    op: str
    category: str
    description: str
    normalized: str
    group_hash: str
    status: str
    start: float  # epoch seconds
    end: float
    data: dict = field(default_factory=dict)
    measurements: dict | None = None
    # Span id of the segment (transaction root) of a standalone span; sentry-sdk >= 2.4x sends the gen_ai spans of
    # a transaction as a separate v2 `span` item with `sentry.segment.id`.
    segment_id: str = ""

    @property
    def duration_ms(self) -> float:
        return max(0.0, (self.end - self.start) * 1000)


@dataclass
class NormalizedTransaction:
    event_id: str
    trace_id: str
    span_id: str
    parent_span_id: str
    name: str
    source: str
    op: str
    status: str
    start: float
    end: float
    platform: str
    environment: str
    release: str
    user_key: str
    tags: list
    measurements: dict
    breakdown: dict
    spans: list[NormalizedSpan]
    spans_dropped: int
    data: dict
    explicit_tags: list = field(default_factory=list)  # the SDK's own tags, without the implicit ones

    @property
    def duration_ms(self) -> float:
        return max(0.0, (self.end - self.start) * 1000)

    @property
    def is_failure(self) -> bool:
        return self.status not in NON_FAILURE_STATUSES


# --- small helpers ----------------------------------------------------------------------------


def parse_epoch(value) -> float | None:
    """Float epoch seconds from a number, a numeric string or an ISO 8601 string (no clamping)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) and value > 0 else None
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        try:
            number = float(raw)
            return number if math.isfinite(number) and number > 0 else None
        except ValueError:
            pass
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00").replace("z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    return None


def to_datetime(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, tz=UTC)


def _id(value, regex: re.Pattern) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip().replace("-", "").lower()
    return candidate if regex.match(candidate) else None


def new_span_id() -> str:
    return uuid.uuid4().hex[:16]


def span_category(op: str) -> str:
    """`db.sql.query` -> `db`, `http.client` -> `http`, `resource.script` -> `resource`."""
    return (op.split(".", 1)[0] if op else "")[:32]


def normalize_status(value, http_status: int | None = None) -> str:
    status = (_text(value, 32) or "").strip().lower()
    if status:
        if status.isdigit():
            return _status_from_http(int(status))
        return status
    if http_status:
        return _status_from_http(http_status)
    return "unknown"


def _status_from_http(code: int) -> str:
    if code < 400:
        return "ok"
    if code in _HTTP_STATUS_TO_SPAN_STATUS:
        return _HTTP_STATUS_TO_SPAN_STATUS[code]
    return "internal_error" if code >= 500 else "invalid_argument"


def _http_status(data: dict) -> int | None:
    for key in ("http.response.status_code", "http.status_code", "status_code"):
        value = data.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and math.isfinite(value):
            return int(value)
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return None


# gen_ai / AI-monitoring span data kept as-is (scalars only). The other `gen_ai.*` / `ai.*` keys hold prompts,
# completions, tool arguments/results or tool definitions: they are stored only when the project allows it
# (`PerformanceSettings.store_ai_content`, see `AI_CONTENT_KEYS`) and dropped otherwise.
# Token counters are kept out of `_scrub` (its "token" pattern would filter them).
GEN_AI_KEEP = frozenset(
    {
        "gen_ai.agent.name",
        "gen_ai.operation.name",
        "gen_ai.system",
        "gen_ai.provider.name",
        "gen_ai.pipeline.name",
        "gen_ai.function_id",
        "gen_ai.conversation.id",
        "gen_ai.request.model",
        "gen_ai.request.max_tokens",
        "gen_ai.request.temperature",
        "gen_ai.request.top_p",
        "gen_ai.request.top_k",
        "gen_ai.request.frequency_penalty",
        "gen_ai.request.presence_penalty",
        "gen_ai.request.seed",
        "gen_ai.request.reasoning.level",
        "gen_ai.response.model",
        "gen_ai.response.id",
        "gen_ai.response.finish_reasons",
        "gen_ai.response.streaming",
        "gen_ai.response.time_to_first_token",
        "gen_ai.tool.name",
        "gen_ai.tool.type",
        "gen_ai.tool.call.id",
        # Legacy sentry-sdk 1.x AI monitoring.
        "ai.model_id",
        "ai.pipeline.name",
        "ai.streaming",
        "ai.prompt_tokens.used",
        "ai.completion_tokens.used",
        "ai.total_tokens.used",
    }
)


# Content of the conversation, by where it is shown. The value arrives already through the privacy scrubbers
# (they run on the whole payload before normalization) and is kept under `data["_ai"]`, capped in size.
AI_CONTENT_KEYS = {
    "gen_ai.system_instructions": "system",
    "gen_ai.request.system_instructions": "system",
    "gen_ai.request.messages": "input",
    "gen_ai.input.messages": "input",
    "gen_ai.prompt": "input",
    "ai.input_messages": "input",
    "gen_ai.response.text": "output",
    "gen_ai.output.messages": "output",
    "gen_ai.completion": "output",
    "ai.responses": "output",
    "gen_ai.response.tool_calls": "toolCalls",
    "gen_ai.request.available_tools": "tools",
    "gen_ai.tool.definitions": "tools",
    "gen_ai.tool.input": "toolInput",
    "gen_ai.tool.call.arguments": "toolInput",
    "gen_ai.tool.output": "toolOutput",
    "gen_ai.tool.call.result": "toolOutput",
    "gen_ai.tool.message": "toolOutput",
}
AI_CONTENT_FIELD = "_ai"
MAX_AI_TEXT = 8000  # characters per message / text
MAX_AI_ITEMS = 60  # messages, tool calls or keys per level
MAX_AI_BYTES = 64_000  # per span, serialized
# Whether the spans being normalized may keep their AI content (set by the ingestion from the project settings).
_keep_ai_content: ContextVar[bool] = ContextVar("warden_keep_ai_content", default=False)


@contextmanager
def ai_content(enabled: bool):
    token = _keep_ai_content.set(bool(enabled))
    try:
        yield
    finally:
        _keep_ai_content.reset(token)


def _ai_content_value(value, depth: int = 0):
    """Bounded copy of a content value. The SDK sends messages as a JSON string: it is decoded so the page can
    draw each message."""
    if isinstance(value, str):
        text = value.strip()
        if depth == 0 and text[:1] in "[{" and len(text) <= 2_000_000:
            try:
                return _ai_content_value(json.loads(text), 1)
            except ValueError:
                pass
        return value[:MAX_AI_TEXT] + ("…" if len(value) > MAX_AI_TEXT else "")
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if depth >= 6:
        return None
    if isinstance(value, list):
        return [_ai_content_value(v, depth + 1) for v in value[:MAX_AI_ITEMS]]
    if isinstance(value, dict):
        return {str(k)[:64]: _ai_content_value(v, depth + 1) for k, v in list(value.items())[:MAX_AI_ITEMS]}
    return None


def _ai_content(found: dict) -> dict | None:
    """`{input, output, system, tools, toolCalls, toolInput, toolOutput, truncated?}` within the size cap: the
    largest parts are dropped first, never cut in the middle of a JSON structure."""
    out = {field: _ai_content_value(value) for field, value in found.items()}
    out = {k: v for k, v in out.items() if v not in (None, "", [], {})}
    sizes = {k: len(json.dumps(v, ensure_ascii=False)) for k, v in out.items()}
    while out and sum(sizes.values()) > MAX_AI_BYTES:
        biggest = max(sizes, key=sizes.get)
        value = out[biggest]
        if isinstance(value, list) and len(value) > 2:
            out[biggest] = value[len(value) // 2 :]  # keep the most recent messages
            sizes[biggest] = len(json.dumps(out[biggest], ensure_ascii=False))
        else:
            del out[biggest], sizes[biggest]
        out["truncated"] = True
        sizes["truncated"] = 4
    return out or None


def is_ai_key(key: str) -> bool:
    return key.startswith(("gen_ai.", "ai."))


def keep_ai_key(key: str) -> bool:
    return key in GEN_AI_KEEP or key.startswith("gen_ai.usage.")


def _ai_value(value):
    """Kept gen_ai values: scalars and short lists of scalars (finish reasons)."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _text(value, 256)
    if isinstance(value, list) and len(value) <= 16 and all(isinstance(v, (str, int, float)) for v in value):
        return [_text(v, 64) if isinstance(v, str) else v for v in value]
    return None


def _small_data(value) -> dict:
    """Span/trace `data`: keep scalar values and short strings; scrub sensitive keys; drop AI content."""
    if not isinstance(value, dict):
        return {}
    out = {}
    ai = {}
    content = {}
    keep_content = _keep_ai_content.get()
    for key, val in list(value.items())[:MAX_DATA_KEYS]:
        key_text = _text(key, 128)
        if not key_text:
            continue
        if key_text == AI_CONTENT_FIELD:
            # A span stored before and normalized again (adopted by its transaction) keeps what it had.
            if isinstance(val, dict):
                ai[AI_CONTENT_FIELD] = val
            continue
        if is_ai_key(key_text):
            if keep_ai_key(key_text):
                kept = _ai_value(val)
                if kept is not None:
                    ai[key_text] = kept
            elif keep_content and key_text in AI_CONTENT_KEYS:
                content.setdefault(AI_CONTENT_KEYS[key_text], val)
            continue
        if isinstance(val, str):
            val = _text(val, MAX_DATA_STRING)
        elif isinstance(val, (list, dict)):
            val = _clean(val)
            # Keep small structures only.
            if len(str(val)) > MAX_DATA_STRING:
                continue
        out[key_text] = val
    if content:
        kept_content = _ai_content(content)
        if kept_content:
            ai[AI_CONTENT_FIELD] = kept_content
    return {**_clean(_scrub(out)), **ai}


def _measurements(value) -> dict:
    out = {}
    if not isinstance(value, dict):
        return out
    for name, raw in list(value.items())[:MAX_MEASUREMENTS]:
        key = (_text(name, 64) or "").strip().lower()
        if not key:
            continue
        number = raw.get("value") if isinstance(raw, dict) else raw
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
            continue
        unit = (_text(raw.get("unit"), 32) or "") if isinstance(raw, dict) else ""
        out[key] = {"value": float(number), "unit": unit}
    return out


# --- description normalization (grouping of DB / HTTP spans) ------------------------------------

_SQL_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*", re.S)
_SQL_STRING = re.compile(r"'(?:[^']|'')*'|E'(?:[^'\\]|\\.)*'")
_SQL_DOLLAR_STRING = re.compile(r"\$\$.*?\$\$", re.S)
_SQL_NUMBER = re.compile(r"(?<![\w.$])-?\b\d+(?:\.\d+)?(?:e[-+]?\d+)?\b", re.I)
_SQL_HEX = re.compile(r"\b0x[0-9a-f]+\b", re.I)
_SQL_PARAM = re.compile(r"\$\d+|\?|(?<![:\w]):[a-zA-Z_]\w*|%\([^)]+\)s|%s")
_SQL_BOOL_NULL = re.compile(r"\b(?:true|false)\b", re.I)
_SQL_IN_LIST = re.compile(r"\(\s*%s(?:\s*,\s*%s)+\s*\)")
_SQL_VALUES_LIST = re.compile(r"(\(\s*%s(?:\s*,\s*%s)*\s*\))(?:\s*,\s*\(\s*%s(?:\s*,\s*%s)*\s*\))+")
_WS = re.compile(r"\s+")


def normalize_sql(sql: str) -> str:
    """Strip literals and parameters so the same query with different values groups together.

    `SELECT * FROM books WHERE author_id = 42 AND title = 'x'`
    -> `SELECT * FROM books WHERE author_id = %s AND title = %s`
    `... WHERE id IN (1, 2, 3)` -> `... WHERE id IN (%s)`; multi-row VALUES collapse to one row.
    """
    text = _SQL_COMMENT.sub(" ", sql)
    text = _SQL_DOLLAR_STRING.sub("%s", text)
    text = _SQL_STRING.sub("%s", text)
    text = _SQL_HEX.sub("%s", text)
    text = _SQL_PARAM.sub("%s", text)
    text = _SQL_NUMBER.sub("%s", text)
    text = _SQL_BOOL_NULL.sub("%s", text)
    text = _WS.sub(" ", text).strip()
    text = _SQL_IN_LIST.sub("(%s)", text)
    text = _SQL_VALUES_LIST.sub(r"\1", text)
    return text[:MAX_NORMALIZED]


_PATH_ID = re.compile(
    r"(?<=/)(?:\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,}|[0-9a-z_-]*\d[0-9a-z_-]{7,})(?=/|$)",
    re.I,
)


def normalize_http(description: str) -> str:
    """`GET https://api.x.com/users/42?q=1` -> `GET https://api.x.com/users/*`."""
    parts = description.strip().split(" ", 1)
    method, url = (parts[0].upper(), parts[1].strip()) if len(parts) == 2 else ("", parts[0])
    try:
        split = urlsplit(url)
    except ValueError:
        return description[:MAX_NORMALIZED]
    path = _PATH_ID.sub("*", split.path or "")
    base = f"{split.scheme}://{split.netloc}{path}" if split.netloc else path
    return f"{method} {base}".strip()[:MAX_NORMALIZED]


def normalize_description(op: str, description: str) -> str:
    category = span_category(op)
    if not description:
        return ""
    if category == "db" and op not in {"db.redis"} and not op.startswith("db.redis"):
        return normalize_sql(description)
    if category == "http":
        return normalize_http(description)
    if category in {"cache", "db"}:
        return _WS.sub(" ", description).strip()[:MAX_NORMALIZED]
    return ""


def group_hash(op: str, normalized: str, description: str) -> str:
    basis = f"{span_category(op)}\x00{op}\x00{normalized or description[:MAX_NORMALIZED]}"
    return hashlib.sha1(basis.encode("utf-8", "replace")).hexdigest()[:16]


# --- spans ------------------------------------------------------------------------------------


# v2 span attributes repeated on every span (they belong to the segment / SDK): not stored per span.
SEGMENT_ATTRIBUTES = frozenset(
    {
        "sentry.op",
        "sentry.release",
        "sentry.environment",
        "sentry.segment.id",
        "sentry.segment.name",
        "sentry.sdk.name",
        "sentry.sdk.version",
        "process.runtime.name",
        "process.runtime.version",
    }
)


def normalize_span(
    raw: dict, *, trace_id: str, default_parent: str, default_end: float | None
) -> NormalizedSpan | None:
    start = parse_epoch(raw.get("start_timestamp"))
    if start is None:
        return None
    end = parse_epoch(raw.get("timestamp", raw.get("end_timestamp")))
    if end is None or end < start:
        end = max(start, default_end or start)
    data = _small_data(raw.get("data"))
    segment_id = _id(raw.get("segment_id"), _HEX16) or ""
    attributes = raw.get("attributes")
    if isinstance(attributes, dict):  # span v2: {key: {"type": ..., "value": ...}}
        flat = {k: (v.get("value") if isinstance(v, dict) else v) for k, v in attributes.items()}
        segment_id = _id(flat.get("sentry.segment.id"), _HEX16) or segment_id
        op_attr = flat.get("sentry.op")
        flat = {k: v for k, v in flat.items() if k not in SEGMENT_ATTRIBUTES}
        data = {**_small_data(flat), **data}
        if op_attr and not raw.get("op"):
            raw = {**raw, "op": op_attr}
    if isinstance(raw.get("tags"), dict) and raw["tags"]:
        data.setdefault("tags", _small_data(raw["tags"]))
    origin = _text(raw.get("origin"), 64)
    if origin:
        data.setdefault("sentry.origin", origin)
    op = (_text(raw.get("op"), 64) or _text(data.get("sentry.op"), 64) or "").strip()
    description = (
        _text(raw.get("description"), MAX_DESCRIPTION) or _text(raw.get("name"), MAX_DESCRIPTION) or ""
    ).strip()
    normalized = normalize_description(op, description)
    return NormalizedSpan(
        span_id=_id(raw.get("span_id"), _HEX16) or new_span_id(),
        parent_span_id=_id(raw.get("parent_span_id"), _HEX16) or default_parent,
        trace_id=_id(raw.get("trace_id"), _HEX32) or trace_id,
        op=op,
        category=span_category(op),
        description=description,
        normalized=normalized,
        group_hash=group_hash(op, normalized, description),
        status=normalize_status(raw.get("status"), _http_status(data))
        if raw.get("status") or _http_status(data)
        else "",
        start=start,
        end=end,
        data=data,
        measurements=_measurements(raw.get("measurements")) or None,
        segment_id=segment_id,
    )


def breakdown(spans: list[NormalizedSpan], start: float, end: float) -> dict[str, float]:
    """Milliseconds of the transaction covered by spans of each op category (overlaps counted once)."""
    intervals: dict[str, list[tuple[float, float]]] = {}
    for span in spans:
        lo, hi = max(span.start, start), min(span.end, end)
        if hi > lo and span.category:
            intervals.setdefault(span.category, []).append((lo, hi))
    out = {}
    for category, items in intervals.items():
        items.sort()
        total, cur_lo, cur_hi = 0.0, items[0][0], items[0][1]
        for lo, hi in items[1:]:
            if lo > cur_hi:
                total += cur_hi - cur_lo
                cur_lo, cur_hi = lo, hi
            else:
                cur_hi = max(cur_hi, hi)
        total += cur_hi - cur_lo
        out[category] = round(total * 1000, 3)
    return out


# --- transactions -----------------------------------------------------------------------------


def normalize_transaction(
    raw: dict, *, now: datetime, max_spans: int, client_ip: str | None = None
) -> NormalizedTransaction | None:
    """Return the normalized transaction, or None when it has no usable timestamps."""
    contexts_raw = raw.get("contexts") if isinstance(raw.get("contexts"), dict) else {}
    trace = contexts_raw.get("trace") if isinstance(contexts_raw.get("trace"), dict) else {}
    start = parse_epoch(raw.get("start_timestamp"))
    end = parse_epoch(raw.get("timestamp"))
    if start is None and end is None:
        return None
    start = start if start is not None else end
    end = end if end is not None and end >= start else start
    # Clock skew: never store transactions in the future; shift the whole tree back (durations are kept).
    shift = max(0.0, end - now.timestamp())

    event_id = normalize_event_id(raw.get("event_id")) or uuid.uuid4().hex
    trace_id = _id(trace.get("trace_id"), _HEX32) or event_id
    span_id = _id(trace.get("span_id"), _HEX16) or new_span_id()
    trace_data = _small_data(trace.get("data"))

    spans: list[NormalizedSpan] = []
    raw_spans = raw.get("spans") if isinstance(raw.get("spans"), list) else []
    for item in raw_spans:
        if isinstance(item, dict):
            span = normalize_span(item, trace_id=trace_id, default_parent=span_id, default_end=end)
            if span is not None:
                spans.append(span)
    spans.sort(key=lambda s: (s.start, s.end))
    dropped = max(0, len(spans) - max_spans) + (len(raw_spans) - len(spans))
    spans = spans[:max_spans]
    if shift:
        start, end = start - shift, end - shift
        for span in spans:
            span.start -= shift
            span.end -= shift

    name = (_text(raw.get("transaction"), 200) or "").strip() or "<sin nombre>"
    info = raw.get("transaction_info") if isinstance(raw.get("transaction_info"), dict) else {}
    op = (_text(trace.get("op"), 64) or "default").strip() or "default"
    http_status = _http_status(trace_data)
    status = normalize_status(trace.get("status"), http_status)
    platform = (_text(raw.get("platform"), 32) or "other").strip().lower() or "other"
    environment = (_text(raw.get("environment"), 64) or "").strip() or "production"
    release = (_text(raw.get("release"), 250) or "").strip()
    request = _normalize_request(raw.get("request"))
    contexts = _normalize_contexts(contexts_raw, request)
    contexts["trace"] = _clean(
        {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": _id(trace.get("parent_span_id"), _HEX16),
            "op": op,
            "status": status,
            "origin": _text(trace.get("origin"), 64),
            "data": trace_data,
        }
    )
    user = _normalize_user(raw.get("user"), client_ip)
    server_name = _text(raw.get("server_name"), 200)

    tags = _normalize_tags(raw.get("tags"))
    implicit = {"environment": environment, "transaction": name, "transaction.op": op, "transaction.status": status}
    if release:
        implicit["release"] = release
    if server_name:
        implicit["server_name"] = server_name
    for ctx in ("browser", "os", "runtime"):
        ctx_name = _text((contexts.get(ctx) or {}).get("name"), 200)
        if ctx_name:
            implicit[ctx] = ctx_name
    device = contexts.get("device") or {}
    device_name = _text(device.get("model") or device.get("family") or device.get("name"), 200)
    if device_name:
        implicit["device"] = device_name
    if http_status:
        implicit["http.status_code"] = str(http_status)
    method = (request or {}).get("method") or _text(
        trace_data.get("http.request.method") or trace_data.get("http.method"), 16
    )
    if method:
        implicit["http.method"] = str(method).upper()
    explicit = [[k, v] for k, v in tags if k not in implicit]
    tags = explicit + [[k, v] for k, v in implicit.items()]

    breadcrumbs = raw.get("breadcrumbs")
    if isinstance(breadcrumbs, dict):
        breadcrumbs = breadcrumbs.get("values")
    sdk = raw.get("sdk") if isinstance(raw.get("sdk"), dict) else None
    data = _clean(
        {
            "transaction_info": {"source": _text(info.get("source"), 16)} if info.get("source") else None,
            "contexts": contexts,
            "user": user,
            "request": request,
            "sdk": {k: sdk[k] for k in ("name", "version") if k in sdk} if sdk else None,
            "server_name": server_name,
            "dist": _text(raw.get("dist"), 64),
            "extra": _scrub(raw["extra"]) if isinstance(raw.get("extra"), dict) else None,
            "breadcrumbs": [b for b in breadcrumbs if isinstance(b, dict)][-MAX_BREADCRUMBS:]
            if isinstance(breadcrumbs, list)
            else None,
        }
    )
    data = {k: v for k, v in data.items() if v not in (None, {}, [])}

    return NormalizedTransaction(
        event_id=event_id,
        trace_id=trace_id,
        span_id=span_id,
        parent_span_id=_id(trace.get("parent_span_id"), _HEX16) or "",
        name=name,
        source=(_text(info.get("source"), 16) or "").strip(),
        op=op,
        status=status,
        start=start,
        end=end,
        platform=platform,
        environment=environment,
        release=release,
        user_key=_user_key(user),
        tags=tags,
        measurements=_measurements(raw.get("measurements")),
        breakdown=breakdown(spans, start, end),
        spans=spans,
        spans_dropped=dropped,
        data=data,
        explicit_tags=explicit,
    )


def standalone_spans(payload: dict, *, now: datetime) -> list[NormalizedSpan]:
    """Spans of a standalone `span` item (v1 single span or v2 `{"items": [...]}` container)."""
    raw_items = payload.get("items") if isinstance(payload.get("items"), list) else [payload]
    spans = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        trace_id = _id(raw.get("trace_id"), _HEX32)
        if trace_id is None:
            continue
        span = normalize_span(raw, trace_id=trace_id, default_parent="", default_end=None)
        if span is None:
            continue
        shift = max(0.0, span.end - now.timestamp())
        span.start -= shift
        span.end -= shift
        spans.append(span)
    return spans
