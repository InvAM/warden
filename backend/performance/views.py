"""Web API of the performance feature (session auth; members read, admins change settings).

Project endpoints live under `/api/orgs/{org}/projects/{project}/performance/...`; traces are org-wide
(`/api/orgs/{org}/traces/{trace_id}`) and only include projects the caller can see.
"""

import re
from collections import Counter, defaultdict
from datetime import timedelta

from django.db.models import Avg, Count, Max, Q, Sum
from django.db.models.fields.json import KeyTextTransform
from django.utils import timezone
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from warden.api import bad_request, get_membership, get_project, iso, paginate

from . import conf, stats
from .models import (
    PerfIssueStatus,
    PerformanceIssue,
    PerformanceSettings,
    Span,
    Transaction,
    TransactionTag,
    WebVitalSample,
)
from .trace import build_trace, trace_meta, transaction_summary

TRACE_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
SORT_KEYS = {"name", "count", "tpm", "avg", "p50", "p75", "p95", "failureRate", "apdex", "users", "lastSeen"}
QUERY_SORTS = {"total": "-total", "count": "-count", "avg": "-avg", "max": "-max", "perTransaction": "-per_txn"}

# Google's Web Vitals thresholds (good <= first, poor > second). App start has no standard thresholds.
VITAL_THRESHOLDS = {
    "lcp": (2500, 4000),
    "fcp": (1800, 3000),
    "cls": (0.1, 0.25),
    "inp": (200, 500),
    "fid": (100, 300),
    "ttfb": (800, 1800),
}
VITAL_ORDER = ["lcp", "fcp", "cls", "inp", "ttfb", "fid", "app_start_cold", "app_start_warm"]
VITAL_UNITS = {"cls": ""}  # everything else is in milliseconds


# --- helpers -------------------------------------------------------------------------------------


def performance_settings(project) -> PerformanceSettings:
    found = PerformanceSettings.objects.filter(project=project).first()
    return found or PerformanceSettings(project=project)


def _period(request) -> str:
    period = request.query_params.get("period") or stats.DEFAULT_PERIOD
    if period not in stats.PERIODS:
        raise bad_request("Periodo inválido (usa 1h, 24h, 7d o 14d).")
    return period


def _apdex_threshold(request, project) -> int:
    raw = request.query_params.get("apdexThreshold")
    if raw:
        try:
            value = int(raw)
        except ValueError:
            raise bad_request("Umbral de Apdex inválido.") from None
        if not 1 <= value <= 600_000:
            raise bad_request("Umbral de Apdex inválido.")
        return value
    return performance_settings(project).apdex_threshold_ms


MAX_TAG_FILTERS = 5


def parse_tag_filters(request) -> list[tuple[str, str]]:
    """Repeated `tag=key:value` query params (e.g. `tag=store_id:tienda-42`)."""
    out = []
    for raw in request.query_params.getlist("tag")[:MAX_TAG_FILTERS]:
        key, sep, value = raw.partition(":")
        if not sep or not key.strip():
            raise bad_request("Filtro de etiqueta inválido (usa clave:valor).")
        out.append((key.strip()[:64], value.strip()[:200]))
    return out


def tag_filtered(qs, project, tags: list[tuple[str, str]], field: str = "id"):
    """Keep rows whose transaction has every `(key, value)` tag (indexed in `TransactionTag`)."""
    for key, value in tags:
        matching = TransactionTag.objects.filter(project=project, key=key, value=value).values("transaction_id")
        qs = qs.filter(**{f"{field}__in": matching})
    return qs


