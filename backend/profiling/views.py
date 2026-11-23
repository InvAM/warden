"""Web API of the profiling feature (session auth; members read, admins change the quota)."""

from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, IntegerField, Max, Q, Sum
from django.db.models.functions import Cast
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from ingest.normalize import normalize_event_id
from orgs.models import Role
from warden.api import bad_request, get_project, int_param, iso, paginate

from . import conf
from .aggregate import TreeBuilder, hist_merge, hist_percentile, stats_threads, thread_indexes, thread_summaries
from .ingestion import effective_quota
from .models import FunctionStat, Profile, ProfileQuotaWindow, ProfilingSettings, TransactionStat
from .storage import BlobNotFound, get_storage, load_document

PERIODS = {"1h": timedelta(hours=1), "24h": timedelta(hours=24), "7d": timedelta(days=7), "14d": timedelta(days=14)}
DEFAULT_PERIOD = "24h"
FUNCTION_SORTS = {"self", "total", "avg", "p75", "count", "regression"}
TRANSACTION_SORTS = {"profiles", "p75", "lastSeen"}
MIN_OCCURRENCES_FOR_REGRESSION = 3
ID_FILTERS = (("traceId", "trace_id"), ("transactionId", "transaction_id"), ("profilerId", "profiler_id"))
SINGLE_PRUNE = 0.0
AGGREGATED_PRUNE = 0.0005


def _ms(ns) -> float | None:
    return None if ns is None else round(ns / 1e6, 3)


def _period(request):
    name = request.query_params.get("period") or DEFAULT_PERIOD
    if name not in PERIODS:
        raise bad_request("Periodo inválido (1h, 24h, 7d o 14d).")
    end = timezone.now()
    span = min(PERIODS[name], timedelta(days=conf.retention_days()))
    return name, end - span, end


def _hour(dt):
    return dt.replace(minute=0, second=0, microsecond=0)


def _bucket_range(start, end) -> Q:
    """Hourly buckets overlapping [start, end]."""
    return Q(bucket__gte=_hour(start), bucket__lte=end)


def _dimension_filters(request) -> Q:
    q = Q()
    environment = request.query_params.get("environment")
    release = request.query_params.get("release")
    if environment:
        q &= Q(environment=environment)
    if release:
        q &= Q(release=release)
    if "transaction" in request.query_params:
        q &= Q(transaction_name=request.query_params["transaction"])
    return q


def _function_dict(row: dict) -> dict:
    return {
        "fingerprint": row["fingerprint"],
        "function": row["function"],
        "package": row["package"],
        "inApp": bool(row.get("in_app_n")),
    }


def _profile_summary(p: Profile) -> dict:
    return {
        "profileId": p.profile_id,
        "kind": p.kind,
        "platform": p.platform,
        "transaction": p.transaction_name,
        "transactionId": p.transaction_id or None,
        "traceId": p.trace_id or None,
        "profilerId": p.profiler_id or None,
        "timestamp": iso(p.timestamp),
        "durationMs": _ms(p.duration_ns),
        "environment": p.environment,
        "release": p.release or None,
        "sampleCount": p.sample_count,
        "threadCount": p.thread_count,
        "truncated": p.truncated,
        "sdk": {"name": p.sdk_name, "version": p.sdk_version} if p.sdk_name else None,
        "runtime": p.runtime or None,
        "os": p.os or None,
        "deviceArch": p.device_arch or None,
    }


def _load(profile: Profile) -> dict:
    try:
        return load_document(profile.blob_key)
    except BlobNotFound:
        raise exceptions.NotFound("El archivo del perfil ya no está disponible.") from None


def _get_profile(project, profile_id: str) -> Profile:
    pid = normalize_event_id(profile_id)
    profile = Profile.objects.filter(project=project, profile_id=pid).first() if pid else None
    if profile is None:
        raise exceptions.NotFound("Perfil no encontrado.")
    return profile


# --- transactions with profiles ---------------------------------------------------------------------


