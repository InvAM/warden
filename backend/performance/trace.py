"""Trace assembly: every transaction, span and error of one trace across the organization's projects that the
caller may see (`warden.api.visible_projects`). Data from other projects is left out entirely (not counted), so a
trace can look partial to members without access to every project."""

from issues.models import Event
from warden.api import iso, visible_projects

from .models import ErrorTraceLink, Span, Transaction

MAX_TRANSACTIONS = 200
MAX_SPANS = 10_000
MAX_STANDALONE = 500
MAX_ERRORS = 200


def transaction_summary(txn: Transaction) -> dict:
    data = txn.data or {}
    contexts = data.get("contexts") or {}
    request = data.get("request") or {}
    return {
        "eventId": txn.event_id,
        "projectId": txn.project_id,
        "projectSlug": txn.project.slug,
        "name": txn.name,
        "op": txn.op,
        "status": txn.status,
        "isFailure": txn.is_failure,
        "traceId": txn.trace_id,
        "spanId": txn.span_id,
        "parentSpanId": txn.parent_span_id or None,
        "startTimestamp": iso(txn.start_timestamp),
        "timestamp": iso(txn.timestamp),
        "durationMs": txn.duration_ms,
        "platform": txn.platform,
        "environment": txn.environment,
        "release": txn.release or None,
        "user": data.get("user"),
        "tags": txn.tags,
        "measurements": txn.measurements,
        "breakdown": txn.breakdown,
        "spanCount": txn.span_count,
        "spansDropped": txn.spans_dropped,
        "request": {"url": request.get("url"), "method": request.get("method")} if request else None,
        "contexts": {k: v for k, v in contexts.items() if k in {"trace", "browser", "os", "runtime", "device", "app"}},
        "sdk": data.get("sdk"),
    }


def span_dict(span: Span, txn_event_ids: dict[int, str], project_slugs: dict[int, str]) -> dict:
    return {
        "spanId": span.span_id,
        "parentSpanId": span.parent_span_id or None,
        "transactionEventId": txn_event_ids.get(span.transaction_id) if span.transaction_id else None,
        "projectSlug": project_slugs.get(span.project_id),
        "op": span.op,
        "description": span.description,
        "status": span.status or None,
        "startTimestamp": iso(span.start_timestamp),
        "durationMs": span.duration_ms,
        "data": {k: v for k, v in (span.data or {}).items() if k != "_ai"},
        "measurements": span.measurements,
    }


def error_dict(event: Event, span_id: str) -> dict:
    issue = event.issue
    return {
        "eventId": event.event_id,
        "issueId": issue.pk,
        "shortId": issue.short_id_display,
        "projectSlug": event.project.slug,
        "title": event.title,
        "culprit": issue.culprit,
        "level": event.level,
        "timestamp": iso(event.timestamp),
        "spanId": span_id or None,
    }


def _with_profiles(items: list[dict], txns: list[Transaction]) -> list[dict]:
    """`profileId` of each transaction when the profiling app recorded one (link "Ver perfil")."""
    try:
        from profiling.models import Profile
    except ImportError:  # pragma: no cover - profiling app not installed
        return items
    pairs = {(t.project_id, t.event_id) for t in txns}
    found = {}
    if pairs:
        rows = Profile.objects.filter(
            project_id__in={p for p, _ in pairs}, transaction_id__in={e for _, e in pairs}
        ).values_list("project_id", "transaction_id", "profile_id")
        found = {(p, e): pid for p, e, pid in rows if (p, e) in pairs}
    for item in items:
        item["profileId"] = found.get((item["projectId"], item["eventId"]))
    return items


def build_trace(membership, trace_id: str) -> dict | None:
    projects = visible_projects(membership)
    txns = list(
        Transaction.objects.filter(trace_id=trace_id, project__in=projects)
        .select_related("project")
        .order_by("start_timestamp")[: MAX_TRANSACTIONS + 1]
    )
    truncated = len(txns) > MAX_TRANSACTIONS
    txns = txns[:MAX_TRANSACTIONS]
    txn_ids = {t.pk: t.event_id for t in txns}
    slugs = {t.project_id: t.project.slug for t in txns}

    spans = list(Span.objects.filter(transaction_id__in=list(txn_ids)).order_by("start_timestamp")[: MAX_SPANS + 1])
    standalone = list(
        Span.objects.filter(trace_id=trace_id, transaction__isnull=True, project__in=projects)
        .select_related("project")
        .order_by("start_timestamp")[:MAX_STANDALONE]
    )
    truncated = truncated or len(spans) > MAX_SPANS
    spans = spans[:MAX_SPANS]
    for span in standalone:
        slugs[span.project_id] = span.project.slug

    links = list(
        ErrorTraceLink.objects.filter(trace_id=trace_id, project__in=projects)
        .select_related("event", "event__issue", "event__project", "project")
        .order_by("event__timestamp")[:MAX_ERRORS]
    )
    if not txns and not standalone and not links:
        return None

    times = (
        [t.start_timestamp for t in txns]
        + [s.start_timestamp for s in standalone]
        + [link.event.timestamp for link in links]
    )
    ends = [t.timestamp for t in txns] + [link.event.timestamp for link in links]
    start, end = min(times), max(ends + times)
    project_map = {t.project_id: t.project for t in txns}
    project_map.update({s.project_id: s.project for s in standalone})
    project_map.update({link.project_id: link.project for link in links})
    return {
        "traceId": trace_id,
        "startTimestamp": iso(start),
        "timestamp": iso(end),
        "durationMs": round((end - start).total_seconds() * 1000, 3),
        "projects": [
            {"id": p.pk, "slug": p.slug, "name": p.name, "platform": p.platform}
            for p in sorted(project_map.values(), key=lambda p: p.name)
        ],
        "transactions": _with_profiles([transaction_summary(t) for t in txns], txns),
        "spans": [span_dict(s, txn_ids, slugs) for s in spans + standalone],
        "errors": [error_dict(link.event, link.span_id) for link in links],
        "truncated": truncated,
    }


def trace_meta(membership, trace_id: str) -> dict | None:
    """Small summary for the "Traza" card of an error event."""
    projects = visible_projects(membership)
    txns = Transaction.objects.filter(trace_id=trace_id, project__in=projects)
    count = txns.count()
    errors = ErrorTraceLink.objects.filter(trace_id=trace_id, project__in=projects).count()
    if not count and not errors:
        return {"traceId": trace_id, "transactionCount": 0, "errorCount": 0, "root": None, "durationMs": None}
    root = txns.filter(parent_span_id="").select_related("project").order_by("start_timestamp").first()
    root = root or txns.select_related("project").order_by("start_timestamp").first()
    duration = None
    if count:
        first = txns.order_by("start_timestamp").values_list("start_timestamp", flat=True).first()
        last = txns.order_by("-timestamp").values_list("timestamp", flat=True).first()
        duration = round((last - first).total_seconds() * 1000, 3)
    return {
        "traceId": trace_id,
        "transactionCount": count,
        "errorCount": errors,
        "root": {
            "name": root.name,
            "op": root.op,
            "projectSlug": root.project.slug,
            "durationMs": root.duration_ms,
            "eventId": root.event_id,
        }
        if root
        else None,
        "durationMs": duration,
    }