class Window:
    """Filtered transactions of a project for the requested period/environment/release."""

    def __init__(self, request, project, *, name_required: bool = False):
        self.period = _period(request)
        self.now = timezone.now()
        self.start, self.end, self.seconds, self.bucket = stats.window(self.period, self.now)
        self.minutes = self.seconds / 60
        self.environment = request.query_params.get("environment") or ""
        self.release = request.query_params.get("release") or ""
        self.name = request.query_params.get("transaction") or ""
        if name_required and not self.name:
            raise bad_request("Falta el parámetro `transaction`.")
        qs = Transaction.objects.filter(project=project, timestamp__gte=self.start)
        if self.environment:
            qs = qs.filter(environment=self.environment)
        if self.release:
            qs = qs.filter(release=self.release)
        if self.name:
            qs = qs.filter(name=self.name)
        query = (request.query_params.get("query") or "").strip()
        if query:
            qs = qs.filter(name__icontains=query[:200])
        self.qs = tag_filtered(qs, project, parse_tag_filters(request))

    def meta(self) -> dict:
        return {"period": self.period, "start": iso(self.start), "end": iso(self.end), "bucketSeconds": self.bucket}


def _sample(txn: Transaction) -> dict:
    data = txn.data or {}
    user = data.get("user") or {}
    return {
        "eventId": txn.event_id,
        "traceId": txn.trace_id,
        "name": txn.name,
        "op": txn.op,
        "status": txn.status,
        "isFailure": txn.is_failure,
        "durationMs": txn.duration_ms,
        "timestamp": iso(txn.timestamp),
        "environment": txn.environment,
        "release": txn.release or None,
        "user": user.get("email") or user.get("username") or user.get("id") or user.get("ip_address"),
        "spanCount": txn.span_count,
        "breakdown": txn.breakdown,
    }


# --- transactions -------------------------------------------------------------------------------


class TransactionListView(APIView):
    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        window = Window(request, project)
        threshold = _apdex_threshold(request, project)
        groups = stats.transaction_groups(window.qs, threshold, window.minutes)
        sort = request.query_params.get("sort") or "count"
        if sort not in SORT_KEYS:
            raise bad_request("Orden inválido.")
        descending = (request.query_params.get("order") or ("asc" if sort == "name" else "desc")) != "asc"
        present = [g for g in groups if g.get(sort) is not None]
        missing = [g for g in groups if g.get(sort) is None]
        present.sort(key=lambda g: g[sort], reverse=descending)
        groups = present + missing
        page, limit, offset, pages = paginate(request, len(groups), default_limit=50, max_limit=200)
        results = groups[offset : offset + limit]
        for item in results:
            item["lastSeen"] = iso(item["lastSeen"])
        return Response(
            {
                **window.meta(),
                "apdexThreshold": threshold,
                "totals": stats.overall_stats(window.qs, threshold, window.minutes),
                "results": results,
                "total": len(groups),
                "page": page,
                "pages": pages,
            }
        )


class SeriesView(APIView):
    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        window = Window(request, project)
        points = stats.time_series(window.qs, window.start, window.seconds, window.bucket)
        for point in points:
            point["t"] = iso(point["t"])
        return Response({**window.meta(), "points": points})


class SummaryView(APIView):
    SAMPLE = 1000  # transactions used for breakdown, span groups and tags

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        window = Window(request, project, name_required=True)
        threshold = _apdex_threshold(request, project)
        qs = window.qs
        if not qs.exists():
            exists = Transaction.objects.filter(project=project, name=window.name).exists()
            if not exists:
                raise exceptions.NotFound("Transacción no encontrada.")
        recent = list(qs.order_by("-timestamp").values_list("id", "breakdown", "duration_ms", "tags")[: self.SAMPLE])
        ids = [r[0] for r in recent]
        return Response(
            {
                **window.meta(),
                "name": window.name,
                "op": qs.values_list("op", flat=True).first(),
                "apdexThreshold": threshold,
                "stats": stats.overall_stats(qs, threshold, window.minutes),
                "histogram": stats.histogram(qs),
                "slowest": [_sample(t) for t in qs.order_by("-duration_ms")[:10]],
                "statuses": [
                    {"status": r["status"], "count": r["c"]}
                    for r in qs.order_by().values("status").annotate(c=Count("id")).order_by("-c")
                ],
                "breakdown": _breakdown(recent),
                "spanGroups": _span_groups(ids),
                "tags": _tag_summary([r[3] for r in recent]),
                "sampleSize": len(recent),
            }
        )


