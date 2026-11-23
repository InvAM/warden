"""Web API of the logs feature (session auth; members read, admins change settings).

Endpoints under `/api/orgs/{org}/projects/{project}/logs/...` (see docs/features/logs.md).
"""

from datetime import timedelta

from django.conf import settings as django_settings
from django.db.models import Q
from django.utils import timezone
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from access.platform import check_retention
from warden.api import get_project, int_param, iso

from . import agent_files, conf, query
from .limits import Limits
from .models import LogDailyStat, LogEntry, LogSettings, LogStream

MAX_LIMIT = 500
TAIL_BATCH = 500


def _window(request) -> dict:
    start, end, period = query.time_range(request.query_params)
    return {"start": start, "end": end, "period": period}


def _meta(window: dict) -> dict:
    return {"start": iso(window["start"]), "end": iso(window["end"]), "period": window["period"]}


class LogSearchView(APIView):
    """`GET .../logs?query=&search=&regex=&severity=&traceId=&environment=&period=|start=&end=&cursor=&limit=`"""

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        window = _window(request)
        filters = query.parse_filters(request.query_params)
        limit = int_param(request, "limit", 100, 1, MAX_LIMIT)
        forward = request.query_params.get("direction") == "forward"
        with query.guarded():
            qs = query.filtered(project, filters, window["start"], window["end"])
            page = query.search_page(qs, filters.query, request.query_params.get("cursor") or None, limit, forward)
        extracted = page.extracted if filters.query.parsers else None
        return Response(
            {
                **_meta(window),
                "results": [
                    query.entry_dict(row, page.labels.get(row.stream_id), extracted.get(row.pk) if extracted else None)
                    for row in page.rows
                ],
                "nextCursor": page.next_cursor,
                "scanned": page.scanned,
                "partial": page.partial,
            }
        )


class LogHistogramView(APIView):
    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        window = _window(request)
        filters = query.parse_filters(request.query_params)
        with query.guarded():
            qs = query.filtered(project, filters, window["start"], window["end"])
            data = query.histogram(qs, filters.query, window["start"], window["end"])
        return Response({**_meta(window), **data})


class LogLabelsView(APIView):
    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        window = _window(request)
        top = int_param(request, "top", 20, 1, 100)
        with query.guarded():
            data = query.label_summary(project, window["start"], window["end"], top)
        return Response({**_meta(window), **data})


class LogLabelValuesView(APIView):
    def get(self, request, org, project, name):
        _, project = get_project(request, org, project)
        window = _window(request)
        return Response(
            {**_meta(window), "name": name, "values": query.label_values(project, name, window["start"], window["end"])}
        )


class LogTailView(APIView):
    """Live tail by polling: `GET .../logs/tail?afterId=<lastId>&query=...` returns newer lines (ascending)."""

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        filters = query.parse_filters(request.query_params)
        raw_after = request.query_params.get("afterId")
        if not raw_after:
            return Response({"results": [], "lastId": str(query.latest_id()), "more": False})
        try:
            after = int(raw_after)
        except ValueError:
            raise query.bad("afterId inválido.") from None
        with query.guarded():
            qs = query.filtered(project, filters, None, None).filter(id__gt=after).order_by("id")
            rows = list(qs[:TAIL_BATCH])
            labels = query.StreamLabels()
            labels.load({r.stream_id for r in rows})
            results = []
            for row in rows:
                stream_labels = labels.get(row.stream_id)
                extracted = None
                if filters.query.needs_python:
                    extracted = query.stage_labels(row, stream_labels, filters.query)
                    if extracted is None:
                        continue
                results.append(query.entry_dict(row, stream_labels, extracted if filters.query.parsers else None))
        last_id = rows[-1].pk if rows else after
        return Response({"results": results, "lastId": str(last_id), "more": len(rows) >= TAIL_BATCH})


class LogContextView(APIView):
    """`GET .../logs/{id}/context?before=20&after=20`: lines around one entry in the same stream."""

    def get(self, request, org, project, entry_id):
        _, project = get_project(request, org, project)
        entry = LogEntry.objects.filter(project=project, pk=entry_id).first()
        if entry is None:
            raise exceptions.NotFound("Línea de log no encontrada.")
        before_n = int_param(request, "before", 20, 0, 200)
        after_n = int_param(request, "after", 20, 0, 200)
        same = LogEntry.objects.filter(stream_id=entry.stream_id)
        before = list(
            same.filter(Q(timestamp__lt=entry.timestamp) | Q(timestamp=entry.timestamp, id__lt=entry.pk)).order_by(
                "-timestamp", "-id"
            )[:before_n]
        )[::-1]
        after = list(
            same.filter(Q(timestamp__gt=entry.timestamp) | Q(timestamp=entry.timestamp, id__gt=entry.pk)).order_by(
                "timestamp", "id"
            )[:after_n]
        )
        labels = (LogStream.objects.filter(pk=entry.stream_id).values_list("labels", flat=True).first()) or {}
        return Response(
            {
                "entry": query.entry_dict(entry, labels),
                "before": [query.entry_dict(r, labels) for r in before],
                "after": [query.entry_dict(r, labels) for r in after],
            }
        )


