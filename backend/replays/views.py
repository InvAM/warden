"""Web API (session auth) of session replays. See docs/features/replays.md."""

import gzip
import zlib
from datetime import UTC, datetime, timedelta

from django.db import transaction
from django.db.models import Count, DurationField, ExpressionWrapper, F, Q, Sum
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from access import audit
from access.platform import require_platform_admin
from ingest.normalize import normalize_event_id
from issues.models import Event
from issues.views import short_id
from orgs.models import Role, role_at_least
from warden.api import bad_request, get_project, int_param, iso, no_content, paginate

from . import conf
from .models import DropReason, Replay, ReplayDropStat, ReplaySegment, ReplaySettings
from .services import settings_for

MAX_TIMELINE = 5000
SORTS = {
    "startedAt": ("-started_at", "-id"),
    "oldest": ("started_at", "id"),
    "duration": ("-duration", "-started_at"),
    "errors": ("-error_count", "-started_at"),
}
STATS_DAYS = 30


# --- settings ---------------------------------------------------------------------------------


class SettingsSerializer(serializers.Serializer):
    enabled = serializers.BooleanField(required=False)
    requireMasking = serializers.BooleanField(required=False)


def settings_dict(config: ReplaySettings, can_edit: bool) -> dict:
    project = config.project
    since = (timezone.now() - timedelta(days=STATS_DAYS - 1)).astimezone(UTC).date()
    by_reason = dict(
        ReplayDropStat.objects.filter(project=project, date__gte=since)
        .values("reason")
        .annotate(n=Sum("count"))
        .order_by()
        .values_list("reason", "n")
    )
    usage = Replay.objects.filter(project=project).aggregate(
        replays=Count("id"), segments=Sum("segment_count"), stored=Sum("size_bytes")
    )
    return {
        "enabled": config.enabled,
        "requireMasking": config.require_masking,
        "updatedAt": iso(config.updated_at) if config.pk else None,
        "canEdit": can_edit,
        "retentionDays": conf.retention_days(),
        "drops": {
            "days": STATS_DAYS,
            "total": sum(by_reason.values()),
            "byReason": by_reason,
            "reasons": [{"id": r.value, "label": r.label} for r in DropReason],
        },
        "usage": {
            "replays": usage["replays"] or 0,
            "segments": usage["segments"] or 0,
            "storedBytes": usage["stored"] or 0,
        },
    }


class ReplaySettingsView(APIView):
    def get(self, request, org, project):
        membership, project_obj = get_project(request, org, project)
        return Response(settings_dict(settings_for(project_obj), role_at_least(membership.role, Role.ADMIN)))

    def put(self, request, org, project):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        serializer = SettingsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with transaction.atomic():
            config, _ = ReplaySettings.objects.select_for_update().get_or_create(project=project_obj)
            changed = {}
            for name, field in (("enabled", "enabled"), ("requireMasking", "require_masking")):
                if name in data and data[name] != getattr(config, field):
                    setattr(config, field, data[name])
                    changed[name] = data[name]
            config.save()
        if changed:
            audit.log(request, membership.organization, "replays.update", target=project_obj, data=changed)
        return Response(settings_dict(config, True))

    patch = put


# --- replays ----------------------------------------------------------------------------------


def _named(name: str, version: str) -> dict | None:
    return {"name": name, "version": version or None} if name else None


def replay_summary(replay: Replay) -> dict:
    return {
        "id": replay.replay_id,
        "replayType": replay.replay_type or None,
        "startedAt": iso(replay.started_at),
        "finishedAt": iso(replay.finished_at),
        "durationMs": replay.duration_ms,
        "url": replay.url or None,
        "urlCount": len(replay.urls or []),
        "errorCount": replay.error_count,
        "environment": replay.environment or None,
        "release": replay.release or None,
        "browser": _named(replay.browser_name, replay.browser_version),
        "os": _named(replay.os_name, replay.os_version),
        "user": replay.user or None,
        "segmentCount": replay.segment_count,
        "sizeBytes": replay.size_bytes,
    }


def _get_replay(project_obj, replay_id: str) -> Replay:
    normalized = normalize_event_id(replay_id)
    replay = Replay.objects.filter(project=project_obj, replay_id=normalized).first() if normalized else None
    if replay is None:
        raise exceptions.NotFound("Grabación no encontrada.")
    return replay