def _breakdown(rows) -> list[dict]:
    """Average ms per op category over the sampled transactions, with its share of the average duration."""
    if not rows:
        return []
    totals: dict[str, float] = defaultdict(float)
    for _, breakdown, _, _ in rows:
        for category, ms in (breakdown or {}).items():
            if isinstance(ms, (int, float)):
                totals[category] += ms
    n = len(rows)
    avg_duration = sum(r[2] for r in rows) / n
    out = [
        {
            "op": category,
            "avgMs": round(total / n, 3),
            "share": round(total / n / avg_duration, 4) if avg_duration else None,
        }
        for category, total in totals.items()
    ]
    return sorted(out, key=lambda r: -r["avgMs"])


def _span_groups(transaction_ids: list[int], limit: int = 25) -> list[dict]:
    if not transaction_ids:
        return []
    n = len(transaction_ids)
    rows = (
        Span.objects.filter(transaction_id__in=transaction_ids)
        .order_by()
        .values("group_hash")
        .annotate(
            op=Max("op"),
            normalized=Max("normalized"),
            description=Max("description"),
            count=Count("id"),
            transactions=Count("transaction", distinct=True),
            avg=Avg("duration_ms"),
            total=Sum("duration_ms"),
        )
        .order_by("-total")[:limit]
    )
    return [
        {
            "groupHash": r["group_hash"],
            "op": r["op"],
            "description": (r["normalized"] or r["description"] or "")[:500],
            "count": r["count"],
            "transactions": r["transactions"],
            "perTransaction": round(r["count"] / r["transactions"], 2) if r["transactions"] else None,
            "avgMs": round(r["avg"], 3),
            "totalMs": round(r["total"], 3),
            "avgPerTransactionMs": round(r["total"] / n, 3),
        }
        for r in rows
    ]


def _tag_summary(tag_lists, max_keys: int = 12, top: int = 5) -> list[dict]:
    counters: dict[str, Counter] = defaultdict(Counter)
    for tags in tag_lists:
        for pair in tags or []:
            if isinstance(pair, list) and len(pair) == 2 and pair[0] not in {"transaction"}:
                counters[pair[0]][pair[1]] += 1
    keys = sorted(counters, key=lambda k: -sum(counters[k].values()))[:max_keys]
    return [
        {
            "key": key,
            "total": sum(counters[key].values()),
            "topValues": [{"value": v, "count": c} for v, c in counters[key].most_common(top)],
        }
        for key in keys
    ]


class SamplesView(APIView):
    """Paginated transactions (events) of the project, e.g. one transaction name ordered by duration."""

    SORTS = {
        "-duration": "-duration_ms",
        "duration": "duration_ms",
        "-timestamp": "-timestamp",
        "timestamp": "timestamp",
    }

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        window = Window(request, project)
        qs = window.qs
        sort = request.query_params.get("sort") or "-timestamp"
        if sort not in self.SORTS:
            raise bad_request("Orden inválido.")
        if request.query_params.get("failures") in {"1", "true"}:
            qs = qs.filter(is_failure=True)
        total = qs.count()
        page, limit, offset, pages = paginate(request, total)
        rows = qs.order_by(self.SORTS[sort], "-id")[offset : offset + limit]
        return Response({"results": [_sample(t) for t in rows], "total": total, "page": page, "pages": pages})


class TransactionEventView(APIView):
    """One transaction with its spans (used by the trace view for transactions without a visible trace)."""

    def get(self, request, org, project, event_id):
        _, project = get_project(request, org, project)
        txn = Transaction.objects.filter(project=project, event_id=event_id.replace("-", "").lower()).first()
        if txn is None:
            raise exceptions.NotFound("Transacción no encontrada.")
        return Response(transaction_summary(txn))


