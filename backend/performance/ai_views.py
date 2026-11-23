"""Web API of the "IA" page: agent runs, LLM calls and token usage per project (tokens only, never money).

Every endpoint takes `period` (1h, 24h, 7d, 14d), `environment`, `release` and repeated `tag=key:value` filters
(transaction tags such as `store_id`). Prompt / response content is never stored, so it is never returned.

The same views serve the token API `/api/0/projects/{org}/{project}/ai/...` (see `sentryapi.ai`), which only
swaps how the project is resolved (`AiProjectView.resolve`) and adds web links; `daily_usage` backs its
`ai/usage` endpoint.
"""

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta

from django.db.models import Avg, Count, Q, QuerySet, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from warden.api import bad_request, get_project, iso, paginate, visible_projects

from . import genai, scores, stats
from .genai import KIND_EMBEDDING, KIND_LLM, KIND_TOOL
from .models import AgentRun, ErrorTraceLink, GenAiSpan, RunScore, ScoreSource, Span, TransactionTag
from .views import parse_tag_filters, tag_filtered

MAX_SERIES_GROUPS = 6
OTHERS = "otros"
RUN_SORTS = {
    "recent": ("-timestamp", "-id"),
    "slowest": ("-duration_ms", "-id"),
    "tokens": ("-total_tokens", "-id"),
}


class AiFilters:
    def __init__(self, request, project):
        period = request.query_params.get("period") or stats.DEFAULT_PERIOD
        if period not in stats.PERIODS:
            raise bad_request("Periodo inválido (usa 1h, 24h, 7d o 14d).")
        self.period = period
        self.start, self.end, self.seconds, self.bucket = stats.window(period, timezone.now())
        self.project = project
        self.environment = request.query_params.get("environment") or ""
        self.release = request.query_params.get("release") or ""
        self.tags = parse_tag_filters(request)
        self.agent = (request.query_params.get("agent") or "").strip()

    def _apply(self, qs: QuerySet) -> QuerySet:
        qs = qs.filter(project=self.project, timestamp__gte=self.start)
        if self.environment:
            qs = qs.filter(environment=self.environment)
        if self.release:
            qs = qs.filter(release=self.release)
        return tag_filtered(qs, self.project, self.tags, field="transaction_id")

    def runs(self) -> QuerySet:
        qs = self._apply(AgentRun.objects.all())
        return qs.filter(name=self.agent) if self.agent else qs

    def calls(self) -> QuerySet:
        qs = self._apply(GenAiSpan.objects.all())
        if self.agent:
            qs = qs.filter(Q(within_agent=self.agent) | Q(agent_name=self.agent))
        return qs

    def meta(self) -> dict:
        return {"period": self.period, "start": iso(self.start), "end": iso(self.end), "bucketSeconds": self.bucket}


def _ms(value) -> float | None:
    return None if value is None else round(float(value), 3)


def _tokens(prefix: str = "") -> dict:
    counted = Q(counts_tokens=True)
    return {
        "input_tokens": Sum(f"{prefix}input_tokens", filter=counted, default=0),
        "output_tokens": Sum(f"{prefix}output_tokens", filter=counted, default=0),
        "cached_tokens": Sum(f"{prefix}cached_tokens", filter=counted, default=0),
        "total_tokens": Sum(f"{prefix}total_tokens", filter=counted, default=0),
    }


def _token_dict(row: dict) -> dict:
    return {
        "inputTokens": row.get("input_tokens") or 0,
        "outputTokens": row.get("output_tokens") or 0,
        "cachedTokens": row.get("cached_tokens") or 0,
        "totalTokens": row.get("total_tokens") or 0,
    }


class AiProjectView(APIView):
    """Base of the IA views: resolves the project of the URL for the session web API."""

    def resolve(self, request, org: str, project: str):
        """(project, projects the caller may see) — the latter scopes the errors linked to a run."""
        membership, project = get_project(request, org, project)
        return project, visible_projects(membership)

    def extra(self, project, run: AgentRun | None = None) -> dict:
        """Fields added to responses (the token API adds web links); nothing for the web API."""
        return {}


