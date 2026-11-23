"""Ingestion of `transaction` and standalone `span` envelope items, plus the error -> trace link hook.

Handlers are registered in `PerformanceConfig.ready()` with `ingest.hooks.register_item_handler`. Per item:
1. size cap (`WARDEN_MAX_TRANSACTION_SIZE`, 413 like oversized events);
2. the project's transaction rate limit (own per-minute counter; 429 with `X-Sentry-Rate-Limits` category
   `transaction;span`, so SDKs only back off transactions);
3. the payload scrubbers (`ingest.hooks.run_payload_scrubbers`, privacy app): `DropEvent` propagates and the core
   skips the item, so nothing is stored unscrubbed;
4. normalization (`normalize.py`, which also drops gen_ai prompt/response content), dedup by (project, event_id),
   storage (spans with `bulk_create`), explicit tags, gen_ai spans and agent runs, web-vital samples and N+1
   detection, all in one database transaction.
Malformed JSON items are logged and dropped (the envelope still gets 200).
"""

import hashlib
import json
import logging
from datetime import datetime
from types import SimpleNamespace

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from ingest.errors import PayloadTooLarge
from ingest.hooks import run_payload_scrubbers
from orgs.models import Project

from . import conf, genai
from .detect import NPlusOneFinding, find_n_plus_one
from .models import (
    AgentRun,
    ErrorTraceLink,
    GenAiSpan,
    PerfIssueStatus,
    PerformanceIssue,
    PerformanceIssueSample,
    PerformanceSettings,
    Span,
    Transaction,
    TransactionTag,
    WebVitalSample,
)
from .normalize import (
    _HEX16,
    _HEX32,
    AI_CONTENT_KEYS,
    VITALS,
    NormalizedSpan,
    NormalizedTransaction,
    _id,
    ai_content,
    breakdown,
    normalize_transaction,
    standalone_spans,
    to_datetime,
)
from .ratelimit import consume

logger = logging.getLogger("warden.performance")

SPAN_BATCH = 500
MAX_INDEXED_TAGS = 30


def _load(item) -> dict | None:
    try:
        payload = json.loads(item.payload)
    except (UnicodeDecodeError, ValueError):
        logger.info("invalid %s item dropped", item.type)
        return None
    return payload if isinstance(payload, dict) else None


try:  # the privacy app's marker for denylisted keys: those values stay filtered even when numeric
    from privacy.rules import FILTERED as _DENYLISTED
except ImportError:  # pragma: no cover - privacy app not installed
    _DENYLISTED = "[filtrado]"