class FiltersView(APIView):
    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        since = timezone.now() - timedelta(days=conf.retention_days())
        qs = Transaction.objects.filter(project=project, timestamp__gte=since).order_by()
        environments = sorted(qs.values_list("environment", flat=True).distinct()[:100])
        releases = list(
            qs.exclude(release="")
            .values("release")
            .annotate(last=Max("timestamp"))
            .order_by("-last")
            .values_list("release", flat=True)[:100]
        )
        return Response({"environments": environments, "releases": releases})


class TagsView(APIView):
    """Explicit transaction tags of the period: `{keys: [{key, count}]}`, or with `key`, its top values."""

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        period = _period(request)
        start, _, _, _ = stats.window(period, timezone.now())
        qs = TransactionTag.objects.filter(project=project, timestamp__gte=start).order_by()
        key = (request.query_params.get("key") or "").strip()
        if key:
            values = qs.filter(key=key).values("value").annotate(count=Count("id")).order_by("-count", "value")[:100]
            return Response({"key": key, "values": [{"value": v["value"], "count": v["count"]} for v in values]})
        keys = qs.values("key").annotate(count=Count("id")).order_by("-count", "key")[:50]
        return Response({"keys": [{"key": k["key"], "count": k["count"]} for k in keys]})


# --- web vitals -----------------------------------------------------------------------------------


def vital_rating(name: str, value: float | None) -> str | None:
    if value is None or name not in VITAL_THRESHOLDS:
        return None
    good, poor = VITAL_THRESHOLDS[name]
    if value <= good:
        return "good"
    return "poor" if value > poor else "meh"


class VitalsView(APIView):
    MAX_PAGES = 50

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        period = _period(request)
        start, end, _, _ = stats.window(period, timezone.now())
        qs = WebVitalSample.objects.filter(project=project, timestamp__gte=start)
        environment = request.query_params.get("environment")
        release = request.query_params.get("release")
        if environment:
            qs = qs.filter(environment=environment)
        if release:
            qs = qs.filter(release=release)

        vitals = []
        for name in VITAL_ORDER:
            vqs = qs.filter(name=name)
            good, poor = VITAL_THRESHOLDS.get(name, (None, None))
            aggs = {"count": Count("id")}
            if good is not None:
                aggs.update(
                    good=Count("id", filter=Q(value__lte=good)),
                    meh=Count("id", filter=Q(value__gt=good, value__lte=poor)),
                    poor=Count("id", filter=Q(value__gt=poor)),
                )
            row = vqs.aggregate(**aggs)
            if not row["count"]:
                continue
            p75 = stats.grouped_percentiles(vqs, None, "value", (0.75,))[None]["p75"]
            vitals.append(
                {
                    "name": name,
                    "unit": VITAL_UNITS.get(name, "millisecond"),
                    "count": row["count"],
                    "p75": None if p75 is None else round(p75, 4),
                    "rating": vital_rating(name, p75),
                    "good": row.get("good"),
                    "meh": row.get("meh"),
                    "poor": row.get("poor"),
                    "thresholds": list(VITAL_THRESHOLDS[name]) if name in VITAL_THRESHOLDS else None,
                }
            )

        page_rows = list(qs.order_by().values("page").annotate(c=Count("id")).order_by("-c", "page")[: self.MAX_PAGES])
        page_names = [r["page"] for r in page_rows]
        pages = {
            name: {"page": name, "samples": r["c"], "vitals": {}} for name, r in zip(page_names, page_rows, strict=True)
        }
        for vital in vitals:
            name = vital["name"]
            vqs = qs.filter(name=name, page__in=page_names)
            counts = {r["page"]: r["c"] for r in vqs.order_by().values("page").annotate(c=Count("id"))}
            p75s = stats.grouped_percentiles(vqs, "page", "value", (0.75,))
            for page_name, values in p75s.items():
                if page_name in pages:
                    value = values["p75"]
                    pages[page_name]["vitals"][name] = {
                        "p75": None if value is None else round(value, 4),
                        "count": counts.get(page_name, 0),
                        "rating": vital_rating(name, value),
                    }
        return Response(
            {
                "period": period,
                "start": iso(start),
                "end": iso(end),
                "vitals": vitals,
                "pages": list(pages.values()),
            }
        )