class AiOverviewView(AiProjectView):
    def get(self, request, org, project):
        project, _ = self.resolve(request, org, project)
        filters = AiFilters(request, project)
        runs = filters.runs()
        calls = filters.calls()

        run_row = runs.aggregate(
            runs=Count("id"),
            failed=Count("id", filter=Q(is_failure=True) | Q(error_count__gt=0)),
            with_errors=Count("id", filter=Q(error_count__gt=0)),
            avg=Avg("duration_ms"),
        )
        run_pcts = stats.grouped_percentiles(runs, None, "duration_ms", (0.5, 0.95))[None]
        call_row = calls.aggregate(
            llm_calls=Count("id", filter=Q(kind=KIND_LLM)),
            tool_calls=Count("id", filter=Q(kind=KIND_TOOL)),
            **_tokens(),
        )
        totals = {
            "runs": run_row["runs"],
            "failedRuns": run_row["failed"],
            "runsWithErrors": run_row["with_errors"],
            "llmCalls": call_row["llm_calls"],
            "toolCalls": call_row["tool_calls"],
            **_token_dict(call_row),
            "avgDurationMs": _ms(run_row["avg"]),
            "p50DurationMs": _ms(run_pcts["p50"]),
            "p95DurationMs": _ms(run_pcts["p95"]),
            "scores": _score_totals(project, runs),
        }
        return Response(
            {
                **filters.meta(),
                "totals": totals,
                "models": _models(calls),
                "tools": _tools(calls),
                "agents": _agents(runs),
                **self.extra(project),
            }
        )


def _score_totals(project, runs: QuerySet) -> dict:
    """Opinions about the runs of the window: how many runs got one, and how many got a thumbs down."""
    scored = RunScore.objects.filter(project=project, trace_id__in=runs.values("trace_id"))
    row = scored.aggregate(
        count=Count("id"),
        negative=Count("id", filter=Q(value__lt=scores.NEGATIVE_BELOW)),
        average=Avg("value"),
    )
    return {
        "count": row["count"],
        "negative": row["negative"],
        "positive": row["count"] - row["negative"],
        "average": round(row["average"], 3) if row["average"] is not None else None,
        "scoredRuns": runs.filter(trace_id__in=scored.values("trace_id")).count() if row["count"] else 0,
        "negativeRuns": runs.filter(trace_id__in=scores.negative_trace_ids(project)).count() if row["negative"] else 0,
    }


def _models(calls: QuerySet) -> list[dict]:
    llm = calls.filter(kind__in=[KIND_LLM, KIND_EMBEDDING])
    rows = list(
        llm.order_by()
        .values("model")
        .annotate(
            calls=Count("id"),
            failures=Count("id", filter=Q(is_failure=True)),
            avg=Avg("duration_ms"),
            **_tokens(),
        )
        .order_by("-total_tokens", "-calls")[:50]
    )
    p95 = stats.grouped_percentiles(llm, "model", "duration_ms", (0.95,))
    return [
        {
            "model": r["model"] or None,
            "calls": r["calls"],
            "failures": r["failures"],
            **_token_dict(r),
            "avgMs": _ms(r["avg"]),
            "p95Ms": _ms(p95.get(r["model"], {}).get("p95")),
        }
        for r in rows
    ]


def _tools(calls: QuerySet) -> list[dict]:
    tools = calls.filter(kind=KIND_TOOL)
    rows = list(
        tools.order_by()
        .values("tool_name")
        .annotate(calls=Count("id"), failures=Count("id", filter=Q(is_failure=True)), avg=Avg("duration_ms"))
        .order_by("-calls")[:50]
    )
    names = [r["tool_name"] for r in rows]
    p95 = stats.grouped_percentiles(tools.filter(tool_name__in=names), "tool_name", "duration_ms", (0.95,))
    inside = {
        r["within_tool"]: r
        for r in calls.filter(within_tool__in=names)
        .order_by()
        .values("within_tool")
        .annotate(**_tokens(), llm_calls=Count("id", filter=Q(kind=KIND_LLM)))
    }
    return [
        {
            "tool": r["tool_name"] or None,
            "calls": r["calls"],
            "failures": r["failures"],
            "avgMs": _ms(r["avg"]),
            "p95Ms": _ms(p95.get(r["tool_name"], {}).get("p95")),
            # Tokens of the LLM calls made inside the tool.
            "llmCallsInside": (inside.get(r["tool_name"]) or {}).get("llm_calls", 0),
            **_token_dict(inside.get(r["tool_name"]) or {}),
        }
        for r in rows
    ]