class TransactionsView(APIView):
    def get(self, request, org, project):
        _, proj = get_project(request, org, project)
        period, start, end = _period(request)
        sort = request.query_params.get("sort") or "profiles"
        if sort not in TRANSACTION_SORTS:
            raise bad_request("Orden inválido.")
        base = TransactionStat.objects.filter(_bucket_range(start, end), project=proj).filter(
            _dimension_filters(request)
        )
        query = (request.query_params.get("query") or "").strip()
        if query:
            base = base.filter(transaction_name__icontains=query)

        groups: dict[str, dict] = {}
        for row in base.values("transaction_name", "count", "duration_sum_ns", "duration_hist", "last_seen"):
            g = groups.setdefault(row["transaction_name"], {"count": 0, "sum": 0, "hist": {}, "last": None})
            g["count"] += row["count"]
            g["sum"] += row["duration_sum_ns"]
            hist_merge(g["hist"], row["duration_hist"])
            g["last"] = max(g["last"], row["last_seen"]) if g["last"] else row["last_seen"]

        results = []
        for name, g in groups.items():
            results.append(
                {
                    "transaction": name,
                    "kind": "transaction" if name else "chunk",
                    "profiles": g["count"],
                    "lastSeen": iso(g["last"]),
                    "avgDurationMs": _ms(g["sum"] / g["count"]) if g["count"] else None,
                    "p75DurationMs": _ms(hist_percentile(g["hist"], 0.75)),
                    "p95DurationMs": _ms(hist_percentile(g["hist"], 0.95)),
                    "topFunctions": [],
                }
            )
        if sort == "p75":
            results.sort(key=lambda r: (r["p75DurationMs"] or 0, r["profiles"]), reverse=True)
        elif sort == "lastSeen":
            results.sort(key=lambda r: r["lastSeen"] or "", reverse=True)
        else:
            results.sort(key=lambda r: (r["profiles"], r["lastSeen"] or ""), reverse=True)
        results = results[:100]
        self._attach_top_functions(request, proj, start, end, results)
        return Response({"period": period, "start": iso(start), "end": iso(end), "results": results})

    def _attach_top_functions(self, request, project, start, end, results: list[dict]) -> None:
        if not results:
            return
        names = [r["transaction"] for r in results]
        environment = request.query_params.get("environment")
        release = request.query_params.get("release")
        rows = FunctionStat.objects.filter(_bucket_range(start, end), project=project, transaction_name__in=names)
        if environment:
            rows = rows.filter(environment=environment)
        if release:
            rows = rows.filter(release=release)
        rows = (
            rows.values("transaction_name", "fingerprint")
            .annotate(
                self_ns=Sum("self_ns"),
                total_ns=Sum("total_ns"),
                function=Max("function"),
                package=Max("package"),
                in_app_n=Max(Cast("in_app", IntegerField())),
            )
            .order_by()
        )
        per_txn: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            if row["self_ns"]:
                per_txn[row["transaction_name"]].append(row)
        for result in results:
            candidates = per_txn.get(result["transaction"], [])
            in_app = [r for r in candidates if r["in_app_n"]]
            chosen = sorted(in_app or candidates, key=lambda r: r["self_ns"], reverse=True)[:3]
            result["topFunctions"] = [
                {**_function_dict(r), "selfMs": _ms(r["self_ns"]), "totalMs": _ms(r["total_ns"])} for r in chosen
            ]


# --- slow functions -----------------------------------------------------------------------------------


def _aggregate_functions(queryset) -> dict[str, dict]:
    rows = (
        queryset.values("fingerprint")
        .annotate(
            self_ns=Sum("self_ns"),
            total_ns=Sum("total_ns"),
            self_samples=Sum("self_samples"),
            total_samples=Sum("total_samples"),
            occurrences=Sum("occurrences"),
            function=Max("function"),
            package=Max("package"),
            in_app_n=Max(Cast("in_app", IntegerField())),
        )
        .order_by()
    )
    return {row["fingerprint"]: row for row in rows}


def _histograms(queryset, fingerprints: list[str]) -> dict[str, dict]:
    hists: dict[str, dict] = defaultdict(dict)
    for fp, hist in queryset.filter(fingerprint__in=fingerprints).values_list("fingerprint", "duration_hist"):
        hist_merge(hists[fp], hist)
    return hists


def _avg(row: dict | None) -> float | None:
    if not row or not row["occurrences"]:
        return None
    return row["total_ns"] / row["occurrences"]