# --- DB queries ------------------------------------------------------------------------------------


def _db_spans(request, project):
    period = _period(request)
    start, end, seconds, _ = stats.window(period, timezone.now())
    qs = Span.objects.filter(project=project, category="db", start_timestamp__gte=start, transaction__isnull=False)
    environment = request.query_params.get("environment")
    release = request.query_params.get("release")
    if environment:
        qs = qs.filter(transaction__environment=environment)
    if release:
        qs = qs.filter(transaction__release=release)
    return qs.exclude(normalized=""), {"period": period, "start": iso(start), "end": iso(end)}, seconds


class QueriesView(APIView):
    """DB spans grouped by normalized query (literals stripped): slowest, most frequent, most time consumed."""

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        qs, meta, seconds = _db_spans(request, project)
        sort = request.query_params.get("sort") or "total"
        if sort not in QUERY_SORTS:
            raise bad_request("Orden inválido.")
        query = (request.query_params.get("query") or "").strip()
        if query:
            qs = qs.filter(normalized__icontains=query[:200])
        rows = list(
            qs.order_by()
            .values("group_hash")
            .annotate(
                description=Max("normalized"),
                op=Max("op"),
                system=Max(KeyTextTransform("db.system", "data")),
                count=Count("id"),
                transactions=Count("transaction", distinct=True),
                total=Sum("duration_ms"),
                avg=Avg("duration_ms"),
                max=Max("duration_ms"),
            )
        )
        for row in rows:
            row["per_txn"] = row["count"] / row["transactions"] if row["transactions"] else 0
        key = QUERY_SORTS[sort].lstrip("-")
        rows.sort(key=lambda r: r[key] or 0, reverse=True)
        page, limit, offset, pages = paginate(request, len(rows), default_limit=50, max_limit=200)
        chosen = rows[offset : offset + limit]
        p95 = stats.grouped_percentiles(
            qs.filter(group_hash__in=[r["group_hash"] for r in chosen]),
            "group_hash",
            "duration_ms",
            (0.95,),
            order_field="-start_timestamp",
        )
        n_plus_one = set(
            PerformanceIssue.objects.filter(project=project)
            .exclude(status=PerfIssueStatus.IGNORED)
            .values_list("data__groupHash", flat=True)
        )
        return Response(
            {
                **meta,
                "results": [
                    {
                        "groupHash": r["group_hash"],
                        "description": r["description"],
                        "op": r["op"],
                        "system": r["system"],
                        "count": r["count"],
                        "transactions": r["transactions"],
                        "perTransaction": round(r["per_txn"], 2),
                        "cpm": round(r["count"] / (seconds / 60), 4),
                        "totalMs": round(r["total"], 3),
                        "avgMs": round(r["avg"], 3),
                        "maxMs": round(r["max"], 3),
                        "p95Ms": _round(p95.get(r["group_hash"], {}).get("p95")),
                        "nPlusOne": r["group_hash"] in n_plus_one,
                    }
                    for r in chosen
                ],
                "total": len(rows),
                "page": page,
                "pages": pages,
            }
        )


def _round(value):
    return None if value is None else round(float(value), 3)