def _agents(runs: QuerySet) -> list[dict]:
    rows = list(
        runs.order_by()
        .values("name", "kind")
        .annotate(
            runs=Count("id"),
            failures=Count("id", filter=Q(is_failure=True) | Q(error_count__gt=0)),
            avg=Avg("duration_ms"),
            llm_calls=Sum("llm_calls", default=0),
            tool_calls=Sum("tool_calls", default=0),
            input_tokens=Sum("input_tokens", default=0),
            output_tokens=Sum("output_tokens", default=0),
            cached_tokens=Sum("cached_tokens", default=0),
            total_tokens=Sum("total_tokens", default=0),
        )
        .order_by("-runs")[:50]
    )
    p95 = stats.grouped_percentiles(runs, "name", "duration_ms", (0.95,))
    return [
        {
            "name": r["name"],
            "kind": r["kind"],
            "runs": r["runs"],
            "failures": r["failures"],
            "llmCalls": r["llm_calls"],
            "toolCalls": r["tool_calls"],
            **_token_dict(r),
            "avgMs": _ms(r["avg"]),
            "p95Ms": _ms(p95.get(r["name"], {}).get("p95")),
        }
        for r in rows
    ]


class AiSeriesView(AiProjectView):
    """Tokens (and calls) per bucket, split by model, tool (tokens inside the tool) or agent."""

    GROUPS = {"model": "model", "tool": "within_tool", "agent": "within_agent"}

    def get(self, request, org, project):
        project, _ = self.resolve(request, org, project)
        filters = AiFilters(request, project)
        group_by = request.query_params.get("groupBy") or "model"
        if group_by not in self.GROUPS:
            raise bad_request("Agrupación inválida (usa model, tool o agent).")
        field = self.GROUPS[group_by]
        calls = filters.calls().filter(counts_tokens=True)
        if group_by != "model":
            calls = calls.exclude(**{field: ""})
        top = [
            r[field]
            for r in calls.order_by()
            .values(field)
            .annotate(t=Sum("total_tokens", default=0))
            .order_by("-t")[:MAX_SERIES_GROUPS]
        ]
        n = filters.seconds // filters.bucket
        rows = (
            calls.order_by()
            .annotate(bucket=stats.bucket_expression("timestamp", filters.start, filters.bucket))
            .values("bucket", field)
            .annotate(
                total=Sum("total_tokens", default=0),
                input=Sum("input_tokens", default=0),
                output=Sum("output_tokens", default=0),
                n=Count("id"),
            )
        )
        tokens = [defaultdict(int) for _ in range(n)]
        io = [{"input": 0, "output": 0, "calls": 0} for _ in range(n)]
        for row in rows:
            if row["bucket"] is None or not 0 <= int(row["bucket"]) < n:
                continue
            i = int(row["bucket"])
            name = row[field] if row[field] in top else OTHERS
            tokens[i][name or "(sin modelo)"] += row["total"]
            io[i]["input"] += row["input"]
            io[i]["output"] += row["output"]
            io[i]["calls"] += row["n"]
        groups = [g or "(sin modelo)" for g in top]
        if any(OTHERS in t for t in tokens):
            groups.append(OTHERS)
        points = [
            {
                "t": iso(filters.start + timedelta(seconds=i * filters.bucket)),
                "tokens": dict(tokens[i]),
                "inputTokens": io[i]["input"],
                "outputTokens": io[i]["output"],
                "calls": io[i]["calls"],
            }
            for i in range(n)
        ]
        return Response({**filters.meta(), "groupBy": group_by, "groups": groups, "points": points})