class LogEntryView(APIView):
    def get(self, request, org, project, entry_id):
        _, project = get_project(request, org, project)
        entry = LogEntry.objects.filter(project=project, pk=entry_id).first()
        if entry is None:
            raise exceptions.NotFound("Línea de log no encontrada.")
        labels = (LogStream.objects.filter(pk=entry.stream_id).values_list("labels", flat=True).first()) or {}
        return Response(query.entry_dict(entry, labels))


# --- settings and usage -----------------------------------------------------------------------------------


def push_urls(project) -> dict:
    base = django_settings.WARDEN_PUBLIC_URL
    return {
        "wardenUrl": base,
        "lokiPushUrl": f"{base}/loki/api/v1/push",
        "otlpLogsUrl": f"{base}/otlp/v1/logs",
        "agentUrl": f"{base}/agent/",
        "agentVersion": agent_files.agent_info()["version"],
        "projectId": project.pk,
    }


def _settings_dict(project) -> dict:
    limits = Limits(project)
    row = limits.row
    key = project.keys.filter(active=True).order_by("id").first()
    return {
        **push_urls(project),
        "publicKey": key.public_key if key else None,
        "retentionDays": row.retention_days if row else None,
        "dailyQuotaMb": row.daily_quota_mb if row else None,
        "rateLimitPerMinute": row.rate_limit_per_minute if row else None,
        "maxStreams": row.max_streams if row else None,
        "effective": {
            "retentionDays": limits.retention_days,
            "dailyQuotaMb": limits.daily_quota_bytes // (1024 * 1024),
            "rateLimitPerMinute": limits.rate_limit,
            "maxStreams": limits.max_streams,
        },
        "defaults": {
            "retentionDays": conf.retention_days(),
            "maxRetentionDays": conf.max_retention_days(),
            "dailyQuotaMb": conf.daily_quota_mb(),
            "rateLimitPerMinute": conf.rate_limit(),
            "maxStreams": conf.max_streams(),
        },
        "limits": {
            "maxLabelsPerStream": conf.max_labels(),
            "maxLabelNameLength": conf.max_label_name_length(),
            "maxLabelValueLength": conf.max_label_value_length(),
            "maxLineBytes": conf.max_line_bytes(),
            "maxAttributes": conf.max_attributes(),
            "maxLinesPerRequest": conf.max_lines_per_request(),
        },
    }


class SettingsSerializer(serializers.Serializer):
    retentionDays = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    dailyQuotaMb = serializers.IntegerField(min_value=0, max_value=1_000_000, allow_null=True, required=False)
    rateLimitPerMinute = serializers.IntegerField(min_value=0, max_value=10_000_000, allow_null=True, required=False)
    maxStreams = serializers.IntegerField(min_value=1, max_value=100_000, allow_null=True, required=False)

    def validate_retentionDays(self, value):
        if value is not None and value > conf.max_retention_days():
            raise serializers.ValidationError(f"La retención máxima es de {conf.max_retention_days()} días.")
        return value


class LogSettingsView(APIView):
    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        return Response(_settings_dict(project))

    def put(self, request, org, project):
        membership, project = get_project(request, org, project, min_role="admin")
        serializer = SettingsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "retentionDays" in data:
            check_retention(request, membership.organization, data["retentionDays"], conf.retention_days(), "logs")
        row, _ = LogSettings.objects.get_or_create(project=project)
        fields = {
            "retentionDays": "retention_days",
            "dailyQuotaMb": "daily_quota_mb",
            "rateLimitPerMinute": "rate_limit_per_minute",
            "maxStreams": "max_streams",
        }
        for api_name, field in fields.items():
            if api_name in data:
                setattr(row, field, data[api_name])
        row.save()
        return Response(_settings_dict(project))

    patch = put


def _stat_dict(row) -> dict:
    return {
        "date": row.date.isoformat(),
        "acceptedLines": row.accepted_lines,
        "acceptedBytes": row.accepted_bytes,
        "droppedQuota": row.dropped_quota,
        "droppedRate": row.dropped_rate,
        "droppedCardinality": row.dropped_cardinality,
        "droppedInvalid": row.dropped_invalid,
        "droppedScrub": row.dropped_scrub,
        "scrubbedLines": row.scrubbed_lines,
    }


class LogUsageView(APIView):
    """`GET .../logs/usage?days=14`: daily counters (oldest first), today's usage against the quota."""

    def get(self, request, org, project):
        _, project = get_project(request, org, project)
        days = int_param(request, "days", 14, 1, 90)
        today = timezone.now().date()
        rows = {r.date: r for r in LogDailyStat.objects.filter(project=project, date__gt=today - timedelta(days=days))}
        series = []
        for offset in range(days - 1, -1, -1):
            date = today - timedelta(days=offset)
            row = rows.get(date) or LogDailyStat(project=project, date=date)
            series.append(_stat_dict(row))
        limits = Limits(project)
        return Response(
            {
                "today": series[-1],
                "days": series,
                "quotaBytes": limits.daily_quota_bytes,
                "streamCount": LogStream.objects.filter(project=project).count(),
                "maxStreams": limits.max_streams,
                "retentionDays": limits.retention_days,
            }
        )