def _numeric_paths(payload: dict) -> list[tuple[tuple, int | float]]:
    """Numeric values of span data / attributes (thread ids, token counts, status codes, sizes, durations)."""
    found: list[tuple[tuple, int | float]] = []

    def numbers(data, prefix: tuple, attributes: bool = False) -> None:
        if not isinstance(data, dict):
            return
        for key, value in data.items():
            if attributes and isinstance(value, dict):
                value, path = value.get("value"), (*prefix, key, "value")
            else:
                path = (*prefix, key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                found.append((path, value))

    for i, span in enumerate(payload.get("spans") or []):
        if isinstance(span, dict):
            numbers(span.get("data"), ("spans", i, "data"))
    trace = (payload.get("contexts") or {}).get("trace") if isinstance(payload.get("contexts"), dict) else None
    if isinstance(trace, dict):
        numbers(trace.get("data"), ("contexts", "trace", "data"))
    if isinstance(payload.get("items"), list):  # span v2 container
        for i, span in enumerate(payload["items"]):
            if isinstance(span, dict):
                numbers(span.get("attributes"), ("items", i, "attributes"), attributes=True)
                numbers(span.get("data"), ("items", i, "data"))
    elif payload.get("type") != "transaction":  # single standalone span
        numbers(payload.get("attributes"), ("attributes",), attributes=True)
        numbers(payload.get("data"), ("data",))
    return found


def _restore_numbers(payload: dict, saved: list[tuple[tuple, int | float]]) -> None:
    for path, value in saved:
        node = payload
        try:
            for step in path[:-1]:
                node = node[step]
            current = node[path[-1]]
        except (KeyError, IndexError, TypeError):
            continue
        if current != value and current != _DENYLISTED:
            node[path[-1]] = value


_SHIELD = "warden.shielded."
_SHIELDED_KEYS = sorted(AI_CONTENT_KEYS)


def _rename_keys(node, rename, depth: int = 0) -> int:
    """Rename dict keys in place wherever `rename(key)` gives a new name; returns how many were renamed."""
    if depth > 8:
        return 0
    count = 0
    if isinstance(node, dict):
        for key in [k for k in node if isinstance(k, str)]:
            new = rename(key)
            if new is not None:
                node[new] = node.pop(key)
                count += 1
        for value in list(node.values()):
            if isinstance(value, dict | list):
                count += _rename_keys(value, rename, depth + 1)
    elif isinstance(node, list):
        for value in node:
            if isinstance(value, dict | list):
                count += _rename_keys(value, rename, depth + 1)
    return count


def _shield_ai_content(payload) -> int:
    """Give the AI content keys a neutral name while the scrubbers run (`_unshield_ai_content` undoes it).

    The privacy denylist replaces whole values by key name, and its defaults name the prompt / response keys
    (they date from when Warden never stored conversations). A project that stores them (`store_ai_content`)
    wants the text, so those keys skip the denylist; everything inside still goes through the pattern rules
    (e-mails, cards, phones, custom rules) and through the denylist for any other key it contains."""
    return _rename_keys(payload, lambda k: f"{_SHIELD}{_SHIELDED_KEYS.index(k)}" if k in AI_CONTENT_KEYS else None)


def _unshield_ai_content(payload) -> None:
    def back(key: str):
        if not key.startswith(_SHIELD):
            return None
        index = key[len(_SHIELD) :]
        return _SHIELDED_KEYS[int(index)] if index.isdigit() and int(index) < len(_SHIELDED_KEYS) else None

    _rename_keys(payload, back)


def scrub(ctx, kind: str, payload: dict) -> None:
    """Run the payload scrubbers (DropEvent propagates), then put back the numbers of span data: the scrubbers
    only need to rewrite strings, and numeric ids (a Luhn-valid 15-digit `thread.id`), token counts or sizes must
    not become `[tarjeta]` / `[telefono]`. Denylisted keys stay filtered, except the AI conversation of a project
    that stores it (see `_shield_ai_content`)."""
    shielded = _shield_ai_content(payload) if stores_ai_content(ctx.project) else 0
    saved = _numeric_paths(payload)
    try:
        run_payload_scrubbers(ctx, kind, payload)
    finally:
        if shielded:
            _unshield_ai_content(payload)
    _restore_numbers(payload, saved)


def handle_transaction_item(ctx, item) -> None:
    """Envelope item handler registered for `transaction`."""
    if len(item.payload) > conf.max_transaction_size():
        raise PayloadTooLarge("La transacción supera el tamaño máximo permitido.")
    consume(ctx.project, 1)
    payload = _load(item)
    if payload is None:
        return
    scrub(ctx, "transaction", payload)  # DropEvent propagates: the core skips the item
    store_transaction(ctx.project, payload, client_ip=ctx.client_ip)


def handle_span_item(ctx, item) -> None:
    """Envelope item handler registered for `span` items: the gen_ai spans that sentry-python moves out of a
    transaction (same envelope, v2 container with `sentry.segment.id`) and standalone spans (e.g. browser INP).

    Spans of a stored transaction are attached to it and do not count against the rate limit (the transaction
    did); the others count as one transaction."""
    if len(item.payload) > conf.max_transaction_size():
        raise PayloadTooLarge("La transacción supera el tamaño máximo permitido.")
    payload = _load(item)
    if payload is None:
        return
    scrub(ctx, item.type, payload)
    store_standalone_spans(
        ctx.project, payload, envelope_headers=ctx.envelope_headers, on_standalone=lambda: consume(ctx.project, 1)
    )


# --- storage ----------------------------------------------------------------------------------


def _span_rows(project: Project, spans: list[NormalizedSpan], txn: Transaction | None) -> list[Span]:
    return [
        Span(
            project=project,
            transaction=txn,
            trace_id=s.trace_id,
            span_id=s.span_id,
            parent_span_id=s.parent_span_id,
            op=s.op,
            category=s.category,
            description=s.description,
            group_hash=s.group_hash,
            normalized=s.normalized,
            status=s.status,
            start_timestamp=to_datetime(s.start),
            duration_ms=round(s.duration_ms, 3),
            data=s.data,
            measurements=s.measurements,
            segment_id=s.segment_id if txn is None else "",
        )
        for s in spans
    ]


def _vital_rows(project: Project, normalized: NormalizedTransaction) -> list[WebVitalSample]:
    rows = []
    for name, measurement in normalized.measurements.items():
        if name in VITALS:
            rows.append(
                WebVitalSample(
                    project=project,
                    page=normalized.name,
                    name=name,
                    value=measurement["value"],
                    timestamp=to_datetime(normalized.end),
                    environment=normalized.environment,
                    release=normalized.release,
                    trace_id=normalized.trace_id,
                )
            )
    return rows


def _tag_rows(project: Project, txn: Transaction, normalized: NormalizedTransaction) -> list[TransactionTag]:
    seen = set()
    rows = []
    for key, value in normalized.explicit_tags:
        key, value = str(key)[:64], str(value)[:200]
        if not key or (key, value) in seen:
            continue
        seen.add((key, value))
        rows.append(TransactionTag(project=project, transaction=txn, key=key, value=value, timestamp=txn.timestamp))
        if len(rows) >= MAX_INDEXED_TAGS:
            break
    return rows


def _gen_ai_rows(project: Project, txn: Transaction, calls: list[genai.GenAiCall]) -> list[GenAiSpan]:
    return [
        GenAiSpan(
            project=project,
            transaction=txn,
            trace_id=c.span.trace_id,
            span_id=c.span.span_id,
            kind=c.kind,
            operation=c.operation,
            op=c.span.op,
            model=c.model,
            agent_name=c.agent_name,
            tool_name=c.tool_name,
            within_agent=c.within_agent,
            within_tool=c.within_tool,
            input_tokens=c.usage.input,
            output_tokens=c.usage.output,
            cached_tokens=c.usage.cached,
            cache_write_tokens=c.usage.cache_write,
            reasoning_tokens=c.usage.reasoning,
            total_tokens=c.usage.total,
            counts_tokens=c.counts_tokens,
            status=c.span.status,
            is_failure=c.is_failure,
            duration_ms=round(c.span.duration_ms, 3),
            timestamp=to_datetime(c.span.start),
            environment=txn.environment,
            release=txn.release,
        )
        for c in calls
    ]


def _run_rows(project: Project, txn: Transaction, runs: list[genai.Run]) -> list[AgentRun]:
    # Errors already linked to this trace (they usually arrive before the transaction, which is sent at the end).
    linked = list(ErrorTraceLink.objects.filter(trace_id=txn.trace_id).values_list("span_id", flat=True))
    rows = []
    for run in runs:
        members = set(run.span_ids)
        rows.append(
            AgentRun(
                project=project,
                transaction=txn,
                trace_id=txn.trace_id,
                span_id=run.span_id,
                kind=run.kind,
                name=run.name,
                transaction_name=txn.name,
                timestamp=to_datetime(run.start),
                duration_ms=round(run.duration_ms, 3),
                status=run.status,
                is_failure=run.is_failure,
                error_count=sum(1 for span_id in linked if span_id in members),
                llm_calls=run.llm_calls,
                tool_calls=run.tool_calls,
                input_tokens=run.usage.input,
                output_tokens=run.usage.output,
                cached_tokens=run.usage.cached,
                total_tokens=run.usage.total,
                llm_models=run.models,
                tools=run.tools,
                span_ids=run.span_ids,
                environment=txn.environment,
                release=txn.release,
            )
        )
    return rows


def stores_ai_content(project: Project) -> bool:
    """Whether this project keeps prompts and answers (on unless its settings turn it off)."""
    value = PerformanceSettings.objects.filter(project=project).values_list("store_ai_content", flat=True).first()
    return True if value is None else bool(value)


def store_transaction(
    project: Project, raw: dict, *, client_ip: str | None = None, now: datetime | None = None
) -> Transaction | None:
    """Normalize and store one (already scrubbed) transaction. Returns None when dropped (no timestamps or
    duplicate event_id)."""
    now = now or timezone.now()
    with ai_content(stores_ai_content(project)):
        normalized = normalize_transaction(raw, now=now, max_spans=conf.max_spans(), client_ip=client_ip)
    if normalized is None:
        logger.info("transaction without timestamps dropped (project %s)", project.pk)
        return None
    if Transaction.objects.filter(project=project, event_id=normalized.event_id).exists():
        return None
    # Spans of this transaction that arrived before it, stored standalone until now.
    adopted = [
        row
        for row in Span.objects.filter(project=project, trace_id=normalized.trace_id, transaction__isnull=True)
        if row.segment_id == normalized.span_id
    ]
    own_spans = list(normalized.spans)
    if adopted:
        normalized.spans = own_spans + [span_from_row(row) for row in adopted]
        normalized.breakdown = breakdown(normalized.spans, normalized.start, normalized.end)
    findings = find_n_plus_one(
        normalized.spans,
        min_repeats=conf.n_plus_one_min_repeats(),
        min_total_ms=conf.n_plus_one_min_duration_ms(),
    )
    calls, runs = genai.extract(normalized)
    try:
        with transaction.atomic():
            txn = Transaction.objects.create(
                project=project,
                event_id=normalized.event_id,
                trace_id=normalized.trace_id,
                span_id=normalized.span_id,
                parent_span_id=normalized.parent_span_id,
                name=normalized.name,
                source=normalized.source,
                op=normalized.op,
                status=normalized.status,
                is_failure=normalized.is_failure,
                start_timestamp=to_datetime(normalized.start),
                timestamp=to_datetime(normalized.end),
                duration_ms=round(normalized.duration_ms, 3),
                platform=normalized.platform,
                environment=normalized.environment,
                release=normalized.release,
                user_key=normalized.user_key,
                tags=normalized.tags,
                measurements=normalized.measurements,
                breakdown=normalized.breakdown,
                span_count=len(normalized.spans),
                spans_dropped=normalized.spans_dropped,
                data=normalized.data,
            )
            if adopted:
                Span.objects.filter(pk__in=[row.pk for row in adopted]).update(transaction=txn, segment_id="")
            Span.objects.bulk_create(_span_rows(project, own_spans, txn), batch_size=SPAN_BATCH)
            TransactionTag.objects.bulk_create(_tag_rows(project, txn, normalized))
            WebVitalSample.objects.bulk_create(_vital_rows(project, normalized))
            if calls:
                GenAiSpan.objects.bulk_create(_gen_ai_rows(project, txn, calls), batch_size=SPAN_BATCH)
            if runs:
                AgentRun.objects.bulk_create(_run_rows(project, txn, runs))
            for finding in findings:
                _record_n_plus_one(project, txn, finding)
    except IntegrityError:
        # Concurrent duplicate of the same event_id.
        return None
    return txn


def span_from_row(row: Span) -> NormalizedSpan:
    start = row.start_timestamp.timestamp()
    return NormalizedSpan(
        span_id=row.span_id,
        parent_span_id=row.parent_span_id,
        trace_id=row.trace_id,
        op=row.op,
        category=row.category,
        description=row.description,
        normalized=row.normalized,
        group_hash=row.group_hash,
        status=row.status,
        start=start,
        end=start + row.duration_ms / 1000,
        data=row.data or {},
        measurements=row.measurements,
        segment_id=row.segment_id,
    )


def rebuild_gen_ai(txn: Transaction) -> None:
    """Recompute the gen_ai spans, agent runs, span count and breakdown of a stored transaction from its spans."""
    spans = [span_from_row(row) for row in Span.objects.filter(transaction=txn)]
    start, end = txn.start_timestamp.timestamp(), txn.timestamp.timestamp()
    view = SimpleNamespace(
        spans=spans, span_id=txn.span_id, name=txn.name, start=start, duration_ms=txn.duration_ms, status=txn.status
    )
    calls, runs = genai.extract(view)
    GenAiSpan.objects.filter(transaction=txn).delete()
    AgentRun.objects.filter(transaction=txn).delete()
    if calls:
        GenAiSpan.objects.bulk_create(_gen_ai_rows(txn.project, txn, calls), batch_size=SPAN_BATCH)
    if runs:
        AgentRun.objects.bulk_create(_run_rows(txn.project, txn, runs))
    Transaction.objects.filter(pk=txn.pk).update(span_count=len(spans), breakdown=breakdown(spans, start, end))


def _attach(project: Project, txn: Transaction, spans: list[NormalizedSpan]) -> list[Span]:
    with transaction.atomic():
        existing = set(Span.objects.filter(transaction=txn).values_list("span_id", flat=True))
        new = [s for s in spans if s.span_id not in existing][: max(0, conf.max_spans() - len(existing))]
        rows = Span.objects.bulk_create(_span_rows(project, new, txn), batch_size=SPAN_BATCH)
        if rows:
            rebuild_gen_ai(txn)
    return rows


def store_standalone_spans(
    project: Project, payload: dict, *, envelope_headers: dict | None = None, on_standalone=None
) -> list[Span]:
    """Attach spans to their stored transaction (`segment_id`), or store them standalone; `on_standalone` is called
    once before storing standalone spans (the rate limit; it may raise)."""
    now = timezone.now()
    groups: dict[tuple[str, str], list[NormalizedSpan]] = {}
    with ai_content(stores_ai_content(project)):
        incoming = standalone_spans(payload, now=now)
    for span in incoming:
        groups.setdefault((span.trace_id, span.segment_id), []).append(span)
    stored: list[Span] = []
    spans: list[NormalizedSpan] = []
    for (trace_id, segment_id), group in groups.items():
        txn = None
        if segment_id:
            txn = (
                Transaction.objects.filter(project=project, trace_id=trace_id, span_id=segment_id)
                .select_related("project")
                .first()
            )
        if txn is not None:
            stored += _attach(project, txn, group)
        else:
            spans += group
    if not spans:
        return stored
    if on_standalone is not None:
        on_standalone()
    trace_header = (envelope_headers or {}).get("trace") or {}
    rows = _span_rows(project, spans, None)
    vitals = []
    for span, row in zip(spans, rows, strict=True):
        page = str(span.data.get("transaction") or trace_header.get("transaction") or span.description or "")[:200]
        environment = str(span.data.get("environment") or trace_header.get("environment") or "production")[:64]
        release = str(span.data.get("release") or trace_header.get("release") or "")[:250]
        for name, measurement in (span.measurements or {}).items():
            if name in VITALS:
                vitals.append(
                    WebVitalSample(
                        project=project,
                        page=page or "<sin nombre>",
                        name=name,
                        value=measurement["value"],
                        timestamp=row.start_timestamp,
                        environment=environment,
                        release=release,
                        trace_id=span.trace_id,
                    )
                )
    with transaction.atomic():
        Span.objects.bulk_create(rows, batch_size=SPAN_BATCH)
        WebVitalSample.objects.bulk_create(vitals)
    return stored + rows


# --- N+1 performance issues -----------------------------------------------------------------------


def issue_fingerprint(kind: str, transaction_name: str, group_hash: str) -> str:
    return hashlib.sha1(f"{kind}\x00{transaction_name}\x00{group_hash}".encode()).hexdigest()


def _record_n_plus_one(project: Project, txn: Transaction, finding: NPlusOneFinding) -> PerformanceIssue:
    kind = PerformanceIssue.KIND_N_PLUS_ONE
    fingerprint = issue_fingerprint(kind, txn.name, finding.group_hash)
    data = {
        "op": finding.op,
        "query": finding.query,
        "example": finding.example[:1000],
        "groupHash": finding.group_hash,
        "parentSpanId": finding.parent_span_id,
        "repeats": finding.repeats,
        "durationMs": finding.duration_ms,
    }
    issues = PerformanceIssue.objects.filter(project=project, fingerprint=fingerprint)
    issue = issues.select_for_update().first()
    if issue is None:
        try:
            with transaction.atomic():
                issue = PerformanceIssue.objects.create(
                    project=project,
                    kind=kind,
                    fingerprint=fingerprint,
                    transaction_name=txn.name,
                    title=finding.query[:300],
                    first_seen=txn.timestamp,
                    last_seen=txn.timestamp,
                    last_trace_id=txn.trace_id,
                    last_event_id=txn.event_id,
                    data=data,
                )
        except IntegrityError:
            issue = issues.select_for_update().get()
        else:
            _add_sample(issue, txn, finding)
            return issue
    updates = {
        "times_seen": F("times_seen") + 1,
        "last_trace_id": txn.trace_id,
        "last_event_id": txn.event_id,
        "data": data,
    }
    if txn.timestamp > issue.last_seen:
        updates["last_seen"] = txn.timestamp
    if issue.status == PerfIssueStatus.RESOLVED:
        updates.update(status=PerfIssueStatus.UNRESOLVED, resolved_at=None)  # regression
    issues.update(**updates)
    _add_sample(issue, txn, finding)
    return issue


def _add_sample(issue: PerformanceIssue, txn: Transaction, finding: NPlusOneFinding) -> None:
    PerformanceIssueSample.objects.create(
        issue=issue,
        transaction=txn,
        repeats=finding.repeats,
        duration_ms=finding.duration_ms,
        timestamp=txn.timestamp,
        span_ids=finding.span_ids,
    )


# --- errors <-> traces ------------------------------------------------------------------------------


def link_error_event(ctx, stored) -> None:
    """Event-stored hook: index error events by `contexts.trace.trace_id` (and count them on stored agent runs)."""
    event = stored.event
    trace = ((event.data or {}).get("contexts") or {}).get("trace") or {}
    trace_id = _id(trace.get("trace_id"), _HEX32)
    if not trace_id:
        return
    span_id = _id(trace.get("span_id"), _HEX16) or ""
    _, created = ErrorTraceLink.objects.update_or_create(
        event=event, defaults={"project_id": event.project_id, "trace_id": trace_id, "span_id": span_id}
    )
    if created and span_id:
        for run_id, span_ids in AgentRun.objects.filter(trace_id=trace_id).values_list("pk", "span_ids"):
            if span_id in (span_ids or []):
                AgentRun.objects.filter(pk=run_id).update(error_count=F("error_count") + 1)