def run_dict(run: AgentRun, tags: dict[int, list] | None = None, score_summary: dict | None = None) -> dict:
    return {
        "id": run.pk,
        "traceId": run.trace_id,
        "spanId": run.span_id,
        "kind": run.kind,
        "name": run.name,
        "transaction": run.transaction_name,
        "transactionEventId": run.transaction.event_id,
        "timestamp": iso(run.timestamp),
        "durationMs": run.duration_ms,
        "status": run.status or None,
        "isFailure": run.is_failure,
        "errorCount": run.error_count,
        "llmCalls": run.llm_calls,
        "toolCalls": run.tool_calls,
        "inputTokens": run.input_tokens,
        "outputTokens": run.output_tokens,
        "cachedTokens": run.cached_tokens,
        "totalTokens": run.total_tokens,
        "models": run.llm_models,
        "tools": run.tools,
        "environment": run.environment,
        "release": run.release or None,
        "tags": (tags or {}).get(run.transaction_id, []),
        "scores": (score_summary or {}).get(run.trace_id) or scores.empty_summary(),
    }


def _tags_of(transaction_ids: list[int]) -> dict[int, list]:
    out: dict[int, list] = defaultdict(list)
    for txn_id, key, value in TransactionTag.objects.filter(transaction_id__in=transaction_ids).values_list(
        "transaction_id", "key", "value"
    ):
        out[txn_id].append([key, value])
    return out


class AiRunListView(AiProjectView):
    def get(self, request, org, project):
        project, _ = self.resolve(request, org, project)
        filters = AiFilters(request, project)
        qs = filters.runs()
        sort = request.query_params.get("sort") or "recent"
        if sort not in RUN_SORTS:
            raise bad_request("Orden inválido (usa recent, slowest o tokens).")
        if request.query_params.get("failed") in {"1", "true"}:
            qs = qs.filter(Q(is_failure=True) | Q(error_count__gt=0))
        if request.query_params.get("feedback") == "negative":
            qs = qs.filter(trace_id__in=scores.negative_trace_ids(project))
        total = qs.count()
        page, limit, offset, pages = paginate(request, total)
        rows = list(qs.select_related("transaction").order_by(*RUN_SORTS[sort])[offset : offset + limit])
        tags = _tags_of([r.transaction_id for r in rows])
        summary = scores.summaries(project, [r.trace_id for r in rows])
        return Response(
            {
                **filters.meta(),
                "results": [{**run_dict(r, tags, summary), **self.extra(project, r)} for r in rows],
                "total": total,
                "page": page,
                "pages": pages,
                **self.extra(project),
            }
        )


MAX_RUN_STEPS = 500


def _finish_reason(value) -> str | None:
    """`gen_ai.response.finish_reasons` arrives as a list, a JSON-ish string or a scalar; first reason only."""
    if isinstance(value, list | tuple):
        value = value[0] if value else None
    if value is None:
        return None
    text = str(value).strip().strip("[]").split(",")[0].strip().strip("\"'")
    return text[:32] or None


def _number(value) -> float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _flag(value) -> bool | None:
    return value if isinstance(value, bool) else None


def _ttft_ms(value) -> float | None:
    """Time to first token: the SDKs send seconds."""
    seconds = _number(value)
    return None if seconds is None or seconds < 0 else round(seconds * 1000, 1)


