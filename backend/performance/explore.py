"""Trazabilidad: one feed of everything that ran in a project, and the whole scenario of one item in one response.

- `GET …/performance/activity` — recent operations (transactions, AI or not) and errors that have no stored
  transaction, newest first, with a plain status (ok / error). Cursor pagination with `before=<iso timestamp>`.
  Filters: `q` (name contains), `status=ok|error`, `kind=ai|normal|error`, `environment`, `period`,
  `feedback=negative` (AI operations with a thumbs-down). AI operations carry an `ai` summary (agents, models,
  tokens, calls, opinions), so the list says as much as the old IA page did.
- `GET …/performance/activity/operations/{eventId}` — the scenario of one operation: its trace (every project the
  caller can see), the AI runs inside it, the errors with their full detail and quality suggestions, the logs
  written during it and the session replays that include it.
- `GET …/performance/activity/errors/{eventId}` — the same shape for an error without a transaction.

The page built on these never has to leave to another screen: everything about an operation comes together.
"""

from datetime import timedelta

from django.db.models import Exists, OuterRef, Q
from django.utils.dateparse import parse_datetime
from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import APIView

from issues.models import Event
from issues.search import METHOD_ANNOTATION, TagMatches
from issues.views import event_detail
from warden.api import bad_request, get_project, int_param, iso, visible_projects

from . import scores
from .models import AgentRun, ErrorTraceLink, Transaction
from .trace import build_trace
from .views import Window

MAX_SCENARIO_ERRORS = 10
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
MAX_SCENARIO_LOGS = 300
STATUSES = {"ok", "error"}
KINDS = {"ai", "normal", "error"}


def _ai_summaries(project, txns: list[Transaction]) -> dict[int, dict]:
    """{transaction pk: what its AI runs did} for the AI operations of one page of the list."""
    ids = [t.pk for t in txns if getattr(t, "is_ai", False)]
    if not ids:
        return {}
    negative = set(
        scores.negative_trace_ids(project)
        .filter(trace_id__in=[t.trace_id for t in txns])
        .values_list("trace_id", flat=True)
    )
    out: dict[int, dict] = {}
    for run in AgentRun.objects.filter(transaction_id__in=ids).order_by("timestamp"):
        s = out.setdefault(
            run.transaction_id,
            {
                "runId": run.pk,
                "agents": [],
                "models": [],
                "llmCalls": 0,
                "toolCalls": 0,
                "totalTokens": 0,
                "negative": run.trace_id in negative,
            },
        )
        if run.kind == "agent" and run.name not in s["agents"]:
            s["agents"].append(run.name)
        s["models"] += [m for m in (run.llm_models or []) if m not in s["models"]]
        s["llmCalls"] += run.llm_calls
        s["toolCalls"] += run.tool_calls
        s["totalTokens"] += run.total_tokens
    return out


def _method_of(txn: Transaction) -> str | None:
    for key, value in txn.tags or []:
        if key == "http.method":
            return str(value).upper()
    first = txn.name.split(" ", 1)[0]
    return first if first in HTTP_METHODS and " " in txn.name else None


def _event_method(event: Event) -> str | None:
    request = (event.data or {}).get("request")
    method = request.get("method") if isinstance(request, dict) else None
    return str(method).upper() if isinstance(method, str) and method else None


def _operation_item(txn: Transaction, error_counts: dict[str, int], ai: dict | None = None) -> dict:
    errors = error_counts.get(txn.trace_id, 0)
    failed = txn.is_failure or errors > 0 or bool(getattr(txn, "ai_failed", False))
    return {
        "type": "operation",
        "id": txn.event_id,
        "traceId": txn.trace_id,
        "name": txn.name,
        "op": txn.op,
        "kind": "ai" if txn.is_ai else "normal",
        "status": "error" if failed else "ok",
        "rawStatus": txn.status,
        "durationMs": txn.duration_ms,
        "timestamp": iso(txn.start_timestamp),
        "errorCount": errors,
        "environment": txn.environment,
        "release": txn.release or None,
        "method": _method_of(txn),
        "ai": ai,
    }


def _error_item(event: Event) -> dict:
    return {
        "type": "error",
        "id": event.event_id,
        "issueId": event.issue_id,
        "name": event.title,
        "kind": "error",
        "status": "error",
        "level": event.level,
        "method": _event_method(event),
        "timestamp": iso(event.timestamp),
        "environment": event.environment,
        "release": event.release or None,
    }