class ReplayListView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        params = request.query_params
        rows = Replay.objects.filter(project=project_obj)
        query = (params.get("query") or "").strip()
        if query:
            condition = Q(url__icontains=query) | Q(user__id=query)
            replay_id = normalize_event_id(query)
            if replay_id:
                condition |= Q(replay_id=replay_id)
            rows = rows.filter(condition)
        for param, field in (("environment", "environment"), ("release", "release")):
            value = (params.get(param) or "").strip()
            if value:
                rows = rows.filter(**{field: value})
        if params.get("errors") == "true":
            rows = rows.filter(error_count__gt=0)
        sort = params.get("sort") or "startedAt"
        if sort not in SORTS:
            raise bad_request("Orden inválido.")
        if sort == "duration":
            rows = rows.annotate(
                duration=ExpressionWrapper(F("finished_at") - F("started_at"), output_field=DurationField())
            )
        total = rows.count()
        page, limit, offset, pages = paginate(request, total)
        results = [replay_summary(r) for r in rows.order_by(*SORTS[sort])[offset : offset + limit]]
        return Response({"results": results, "total": total, "page": page, "pages": pages})


def _timeline(replay: Replay, errors: list[dict]) -> list[dict]:
    items = []
    for timeline in (
        ReplaySegment.objects.filter(replay=replay).order_by("segment_id").values_list("timeline", flat=True)
    ):
        items.extend(timeline or [])
        if len(items) >= MAX_TIMELINE:
            break
    items = items[:MAX_TIMELINE]
    for error in errors:
        items.append(
            {
                "ts": datetime.fromisoformat(error["timestamp"].replace("Z", "+00:00")).timestamp(),
                "kind": "error",
                "category": "error",
                "level": error["level"],
                "message": error["title"],
                "data": {"eventId": error["eventId"], "issueId": error["issueId"], "shortId": error["shortId"]},
            }
        )
    start = replay.started_at.timestamp()
    out = []
    for item in sorted(items, key=lambda i: i.get("ts") or 0):
        ts = item.get("ts")
        if not isinstance(ts, (int, float)):
            continue
        entry = {
            "timestamp": iso(datetime.fromtimestamp(ts, tz=UTC)),
            "offsetMs": max(0, round((ts - start) * 1000)),
            "kind": item.get("kind") or "breadcrumb",
            "category": item.get("category") or "",
            "level": item.get("level") or None,
            "message": item.get("message") or "",
            "data": item.get("data") or None,
        }
        out.append(entry)
    return out


def _errors(project_obj, replay: Replay) -> list[dict]:
    if not replay.error_ids:
        return []
    events = (
        Event.objects.filter(project=project_obj, event_id__in=replay.error_ids)
        .select_related("issue")
        .order_by("timestamp")
    )
    return [
        {
            "eventId": e.event_id,
            "issueId": e.issue_id,
            "shortId": short_id(e.issue, project_obj),
            "title": e.title,
            "level": e.level,
            "timestamp": iso(e.timestamp),
        }
        for e in events
    ]


class ReplayDetailView(APIView):
    def get(self, request, org, project, replay_id):
        _, project_obj = get_project(request, org, project)
        replay = _get_replay(project_obj, replay_id)
        errors = _errors(project_obj, replay)
        data = replay_summary(replay)
        data.update(
            {
                "urls": replay.urls or [],
                "errorIds": replay.error_ids or [],
                "traceIds": replay.trace_ids or [],
                "dist": replay.dist or None,
                "platform": replay.platform or None,
                "sdk": _named(replay.sdk_name, replay.sdk_version),
                "tags": replay.tags or [],
                "masking": replay.masking or None,
                "rawSizeBytes": replay.raw_size_bytes,
                "errors": errors,
                "timeline": _timeline(replay, errors),
            }
        )
        return Response(data)

    def delete(self, request, org, project, replay_id):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        require_platform_admin(request, "eliminar grabaciones")
        replay = _get_replay(project_obj, replay_id)
        audit.log(request, membership.organization, "replay.delete", target=("replay", replay.pk, ""))
        replay.delete()
        return no_content()


class ReplayRecordingView(APIView):
    """The rrweb events of every segment, in order, as one JSON array (gzip when accepted)."""

    def get(self, request, org, project, replay_id):
        _, project_obj = get_project(request, org, project)
        replay = _get_replay(project_obj, replay_id)
        start = int_param(request, "segment", 0, minimum=0)
        parts = []
        segments = ReplaySegment.objects.filter(replay=replay, segment_id__gte=start).order_by("segment_id")
        for data in segments.values_list("data", flat=True).iterator(chunk_size=20):
            inner = zlib.decompress(bytes(data)).strip()[1:-1].strip()
            if inner:
                parts.append(inner)
        body = b"[" + b",".join(parts) + b"]"
        response = HttpResponse(content_type="application/json")
        if "gzip" in request.headers.get("Accept-Encoding", "") and len(body) > 1024:
            body = gzip.compress(body, compresslevel=5)
            response["Content-Encoding"] = "gzip"
        response["Vary"] = "Accept-Encoding"
        response["Cache-Control"] = "private, no-store"
        response.content = body
        return response