def run_steps(run: AgentRun, calls: list[GenAiSpan]) -> dict:
    """Every span of a run as a tree the IA page draws: what ran, in what order, inside what, how long, and how it
    ended. AI spans carry their model / tool / agent and tokens; other spans (HTTP, database…) their description,
    which already went through the privacy scrubbing at ingestion. No prompt or response content exists to return.

    A "transaction" run has no span of its own (its root is the transaction), so a synthetic root step stands in.
    Steps whose parent is outside the run hang from the root. Capped at `MAX_RUN_STEPS` (earliest first)."""
    members = set(run.span_ids or [])
    by_call = {c.span_id: c for c in calls}
    spans = [
        s
        for s in Span.objects.filter(transaction_id=run.transaction_id).order_by("start_timestamp", "id")
        if s.span_id in members
    ]
    truncated = len(spans) > MAX_RUN_STEPS
    spans = spans[:MAX_RUN_STEPS]
    root_id = run.span_id
    ids = {s.span_id for s in spans} | {root_id}
    start = run.timestamp
    steps = []
    if run.kind == "transaction" or root_id not in {s.span_id for s in spans}:
        steps.append(
            {
                "spanId": root_id,
                "parentSpanId": None,
                "kind": "request",
                "op": run.transaction.op or "transaction",
                "label": run.transaction_name or run.name,
                "offsetMs": 0.0,
                "durationMs": run.duration_ms,
                "status": run.status or None,
                "isFailure": run.transaction.is_failure,
            }
        )
    for span in spans:
        call = by_call.get(span.span_id)
        data = span.data or {}
        parent = span.parent_span_id if span.parent_span_id in ids and span.span_id != root_id else None
        if parent is None and span.span_id != root_id:
            parent = root_id
        step = {
            "spanId": span.span_id,
            "parentSpanId": parent,
            "kind": call.kind if call else (span.category or "other"),
            "op": span.op,
            "label": (
                (call.model or call.tool_name or call.agent_name or call.operation) if call else span.description[:200]
            )
            or span.op,
            "offsetMs": round(max(0.0, (span.start_timestamp - start).total_seconds() * 1000), 3),
            "durationMs": span.duration_ms,
            "status": span.status or None,
            "isFailure": (call.is_failure if call else genai.is_failure_status(span.status)),
        }
        if call:
            step.update(
                {
                    "model": call.model or None,
                    "tool": call.tool_name or None,
                    "agent": call.agent_name or None,
                    "operation": call.operation or None,
                    "inputTokens": call.input_tokens,
                    "outputTokens": call.output_tokens,
                    "cachedTokens": call.cached_tokens,
                    "reasoningTokens": call.reasoning_tokens,
                    "totalTokens": call.total_tokens,
                    "countsTokens": call.counts_tokens,
                    "finishReason": _finish_reason(data.get("gen_ai.response.finish_reasons")),
                    "ttftMs": _ttft_ms(data.get("gen_ai.response.time_to_first_token")),
                    "streaming": _flag(data.get("gen_ai.response.streaming")),
                    "temperature": _number(data.get("gen_ai.request.temperature")),
                }
            )
        steps.append(step)
    return {"steps": steps, "stepsTruncated": truncated, "rootSpanId": root_id}


class AiRunDetailView(AiProjectView):
    def get(self, request, org, project, run_id):
        project, visible = self.resolve(request, org, project)
        run = AgentRun.objects.filter(project=project, pk=run_id).select_related("transaction").first()
        if run is None:
            raise exceptions.NotFound("Ejecución no encontrada.")
        members = set(run.span_ids or [])
        calls = [
            c
            for c in GenAiSpan.objects.filter(transaction_id=run.transaction_id).order_by("timestamp", "id")
            if c.span_id in members
        ]
        links = [
            link
            for link in ErrorTraceLink.objects.filter(trace_id=run.trace_id, project__in=visible)
            .select_related("event", "event__project")
            .order_by("event__timestamp")[:200]
            if link.span_id in members
        ]
        return Response(
            {
                **run_dict(run, _tags_of([run.transaction_id]), scores.summaries(project, [run.trace_id])),
                "scoreList": run_scores(project, run, request.user),
                "calls": [
                    {
                        "spanId": c.span_id,
                        "kind": c.kind,
                        "operation": c.operation,
                        "op": c.op,
                        "model": c.model or None,
                        "agent": c.agent_name or None,
                        "tool": c.tool_name or None,
                        "withinTool": c.within_tool or None,
                        "timestamp": iso(c.timestamp),
                        "durationMs": c.duration_ms,
                        "status": c.status or None,
                        "isFailure": c.is_failure,
                        "inputTokens": c.input_tokens,
                        "outputTokens": c.output_tokens,
                        "cachedTokens": c.cached_tokens,
                        "totalTokens": c.total_tokens,
                        "countsTokens": c.counts_tokens,
                    }
                    for c in calls
                ],
                "errors": [
                    {
                        "eventId": link.event.event_id,
                        "issueId": link.event.issue_id,
                        "projectSlug": link.event.project.slug,
                        "title": link.event.title,
                        "level": link.event.level,
                        "timestamp": iso(link.event.timestamp),
                        "spanId": link.span_id or None,
                    }
                    for link in links
                ],
                **run_steps(run, calls),
                **self.extra(project, run),
            }
        )