class ActivityView(APIView):
    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        params = request.query_params
        status = params.get("status") or ""
        kind = params.get("kind") or ""
        if status and status not in STATUSES:
            raise bad_request("Estado inválido (usa ok o error).")
        if kind and kind not in KINDS:
            raise bad_request("Tipo inválido (usa ai, normal o error).")
        limit = int_param(request, "limit", 40, 1, 100)
        before = None
        if params.get("before"):
            before = parse_datetime(params["before"])
            if before is None:
                raise bad_request("`before` debe ser una fecha ISO.")
        q = (params.get("q") or "").strip()[:200]
        window = Window(request, project)
        environment = params.get("environment") or ""

        items: list[dict] = []
        negative_only = params.get("feedback") == "negative"
        method = (params.get("method") or "").upper()
        if method and method not in HTTP_METHODS:
            raise bad_request("Método inválido (usa GET, POST, PUT, PATCH, DELETE…).")
        if kind != "error":
            traces_with_errors = ErrorTraceLink.objects.filter(project=project).values("trace_id")
            runs = AgentRun.objects.filter(transaction=OuterRef("pk"))
            txns = window.qs.annotate(
                is_ai=Exists(runs), ai_failed=Exists(runs.filter(Q(is_failure=True) | Q(error_count__gt=0)))
            )
            if q:
                txns = txns.filter(name__icontains=q)
            if kind == "ai":
                txns = txns.filter(is_ai=True)
            elif kind == "normal":
                txns = txns.filter(is_ai=False)
            failed = Q(is_failure=True) | Q(ai_failed=True) | Q(trace_id__in=traces_with_errors)
            if status == "error":
                txns = txns.filter(failed)
            elif status == "ok":
                txns = txns.exclude(failed)
            if negative_only:
                txns = txns.filter(trace_id__in=scores.negative_trace_ids(project))
            if method:
                # The SDK reports the method; a name such as "POST /api/checkout" also says it.
                txns = txns.filter(Q(TagMatches("http.method", method)) | Q(name__startswith=f"{method} "))
            if before:
                txns = txns.filter(start_timestamp__lt=before)
            rows = list(txns.order_by("-start_timestamp", "-id")[: limit + 1])
            counts: dict[str, int] = {}
            for trace_id in ErrorTraceLink.objects.filter(
                project=project, trace_id__in={t.trace_id for t in rows}
            ).values_list("trace_id", flat=True):
                counts[trace_id] = counts.get(trace_id, 0) + 1
            ai = _ai_summaries(project, rows)
            items += [_operation_item(t, counts, ai.get(t.pk)) for t in rows]

        if kind in ("", "error") and status != "ok" and not negative_only:
            # Errors whose trace has no stored transaction here (not traced, or sampled out).
            traced = ErrorTraceLink.objects.filter(
                project=project, trace_id__in=Transaction.objects.filter(project=project).values("trace_id")
            ).values("event_id")
            events = Event.objects.filter(project=project, timestamp__gte=window.start, timestamp__lte=window.end)
            events = events.exclude(pk__in=traced)
            if environment:
                events = events.filter(environment=environment)
            if q:
                events = events.filter(title__icontains=q)
            if method:
                events = events.annotate(**METHOD_ANNOTATION).filter(_http_method=method)
            if before:
                events = events.filter(timestamp__lt=before)
            items += [_error_item(e) for e in events.order_by("-timestamp", "-id")[: limit + 1]]

        items.sort(key=lambda i: i["timestamp"], reverse=True)
        more = len(items) > limit
        items = items[:limit]
        return Response({"results": items, "next": items[-1]["timestamp"] if more and items else None})


def _error_detail(event: Event) -> dict:
    detail = event_detail(event, None, None)
    detail["projectSlug"] = event.project.slug
    detail["shortId"] = event.issue.short_id_display if event.issue_id else None
    detail["issueStatus"] = event.issue.status if event.issue_id else None
    return detail


def _logs(projects, trace_id: str) -> list[dict]:
    from logs.models import LogEntry

    rows = (
        LogEntry.objects.filter(project__in=projects, trace_id=trace_id)
        .select_related("project")
        .order_by("timestamp", "id")[:MAX_SCENARIO_LOGS]
    )
    return [
        {
            "id": row.pk,
            "timestamp": iso(row.timestamp),
            "severity": row.severity,
            "body": row.body,
            "spanId": row.span_id or None,
            "projectSlug": row.project.slug,
        }
        for row in rows
    ]