class QueryDetailView(APIView):
    def get(self, request, org, project, group_hash):
        _, project = get_project(request, org, project)
        qs, meta, seconds = _db_spans(request, project)
        qs = qs.filter(group_hash=group_hash)
        row = qs.aggregate(
            description=Max("normalized"),
            op=Max("op"),
            system=Max(KeyTextTransform("db.system", "data")),
            count=Count("id"),
            transactions=Count("transaction", distinct=True),
            total=Sum("duration_ms"),
            avg=Avg("duration_ms"),
            max=Max("duration_ms"),
        )
        if not row["count"]:
            raise exceptions.NotFound("Consulta no encontrada en el periodo.")
        pcts = stats.grouped_percentiles(qs, None, "duration_ms", (0.5, 0.95), order_field="-start_timestamp")[None]
        by_txn = (
            qs.order_by()
            .values("transaction__name")
            .annotate(count=Count("id"), transactions=Count("transaction", distinct=True), total=Sum("duration_ms"))
            .order_by("-total")[:20]
        )
        slowest = qs.select_related("transaction").order_by("-duration_ms")[:10]
        return Response(
            {
                **meta,
                "groupHash": group_hash,
                "description": row["description"],
                "op": row["op"],
                "system": row["system"],
                "count": row["count"],
                "transactions": row["transactions"],
                "cpm": round(row["count"] / (seconds / 60), 4),
                "totalMs": round(row["total"], 3),
                "avgMs": round(row["avg"], 3),
                "maxMs": round(row["max"], 3),
                "p50Ms": _round(pcts["p50"]),
                "p95Ms": _round(pcts["p95"]),
                "byTransaction": [
                    {
                        "name": r["transaction__name"],
                        "count": r["count"],
                        "perTransaction": round(r["count"] / r["transactions"], 2) if r["transactions"] else None,
                        "totalMs": round(r["total"], 3),
                    }
                    for r in by_txn
                ],
                "slowest": [
                    {
                        "spanId": s.span_id,
                        "description": s.description[:1000],
                        "durationMs": s.duration_ms,
                        "timestamp": iso(s.start_timestamp),
                        "traceId": s.trace_id,
                        "transaction": s.transaction.name,
                        "transactionEventId": s.transaction.event_id,
                    }
                    for s in slowest
                ],
            }
        )


# --- performance issues ----------------------------------------------------------------------------


def _issue_dict(issue: PerformanceIssue) -> dict:
    data = issue.data or {}
    return {
        "id": issue.pk,
        "kind": issue.kind,
        "title": issue.title,
        "transaction": issue.transaction_name,
        "status": issue.status,
        "firstSeen": iso(issue.first_seen),
        "lastSeen": iso(issue.last_seen),
        "count": issue.times_seen,
        "lastTraceId": issue.last_trace_id or None,
        "lastEventId": issue.last_event_id or None,
        "op": data.get("op"),
        "example": data.get("example"),
        "groupHash": data.get("groupHash"),
        "repeats": data.get("repeats"),
        "durationMs": data.get("durationMs"),
    }


class PerfIssueListView(APIView):
    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        status = request.query_params.get("status") or PerfIssueStatus.UNRESOLVED
        qs = PerformanceIssue.objects.filter(project=project)
        if status != "all":
            if status not in PerfIssueStatus.values:
                raise bad_request("Estado inválido.")
            qs = qs.filter(status=status)
        total = qs.count()
        page, limit, offset, pages = paginate(request, total)
        rows = qs.order_by("-last_seen", "-id")[offset : offset + limit]
        counts = dict(
            PerformanceIssue.objects.filter(project=project).order_by().values_list("status").annotate(c=Count("id"))
        )
        return Response(
            {
                "results": [_issue_dict(i) for i in rows],
                "total": total,
                "page": page,
                "pages": pages,
                "counts": {s: counts.get(s, 0) for s in PerfIssueStatus.values},
            }
        )


class PerfIssueStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=PerfIssueStatus.values)