def run_scores(project, run: AgentRun, user) -> list[dict]:
    """Opinions about this run: about the whole trace, or about one of the run's own spans."""
    members = set(run.span_ids or [])
    rows = (
        RunScore.objects.filter(project=project, trace_id=run.trace_id)
        .select_related("author")
        .order_by("-updated_at", "-id")[:200]
    )
    return [scores.score_dict(s, user) for s in rows if not s.span_id or s.span_id in members]


class AiRunScoreView(AiProjectView):
    """The team's review of a run (thumbs up / down and a note): one per member and run, sent again to change it."""

    def post(self, request, org, project, run_id):
        project, _ = self.resolve(request, org, project)
        run = AgentRun.objects.filter(project=project, pk=run_id).first()
        if run is None:
            raise exceptions.NotFound("Ejecución no encontrada.")
        try:
            value = scores.parse_value(request.data.get("value"))
            span_id = scores.normalize_span_id(request.data.get("spanId"))
        except scores.ScoreError as exc:
            raise bad_request(exc.detail) from None
        if span_id and span_id not in set(run.span_ids or []):
            raise bad_request("Ese paso no pertenece a esta ejecución.")
        comment = str(request.data.get("comment") or "").replace(chr(0), "").strip()[: scores.MAX_COMMENT]
        now = timezone.now()
        score, _ = RunScore.objects.update_or_create(
            project=project,
            trace_id=run.trace_id,
            span_id=span_id,
            source=ScoreSource.TEAM,
            author=request.user,
            defaults={"name": scores.TEAM_NAME, "value": value, "comment": comment, "updated_at": now},
            create_defaults={
                "name": scores.TEAM_NAME,
                "value": value,
                "comment": comment,
                "environment": run.environment,
                "created_at": now,
                "updated_at": now,
            },
        )
        return Response(scores.score_dict(score, request.user), status=status.HTTP_201_CREATED)


class AiRunScoreDetailView(AiProjectView):
    def delete(self, request, org, project, run_id, score_id):
        project, _ = self.resolve(request, org, project)
        run = AgentRun.objects.filter(project=project, pk=run_id).first()
        score = RunScore.objects.filter(project=project, pk=score_id).first()
        if run is None or score is None or score.trace_id != run.trace_id:
            raise exceptions.NotFound("Opinión no encontrada.")
        if score.source != ScoreSource.TEAM or score.author_id != request.user.pk:
            raise exceptions.PermissionDenied("Solo puedes borrar tu propia revisión.")
        score.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- daily usage (token API `ai/usage`) --------------------------------------------------------

MAX_USAGE_DAYS = 92
DEFAULT_USAGE_DAYS = 14


def _date_param(request, name: str) -> date | None:
    raw = (request.query_params.get(name) or "").strip()
    if not raw:
        return None
    try:
        if len(raw) != 10:
            raise ValueError
        return date.fromisoformat(raw)
    except ValueError:
        raise bad_request(f"Fecha `{name}` inválida (usa AAAA-MM-DD).") from None


def usage_range(request) -> tuple[date, date]:
    """Inclusive UTC day range of `start` / `end` (default: the last 14 days ending today)."""
    start, end = _date_param(request, "start"), _date_param(request, "end")
    if end is None:
        today = timezone.now().astimezone(UTC).date()
        end = today if start is None else max(start, today)
    if start is None:
        start = end - timedelta(days=DEFAULT_USAGE_DAYS - 1)
    if start > end:
        raise bad_request("`start` no puede ser posterior a `end`.")
    if (end - start).days + 1 > MAX_USAGE_DAYS:
        raise bad_request(f"El rango no puede superar {MAX_USAGE_DAYS} días.")
    return start, end