class FunctionsView(APIView):
    def get(self, request, org, project):
        _, proj = get_project(request, org, project)
        period, start, end = _period(request)
        sort = request.query_params.get("sort") or "self"
        if sort not in FUNCTION_SORTS:
            raise bad_request("Orden inválido.")
        limit = int_param(request, "limit", 50, 1, 200)
        span = end - start
        prev_start = start - span

        dims = _dimension_filters(request)
        in_app = request.query_params.get("inApp")
        if in_app in ("1", "true"):
            dims &= Q(in_app=True)
        elif in_app in ("0", "false"):
            dims &= Q(in_app=False)
        query = (request.query_params.get("query") or "").strip()
        if query:
            dims &= Q(function__icontains=query) | Q(package__icontains=query)
        base = FunctionStat.objects.filter(project=proj).filter(dims)
        current_qs = base.filter(_bucket_range(start, end))
        # Previous period: the buckets strictly before the current period's first bucket.
        previous_qs = base.filter(bucket__gte=_hour(prev_start), bucket__lt=_hour(start))

        current = _aggregate_functions(current_qs)
        total_functions = len(current)
        if sort == "regression":
            previous_all = _aggregate_functions(previous_qs.filter(fingerprint__in=list(current)))
            candidates = []
            for fp, row in current.items():
                prev = previous_all.get(fp)
                if (
                    prev
                    and row["occurrences"] >= MIN_OCCURRENCES_FOR_REGRESSION
                    and prev["occurrences"] >= MIN_OCCURRENCES_FOR_REGRESSION
                    and _avg(prev)
                ):
                    change = _avg(row) / _avg(prev) - 1
                    if change > 0:
                        candidates.append((change, fp))
            candidates.sort(reverse=True)
            chosen = [fp for _, fp in candidates[:limit]]
        else:
            key = {
                "self": lambda r: r["self_ns"],
                "total": lambda r: r["total_ns"],
                "avg": lambda r: _avg(r) or 0,
                "count": lambda r: r["occurrences"],
                "p75": lambda r: r["total_ns"],  # pre-selection; re-sorted by p75 below
            }[sort]
            ranked = sorted(current.values(), key=key, reverse=True)
            pool = ranked[: limit * 3] if sort == "p75" else ranked[:limit]
            chosen = [r["fingerprint"] for r in pool]

        hists = _histograms(current_qs, chosen)
        previous = _aggregate_functions(previous_qs.filter(fingerprint__in=chosen))
        prev_hists = _histograms(previous_qs, chosen)
        transactions = self._top_transactions(current_qs, chosen)
        results = []
        for fp in chosen:
            row = current[fp]
            prev = previous.get(fp)
            avg, prev_avg = _avg(row), _avg(prev)
            results.append(
                {
                    **_function_dict(row),
                    "selfMs": _ms(row["self_ns"]),
                    "totalMs": _ms(row["total_ns"]),
                    "selfSamples": row["self_samples"],
                    "totalSamples": row["total_samples"],
                    "profiles": row["occurrences"],
                    "avgMs": _ms(avg),
                    "p75Ms": _ms(hist_percentile(hists.get(fp, {}), 0.75)),
                    "p95Ms": _ms(hist_percentile(hists.get(fp, {}), 0.95)),
                    "previous": (
                        {
                            "selfMs": _ms(prev["self_ns"]),
                            "totalMs": _ms(prev["total_ns"]),
                            "profiles": prev["occurrences"],
                            "avgMs": _ms(prev_avg),
                            "p75Ms": _ms(hist_percentile(prev_hists.get(fp, {}), 0.75)),
                        }
                        if prev
                        else None
                    ),
                    "change": round(avg / prev_avg - 1, 4) if avg and prev_avg else None,
                    "transactions": transactions.get(fp, []),
                }
            )
        if sort == "p75":
            results.sort(key=lambda r: r["p75Ms"] or 0, reverse=True)
            results = results[:limit]
        return Response(
            {
                "period": period,
                "start": iso(start),
                "end": iso(end),
                "previousStart": iso(prev_start),
                "totalFunctions": total_functions,
                "results": results,
            }
        )

    def _top_transactions(self, queryset, fingerprints: list[str]) -> dict[str, list[str]]:
        rows = (
            queryset.filter(fingerprint__in=fingerprints)
            .values("fingerprint", "transaction_name")
            .annotate(t=Sum("total_ns"))
            .order_by()
        )
        grouped: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for row in rows:
            grouped[row["fingerprint"]].append((row["t"], row["transaction_name"]))
        return {fp: [name for _, name in sorted(items, reverse=True)[:3]] for fp, items in grouped.items()}


# --- profiles -----------------------------------------------------------------------------------------


class ProfileListView(APIView):
    def get(self, request, org, project):
        _, proj = get_project(request, org, project)
        params = request.query_params
        rows = Profile.objects.filter(project=proj)
        for param, field in ID_FILTERS:
            if params.get(param):
                value = normalize_event_id(params[param])
                if not value:
                    raise bad_request(f"Parámetro `{param}` inválido.")
                rows = rows.filter(**{field: value})
        has_id_filter = any(params.get(p) for p in ("traceId", "transactionId", "profilerId"))
        if not has_id_filter or params.get("period"):
            _, start, end = _period(request)
            rows = rows.filter(timestamp__gte=start, timestamp__lte=end)
        if params.get("environment"):
            rows = rows.filter(environment=params["environment"])
        if params.get("release"):
            rows = rows.filter(release=params["release"])
        if "transaction" in params:
            rows = rows.filter(transaction_name=params["transaction"])
        if params.get("kind") in ("transaction", "chunk"):
            rows = rows.filter(kind=params["kind"])
        order = "-duration_ns" if params.get("sort") == "duration" else "-timestamp"
        total = rows.count()
        page, limit, offset, pages = paginate(request, total, default_limit=25, max_limit=100)
        results = [_profile_summary(p) for p in rows.order_by(order, "-id")[offset : offset + limit]]
        return Response({"results": results, "total": total, "page": page, "pages": pages})