class PerfIssueDetailView(APIView):
    def _get(self, request, org, project, issue_id):
        _, project = get_project(request, org, project)
        issue = PerformanceIssue.objects.filter(project=project, pk=issue_id).first()
        if issue is None:
            raise exceptions.NotFound("Problema de rendimiento no encontrado.")
        return issue

    def _detail(self, issue: PerformanceIssue) -> dict:
        samples = issue.samples.select_related("transaction").order_by("-timestamp")[:20]
        return {
            **_issue_dict(issue),
            "resolvedAt": iso(issue.resolved_at),
            "parentSpanId": (issue.data or {}).get("parentSpanId"),
            "samples": [
                {
                    "eventId": s.transaction.event_id,
                    "traceId": s.transaction.trace_id,
                    "timestamp": iso(s.timestamp),
                    "repeats": s.repeats,
                    "durationMs": s.duration_ms,
                    "transactionDurationMs": s.transaction.duration_ms,
                    "environment": s.transaction.environment,
                    "release": s.transaction.release or None,
                    "spanIds": s.span_ids,
                }
                for s in samples
            ],
        }

    def get(self, request, org, project, issue_id):
        return Response(self._detail(self._get(request, org, project, issue_id)))

    def patch(self, request, org, project, issue_id):
        issue = self._get(request, org, project, issue_id)
        serializer = PerfIssueStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        issue.status = serializer.validated_data["status"]
        issue.resolved_at = timezone.now() if issue.status == PerfIssueStatus.RESOLVED else None
        issue.save(update_fields=["status", "resolved_at"])
        return Response(self._detail(issue))


# --- settings -----------------------------------------------------------------------------------------


class SettingsSerializer(serializers.Serializer):
    apdexThreshold = serializers.IntegerField(min_value=1, max_value=600_000, required=False)
    transactionRateLimitPerMinute = serializers.IntegerField(
        min_value=0, max_value=1_000_000, allow_null=True, required=False
    )
    storeAiContent = serializers.BooleanField(required=False)


def _settings_dict(obj: PerformanceSettings) -> dict:
    return {
        "apdexThreshold": obj.apdex_threshold_ms,
        "transactionRateLimitPerMinute": obj.transaction_rate_limit_per_minute,
        "storeAiContent": obj.store_ai_content,
        "defaultTransactionRateLimit": conf.default_rate_limit(),
        "retentionDays": conf.retention_days(),
        "maxSpansPerTransaction": conf.max_spans(),
        "nPlusOneMinRepeats": conf.n_plus_one_min_repeats(),
    }


class SettingsView(APIView):
    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        return Response(_settings_dict(performance_settings(project)))

    def put(self, request, org, project):
        _, project = get_project(request, org, project, min_role="admin")
        serializer = SettingsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        obj, _ = PerformanceSettings.objects.get_or_create(project=project)
        if "apdexThreshold" in data:
            obj.apdex_threshold_ms = data["apdexThreshold"]
        if "transactionRateLimitPerMinute" in data:
            obj.transaction_rate_limit_per_minute = data["transactionRateLimitPerMinute"]
        if "storeAiContent" in data:
            obj.store_ai_content = data["storeAiContent"]
        obj.save()
        return Response(_settings_dict(obj))

    patch = put


# --- traces (organization-wide) ------------------------------------------------------------------------


def _trace_id(value: str) -> str:
    if not TRACE_ID_RE.match(value or ""):
        raise exceptions.NotFound("Traza no encontrada.")
    return value.lower()


class TraceView(APIView):
    def get(self, request, org, trace_id):
        membership = get_membership(request, org)
        trace = build_trace(membership, _trace_id(trace_id))
        if trace is None:
            raise exceptions.NotFound("Traza no encontrada.")
        return Response(trace)


class TraceMetaView(APIView):
    def get(self, request, org, trace_id):
        membership = get_membership(request, org)
        return Response(trace_meta(membership, _trace_id(trace_id)))