def daily_usage(project, start: date, end: date, environment: str = "") -> list[dict]:
    """Per UTC day: run counts and durations, call counts, tokens per model (cached tokens are part of
    `inputTokens`, as sentry-sdk reports them) and runs per agent. Days without activity are omitted."""
    since = datetime.combine(start, time.min, tzinfo=UTC)
    until = datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC)
    window = {"project": project, "timestamp__gte": since, "timestamp__lt": until}
    if environment:
        window["environment"] = environment
    day = TruncDate("timestamp", tzinfo=UTC)
    runs = AgentRun.objects.filter(**window).annotate(day=day)
    calls = GenAiSpan.objects.filter(**window).annotate(day=day)
    failed = Q(is_failure=True) | Q(error_count__gt=0)

    days: dict[date, dict] = {}

    def entry(d: date) -> dict:
        if d not in days:
            days[d] = {
                "date": d.isoformat(),
                "runs": 0,
                "failedRuns": 0,
                "runsWithErrors": 0,
                "avgDurationMs": None,
                "p95DurationMs": None,
                "llmCalls": 0,
                "toolCalls": 0,
                "failedCalls": 0,
                "models": [],
                "agents": [],
            }
        return days[d]

    p95 = stats.grouped_percentiles(runs, "day", "duration_ms", (0.95,))
    for r in (
        runs.order_by()
        .values("day")
        .annotate(
            n=Count("id"),
            failed=Count("id", filter=failed),
            with_errors=Count("id", filter=Q(error_count__gt=0)),
            avg=Avg("duration_ms"),
        )
    ):
        e = entry(r["day"])
        e.update(
            runs=r["n"],
            failedRuns=r["failed"],
            runsWithErrors=r["with_errors"],
            avgDurationMs=_ms(r["avg"]),
            p95DurationMs=_ms(p95.get(r["day"], {}).get("p95")),
        )
    for r in (
        calls.order_by()
        .values("day")
        .annotate(
            llm=Count("id", filter=Q(kind=KIND_LLM)),
            tool=Count("id", filter=Q(kind=KIND_TOOL)),
            failed=Count("id", filter=Q(kind__in=[KIND_LLM, KIND_EMBEDDING, KIND_TOOL], is_failure=True)),
        )
    ):
        e = entry(r["day"])
        e.update(llmCalls=r["llm"], toolCalls=r["tool"], failedCalls=r["failed"])

    # Every span whose tokens count (also agent spans without LLM children) so the per-model sums match the totals.
    counted = Q(counts_tokens=True)
    llm = Q(kind__in=[KIND_LLM, KIND_EMBEDDING])
    for r in (
        calls.filter(llm | counted)
        .order_by()
        .values("day", "model")
        .annotate(
            n=Count("id", filter=llm),
            failures=Count("id", filter=llm & Q(is_failure=True)),
            input_tokens=Sum("input_tokens", filter=counted, default=0),
            output_tokens=Sum("output_tokens", filter=counted, default=0),
            cached_tokens=Sum("cached_tokens", filter=counted, default=0),
            cache_write_tokens=Sum("cache_write_tokens", filter=counted, default=0),
            reasoning_tokens=Sum("reasoning_tokens", filter=counted, default=0),
            total_tokens=Sum("total_tokens", filter=counted, default=0),
        )
        .order_by("day", "-total_tokens", "-n", "model")
    ):
        entry(r["day"])["models"].append(
            {
                "model": r["model"] or None,
                "calls": r["n"],
                "failures": r["failures"],
                **_token_dict(r),
                "cacheWriteTokens": r["cache_write_tokens"] or 0,
                "reasoningTokens": r["reasoning_tokens"] or 0,
            }
        )
    for r in (
        runs.order_by()
        .values("day", "name", "kind")
        .annotate(n=Count("id"), failures=Count("id", filter=failed))
        .order_by("day", "-n", "name")
    ):
        entry(r["day"])["agents"].append(
            {"name": r["name"], "kind": r["kind"], "runs": r["n"], "failures": r["failures"]}
        )
    return [days[d] for d in sorted(days)]