class ProfileDetailView(APIView):
    def get(self, request, org, project, profile_id):
        _, proj = get_project(request, org, project)
        profile = _get_profile(proj, profile_id)
        doc = _load(profile)
        threads = thread_summaries(doc)
        requested = request.query_params.get("thread") or None
        if requested and requested != "all" and requested not in {t["id"] for t in threads}:
            raise bad_request("Hilo inválido.")
        indexes = thread_indexes(doc, requested)
        builder = TreeBuilder()
        builder.add_document(doc, indexes)
        selected = requested or (doc["threads"][next(iter(indexes))]["id"] if len(indexes) == 1 else "all")
        return Response(
            {
                **_profile_summary(profile),
                "activeThreadId": profile.active_thread_id or None,
                "threads": threads,
                "thread": selected,
                "flamegraph": builder.to_json(SINGLE_PRUNE),
            }
        )


class ProfileRawView(APIView):
    def get(self, request, org, project, profile_id):
        _, proj = get_project(request, org, project)
        profile = _get_profile(proj, profile_id)
        try:
            data = get_storage().load(profile.blob_key)
        except BlobNotFound:
            raise exceptions.NotFound("El archivo del perfil ya no está disponible.") from None
        response = HttpResponse(data, content_type="application/json")
        response["Content-Encoding"] = "gzip"
        response["Content-Disposition"] = f'attachment; filename="profile-{profile.profile_id}.json"'
        return response


class AggregatedFlamegraphView(APIView):
    def get(self, request, org, project):
        _, proj = get_project(request, org, project)
        if "transaction" not in request.query_params:
            raise bad_request("Falta el parámetro `transaction`.")
        period, start, end = _period(request)
        rows = Profile.objects.filter(
            project=proj, transaction_name=request.query_params["transaction"], timestamp__gte=start, timestamp__lte=end
        )
        if request.query_params.get("environment"):
            rows = rows.filter(environment=request.query_params["environment"])
        if request.query_params.get("release"):
            rows = rows.filter(release=request.query_params["release"])
        total = rows.count()
        builder = TreeBuilder()
        for profile in rows.order_by("-timestamp")[: conf.MAX_AGGREGATED_PROFILES]:
            try:
                doc = load_document(profile.blob_key)
            except BlobNotFound:
                continue
            builder.add_document(doc, stats_threads(doc))
        return Response(
            {
                "period": period,
                "start": iso(start),
                "end": iso(end),
                "transaction": request.query_params["transaction"],
                "profilesTotal": total,
                "profilesUsed": builder.profiles,
                **builder.to_json(AGGREGATED_PRUNE),
            }
        )


class FiltersView(APIView):
    def get(self, request, org, project):
        _, proj = get_project(request, org, project)
        _, start, end = _period(request)
        rows = TransactionStat.objects.filter(_bucket_range(start, end), project=proj)
        environments = sorted(set(rows.values_list("environment", flat=True)) - {""})
        releases = rows.exclude(release="").values("release").annotate(last=Max("last_seen")).order_by("-last")[:100]
        return Response({"environments": environments, "releases": [r["release"] for r in releases]})


# --- settings -----------------------------------------------------------------------------------------


class SettingsSerializer(serializers.Serializer):
    quotaPerHour = serializers.IntegerField(min_value=0, max_value=1_000_000, allow_null=True)


def _settings_dict(project) -> dict:
    override = ProfilingSettings.objects.filter(project=project).values_list("quota_per_hour", flat=True).first()
    now = timezone.now()
    window = (
        ProfileQuotaWindow.objects.filter(project=project, window_start=_hour(now)).values("count", "dropped").first()
    )
    usage = Profile.objects.filter(project=project).aggregate(profiles=Count("id"), size=Sum("blob_size"))
    return {
        "quotaPerHour": override,
        "defaultQuotaPerHour": conf.default_quota_per_hour(),
        "effectiveQuotaPerHour": effective_quota(project),
        "retentionDays": conf.retention_days(),
        "maxProfileSizeBytes": conf.max_profile_size(),
        "currentHour": {
            "start": iso(_hour(now)),
            "accepted": window["count"] if window else 0,
            "dropped": window["dropped"] if window else 0,
        },
        "storage": {"profiles": usage["profiles"] or 0, "bytes": usage["size"] or 0},
    }


class SettingsView(APIView):
    def get(self, request, org, project):
        _, proj = get_project(request, org, project)
        return Response(_settings_dict(proj))

    def put(self, request, org, project):
        _, proj = get_project(request, org, project, min_role=Role.ADMIN)
        serializer = SettingsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ProfilingSettings.objects.update_or_create(
            project=proj, defaults={"quota_per_hour": serializer.validated_data["quotaPerHour"]}
        )
        return Response(_settings_dict(proj))