def _replays(projects, trace_id: str, start, end) -> list[dict]:
    from replays.models import Replay

    margin = timedelta(hours=1)
    rows = Replay.objects.filter(
        project__in=projects, started_at__lte=end + margin, finished_at__gte=start - margin
    ).select_related("project")[:500]
    return [
        {
            "replayId": r.replay_id,
            "projectSlug": r.project.slug,
            "startedAt": iso(r.started_at),
            "finishedAt": iso(r.finished_at),
            "url": r.url,
            "errorCount": r.error_count,
        }
        for r in rows
        if trace_id in (r.trace_ids or [])
    ][:5]


def scenario(membership, project, trace_id: str, focus: dict) -> dict:
    projects = visible_projects(membership)
    trace = build_trace(membership, trace_id) if trace_id else None
    links = (
        list(
            ErrorTraceLink.objects.filter(trace_id=trace_id, project__in=projects)
            .select_related("event", "event__issue", "event__project")
            .order_by("event__timestamp")[:MAX_SCENARIO_ERRORS]
        )
        if trace_id
        else []
    )
    runs = (
        list(AgentRun.objects.filter(trace_id=trace_id, project__in=projects).select_related("project"))
        if trace_id
        else []
    )
    logs = _logs(projects, trace_id) if trace_id else []
    replays = []
    if trace is not None:
        start, end = parse_datetime(trace["startTimestamp"]), parse_datetime(trace["timestamp"])
        replays = _replays(projects, trace_id, start, end)
    return {
        "focus": focus,
        "traceId": trace_id or None,
        "trace": trace,
        "runs": [
            {
                "id": r.pk,
                "projectSlug": r.project.slug,
                "name": r.name,
                "spanId": r.span_id,
                "isFailure": r.is_failure or r.error_count > 0,
                "llmCalls": r.llm_calls,
                "toolCalls": r.tool_calls,
                "totalTokens": r.total_tokens,
                "durationMs": r.duration_ms,
            }
            for r in runs
        ],
        "errors": [{**_error_detail(link.event), "spanId": link.span_id or None} for link in links],
        "logs": logs,
        "replays": replays,
    }


class AiContentView(APIView):
    """`GET …/performance/ai/content?trace=&span=`: what was said in one AI step (prompt, answer, tool arguments
    and result), when the project stores it. `{stored, content}`; `content` is null when the SDK sent none."""

    def get(self, request, org, project):
        membership, project = get_project(request, org, project)
        trace_id = _clean_id(request.query_params.get("trace") or "")
        span_id = (request.query_params.get("span") or "").lower()
        if len(trace_id) != 32 or len(span_id) != 16:
            raise bad_request("Faltan `trace` y `span`.")
        from .ingestion import stores_ai_content
        from .models import Span

        span = Span.objects.filter(project__in=visible_projects(membership), trace_id=trace_id, span_id=span_id).first()
        if span is None:
            raise exceptions.NotFound("Paso no encontrado. Puede que ya se haya borrado por retención.")
        content = (span.data or {}).get("_ai")
        return Response(
            {"stored": stores_ai_content(span.project), "content": content if isinstance(content, dict) else None}
        )


def _clean_id(value: str) -> str:
    return value.replace("-", "").lower()


class OperationScenarioView(APIView):
    def get(self, request, org, project, event_id):
        membership, project = get_project(request, org, project)
        txn = Transaction.objects.filter(project=project, event_id=_clean_id(event_id)).first()
        if txn is None:
            raise exceptions.NotFound("Operación no encontrada. Puede que ya se haya borrado por retención.")
        focus = {"type": "operation", "id": txn.event_id, "name": txn.name, "spanId": txn.span_id}
        return Response(scenario(membership, project, txn.trace_id, focus))


class ErrorScenarioView(APIView):
    def get(self, request, org, project, event_id):
        membership, project = get_project(request, org, project)
        event = (
            Event.objects.filter(project=project, event_id=_clean_id(event_id))
            .select_related("issue", "project")
            .first()
        )
        if event is None:
            raise exceptions.NotFound("Error no encontrado. Puede que ya se haya borrado por retención.")
        link = ErrorTraceLink.objects.filter(event=event).first()
        focus = {"type": "error", "id": event.event_id, "name": event.title}
        data = scenario(membership, project, link.trace_id if link else "", focus)
        if not any(e["eventId"] == event.event_id for e in data["errors"]):
            data["errors"].insert(0, {**_error_detail(event), "spanId": link.span_id if link else None})
        return Response(data)
