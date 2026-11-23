"""Web API for cron and uptime monitors (session auth; members read, admins write)."""

from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, Q
from django.db.models.functions import TruncHour
from django.utils import timezone
from rest_framework import exceptions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from orgs.models import Role, role_at_least
from orgs.services import assignable_user, recipient_user_ids
from warden.api import Conflict, bad_request, get_project, iso, no_content, paginate

from . import notify
from .checkins import MAX_MONITORS_PER_PROJECT, MAX_THRESHOLD, normalize_slug
from .models import (
    UPTIME_INTERVALS,
    UPTIME_METHODS,
    CheckIn,
    CheckInStatus,
    Monitor,
    MonitorIncident,
    MonitorStatus,
    UptimeCheck,
    UptimeIncident,
    UptimeMonitor,
)
from .schedule import ScheduleError, parse_schedule
from .uptime import (
    FORBIDDEN_HEADERS,
    CheckSpec,
    cert_days_left,
    parse_expected_status,
    record_result,
    run_check,
)

RESERVED_MONITOR_SLUGS = {"schedule-preview"}
TIMELINE_WINDOWS = {"24h": (24, 1), "7d": (168, 3)}  # hours, hours per bucket
SEVERITY = {"pending": 0, "ok": 1, "timeout": 2, "missed": 3, "error": 4}
MAX_UPTIME_MONITORS_PER_PROJECT = 200


# --- shared helpers ------------------------------------------------------------------------------


def _user_dict(user) -> dict | None:
    if user is None:
        return None
    return {"id": user.pk, "email": user.email, "name": user.display_name}


def _alert_targets_dict(target) -> dict:
    return {
        "notifyAllMembers": target.notify_all_members,
        "notifyUserIds": list(target.notify_user_ids or []),
        "slackWebhookUrl": target.slack_webhook_url,
        "webhookUrl": target.webhook_url,
    }


class HttpUrlField(serializers.URLField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if value and not value.lower().startswith(("http://", "https://")):
            raise serializers.ValidationError("La URL debe empezar con http:// o https://.")
        return value


class AlertTargetsSerializer(serializers.Serializer):
    notifyAllMembers = serializers.BooleanField(required=False)
    notifyUserIds = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=100, required=False)
    slackWebhookUrl = HttpUrlField(max_length=500, allow_blank=True, required=False)
    webhookUrl = HttpUrlField(max_length=500, allow_blank=True, required=False)

    def validate_notifyUserIds(self, value):  # noqa: N802 (API field name)
        organization = self.context["project"].organization
        allowed = recipient_user_ids(organization)
        unknown = [v for v in value if v not in allowed]
        if unknown:
            raise serializers.ValidationError("Solo puedes elegir miembros de la organización.")
        return sorted(set(value))


ALERT_FIELDS = {
    "notifyAllMembers": "notify_all_members",
    "notifyUserIds": "notify_user_ids",
    "slackWebhookUrl": "slack_webhook_url",
    "webhookUrl": "webhook_url",
}


def _apply_fields(obj, data: dict, mapping: dict) -> list[str]:
    changed = []
    for api_name, field in mapping.items():
        if api_name in data:
            setattr(obj, field, data[api_name])
            changed.append(field)
    return changed


# --- cron monitors: serialization ----------------------------------------------------------------


def _timeline(monitor_ids: list[int], window: str, environment: str | None, now: datetime) -> dict:
    hours, per_bucket = TIMELINE_WINDOWS[window]
    current = now.replace(minute=0, second=0, microsecond=0)
    start = current - timedelta(hours=hours - 1)
    buckets_count = hours // per_bucket
    base = {"ok": 0, "error": 0, "missed": 0, "timeout": 0, "inProgress": 0}
    result: dict[int, list[dict]] = {mid: [dict(base) for _ in range(buckets_count)] for mid in monitor_ids}
    rows = CheckIn.objects.filter(monitor_id__in=monitor_ids, created_at__gte=start)
    if environment:
        rows = rows.filter(monitor_environment__environment=environment)
    rows = (
        rows.annotate(bucket=TruncHour("created_at"))
        .values("monitor_id", "status", "bucket")
        .annotate(n=Count("id"))
        .order_by()
    )
    for row in rows:
        index = int((row["bucket"] - start).total_seconds() // 3600) // per_bucket
        if 0 <= index < buckets_count:
            key = "inProgress" if row["status"] == CheckInStatus.IN_PROGRESS else row["status"]
            result[row["monitor_id"]][index][key] += row["n"]
    return {
        "window": window,
        "start": iso(start),
        "bucketSeconds": per_bucket * 3600,
        "buckets": result,
    }


def _environment_dict(env, open_incidents: dict) -> dict:
    margin = timedelta(minutes=max(1, env.monitor.checkin_margin))
    incident = open_incidents.get(env.pk)
    return {
        "name": env.environment,
        "status": env.status,
        "lastCheckIn": iso(env.last_checkin),
        "nextCheckIn": iso(env.next_checkin),
        "nextCheckInLatest": iso(env.next_checkin + margin) if env.next_checkin else None,
        "openIncident": {"id": incident.pk, "startedAt": iso(incident.started_at)} if incident else None,
    }


def monitor_dicts(monitors: list[Monitor], window: str = "24h", environment: str | None = None) -> list[dict]:
    now = timezone.now()
    ids = [m.pk for m in monitors]
    timeline = _timeline(ids, window, environment, now)
    open_incidents = {
        i.monitor_environment_id: i
        for i in MonitorIncident.objects.filter(monitor_id__in=ids, resolved_at__isnull=True)
    }
    envs_by_monitor = defaultdict(list)
    for monitor in monitors:
        for env in monitor.environments.all():
            env.monitor = monitor
            if environment and env.environment != environment:
                continue
            envs_by_monitor[monitor.pk].append(env)
    out = []
    for monitor in monitors:
        envs = envs_by_monitor[monitor.pk]
        if monitor.status == MonitorStatus.PAUSED:
            health = "paused"
        elif not envs:
            health = "pending"
        else:
            health = max((e.status for e in envs), key=lambda s: SEVERITY.get(s, 0))
        last = max((e.last_checkin for e in envs if e.last_checkin), default=None)
        upcoming = min((e.next_checkin for e in envs if e.next_checkin), default=None)
        schedule = monitor.schedule
        out.append(
            {
                "id": monitor.pk,
                "slug": monitor.slug,
                "name": monitor.name,
                "status": monitor.status,
                "muted": monitor.muted,
                "health": health,
                "schedule": schedule.as_config(),
                "scheduleLabel": schedule.describe(),
                "timezone": monitor.timezone,
                "checkinMargin": monitor.checkin_margin,
                "maxRuntime": monitor.max_runtime,
                "failureIssueThreshold": monitor.failure_issue_threshold,
                "recoveryThreshold": monitor.recovery_threshold,
                "owner": _user_dict(monitor.owner),
                **_alert_targets_dict(monitor),
                "createdAt": iso(monitor.created_at),
                "lastCheckIn": iso(last),
                "nextCheckIn": iso(upcoming) if monitor.status == MonitorStatus.ACTIVE else None,
                "environments": [_environment_dict(e, open_incidents) for e in envs],
                "timeline": {
                    "window": timeline["window"],
                    "start": timeline["start"],
                    "bucketSeconds": timeline["bucketSeconds"],
                    "buckets": timeline["buckets"][monitor.pk],
                },
            }
        )
    return out


def checkin_dict(checkin: CheckIn) -> dict:
    return {
        "id": checkin.pk,
        "checkInId": checkin.check_in_id.hex,
        "status": checkin.status,
        "environment": checkin.monitor_environment.environment,
        "duration": checkin.duration,
        "expectedTime": iso(checkin.expected_time),
        "traceId": checkin.trace_id or None,
        "release": checkin.release or None,
        "createdAt": iso(checkin.created_at),
        "updatedAt": iso(checkin.updated_at),
    }


def incident_dict(incident: MonitorIncident) -> dict:
    end = incident.resolved_at or timezone.now()
    return {
        "id": incident.pk,
        "environment": incident.monitor_environment.environment,
        "startedAt": iso(incident.started_at),
        "resolvedAt": iso(incident.resolved_at),
        "durationSeconds": max(0, int((end - incident.started_at).total_seconds())),
        "failureStatus": incident.failure_status,
    }


# --- cron monitors: input ------------------------------------------------------------------------


class MonitorSerializer(AlertTargetsSerializer):
    name = serializers.CharField(max_length=128, trim_whitespace=True, required=False)
    slug = serializers.CharField(max_length=50, required=False)
    schedule = serializers.JSONField(required=False)
    timezone = serializers.CharField(max_length=64, required=False)
    checkinMargin = serializers.IntegerField(min_value=1, max_value=40_320, required=False)
    maxRuntime = serializers.IntegerField(min_value=1, max_value=40_320, required=False)
    failureIssueThreshold = serializers.IntegerField(min_value=1, max_value=MAX_THRESHOLD, required=False)
    recoveryThreshold = serializers.IntegerField(min_value=1, max_value=MAX_THRESHOLD, required=False)
    ownerId = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    status = serializers.ChoiceField(choices=MonitorStatus.values, required=False)
    muted = serializers.BooleanField(required=False)

    def validate_slug(self, value):
        slug = normalize_slug(value)
        if not slug:
            raise serializers.ValidationError("El slug no es válido.")
        if slug in RESERVED_MONITOR_SLUGS:
            raise serializers.ValidationError("Ese slug está reservado.")
        return slug

    def validate_ownerId(self, value):  # noqa: N802
        if value is None:
            return None
        if assignable_user(self.context["project"].organization, value) is None:
            raise serializers.ValidationError("El responsable debe ser miembro de la organización.")
        return value

    def validate(self, attrs):
        instance = self.context.get("instance")
        if "schedule" in attrs or "timezone" in attrs or instance is None:
            raw = attrs.get("schedule", instance.schedule.as_config() if instance else None)
            tz = attrs.get("timezone", instance.timezone if instance else "UTC")
            if raw is None:
                raise serializers.ValidationError({"schedule": ["Indica el horario del monitor."]})
            try:
                attrs["parsed_schedule"] = parse_schedule(raw, tz)
            except ScheduleError as exc:
                raise serializers.ValidationError({"schedule": [str(exc)]}) from None
        if instance is None and not attrs.get("name") and not attrs.get("slug"):
            raise serializers.ValidationError({"name": ["Indica un nombre para el monitor."]})
        return attrs


MONITOR_FIELDS = {
    "name": "name",
    "checkinMargin": "checkin_margin",
    "maxRuntime": "max_runtime",
    "failureIssueThreshold": "failure_issue_threshold",
    "recoveryThreshold": "recovery_threshold",
    "ownerId": "owner_id",
    "status": "status",
    "muted": "muted",
    **ALERT_FIELDS,
}


def _monitor_queryset(project):
    return Monitor.objects.filter(project=project).select_related("owner").prefetch_related("environments")


def _get_monitor(project, slug: str) -> Monitor:
    monitor = _monitor_queryset(project).filter(slug=slug).first()
    if monitor is None:
        raise exceptions.NotFound("Monitor no encontrado.")
    return monitor


def _window(request) -> str:
    window = request.query_params.get("window") or "24h"
    if window not in TIMELINE_WINDOWS:
        raise bad_request("Parámetro `window` inválido (24h o 7d).")
    return window


def _is_admin(membership) -> bool:
    return role_at_least(membership.role, Role.ADMIN)


class MonitorListView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        monitors = list(_monitor_queryset(project_obj).order_by("name", "id"))
        environment = request.query_params.get("environment") or None
        return Response(monitor_dicts(monitors, _window(request), environment))

    def post(self, request, org, project):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        serializer = MonitorSerializer(data=request.data, context={"project": project_obj})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if Monitor.objects.filter(project=project_obj).count() >= MAX_MONITORS_PER_PROJECT:
            raise bad_request("El proyecto alcanzó el máximo de monitores cron.")
        slug = data.get("slug") or normalize_slug(data.get("name"))
        if not slug or slug in RESERVED_MONITOR_SLUGS:
            raise bad_request("No se pudo generar un slug válido; indica uno.")
        monitor = Monitor(project=project_obj, slug=slug, name=data.get("name") or slug)
        _apply_fields(monitor, data, MONITOR_FIELDS)
        monitor.apply_schedule(data["parsed_schedule"])
        try:
            with transaction.atomic():
                monitor.save()
        except IntegrityError:
            raise Conflict("Ya existe un monitor con ese slug en el proyecto.") from None
        return Response(monitor_dicts([_get_monitor(project_obj, slug)])[0], status=status.HTTP_201_CREATED)


class MonitorDetailView(APIView):
    def get(self, request, org, project, slug):
        _, project_obj = get_project(request, org, project)
        monitor = _get_monitor(project_obj, slug)
        environment = request.query_params.get("environment") or None
        return Response(monitor_dicts([monitor], _window(request), environment)[0])

    def patch(self, request, org, project, slug):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        monitor = _get_monitor(project_obj, slug)
        serializer = MonitorSerializer(data=request.data, context={"project": project_obj, "instance": monitor})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        changed = _apply_fields(monitor, data, MONITOR_FIELDS)
        if "slug" in data and data["slug"] != monitor.slug:
            if Monitor.objects.filter(project=project_obj, slug=data["slug"]).exists():
                raise Conflict("Ya existe un monitor con ese slug en el proyecto.")
            monitor.slug = data["slug"]
            changed.append("slug")
        schedule_changed = "parsed_schedule" in data and data["parsed_schedule"] != monitor.schedule
        if schedule_changed:
            monitor.apply_schedule(data["parsed_schedule"])
            changed += ["schedule_type", "crontab", "interval_value", "interval_unit", "timezone"]
        if changed:
            monitor.save(update_fields=[*set(changed), "updated_at"])
        if schedule_changed or "status" in data:
            # Re-anchor expectations so a schedule change or an un-pause never reports stale misses.
            now = timezone.now()
            for env in monitor.environments.filter(next_checkin__isnull=False):
                env.next_checkin = monitor.schedule.next_after(max(env.last_checkin or now, now))
                env.save(update_fields=["next_checkin"])
        return Response(monitor_dicts([_get_monitor(project_obj, monitor.slug)])[0])

    put = patch

    def delete(self, request, org, project, slug):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        _get_monitor(project_obj, slug).delete()
        return no_content()


class MonitorCheckInsView(APIView):
    def get(self, request, org, project, slug):
        _, project_obj = get_project(request, org, project)
        monitor = _get_monitor(project_obj, slug)
        checkins = CheckIn.objects.filter(monitor=monitor).select_related("monitor_environment")
        environment = request.query_params.get("environment")
        if environment:
            checkins = checkins.filter(monitor_environment__environment=environment)
        status_filter = request.query_params.get("status")
        if status_filter:
            if status_filter not in CheckInStatus.values:
                raise bad_request("Parámetro `status` inválido.")
            checkins = checkins.filter(status=status_filter)
        total = checkins.count()
        page, limit, offset, pages = paginate(request, total, default_limit=50)
        rows = checkins.order_by("-created_at", "-id")[offset : offset + limit]
        return Response({"results": [checkin_dict(c) for c in rows], "total": total, "page": page, "pages": pages})


class MonitorIncidentsView(APIView):
    def get(self, request, org, project, slug):
        _, project_obj = get_project(request, org, project)
        monitor = _get_monitor(project_obj, slug)
        incidents = MonitorIncident.objects.filter(monitor=monitor).select_related("monitor_environment")[:100]
        return Response([incident_dict(i) for i in incidents])


class MonitorTestNotificationView(APIView):
    def post(self, request, org, project, slug):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        notify.queue_test(_get_monitor(project_obj, slug))
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)


class SchedulePreviewView(APIView):
    def post(self, request, org, project):
        get_project(request, org, project)
        try:
            schedule = parse_schedule(request.data.get("schedule"), request.data.get("timezone") or "UTC")
        except ScheduleError as exc:
            raise bad_request(str(exc)) from None
        upcoming = schedule.upcoming(timezone.now(), 5)
        return Response(
            {"schedule": schedule.as_config(), "timezone": schedule.timezone, "nextRuns": [iso(t) for t in upcoming]}
        )


# --- uptime monitors -----------------------------------------------------------------------------


class UptimeSerializer(AlertTargetsSerializer):
    name = serializers.CharField(max_length=128, trim_whitespace=True, required=False)
    url = HttpUrlField(max_length=2000, required=False)
    method = serializers.ChoiceField(choices=UPTIME_METHODS, required=False)
    headers = serializers.DictField(child=serializers.CharField(allow_blank=True, max_length=2000), required=False)
    body = serializers.CharField(allow_blank=True, max_length=10_000, required=False, trim_whitespace=False)
    intervalMinutes = serializers.ChoiceField(choices=UPTIME_INTERVALS, required=False)
    timeoutSeconds = serializers.IntegerField(min_value=1, max_value=30, required=False)
    expectedStatus = serializers.CharField(max_length=100, required=False)
    responseContains = serializers.CharField(max_length=500, allow_blank=True, required=False, trim_whitespace=False)
    followRedirects = serializers.BooleanField(required=False)
    environment = serializers.CharField(max_length=64, allow_blank=True, required=False)
    active = serializers.BooleanField(required=False)
    failureThreshold = serializers.IntegerField(min_value=1, max_value=20, required=False)
    recoveryThreshold = serializers.IntegerField(min_value=1, max_value=20, required=False)
    sslWarningDays = serializers.IntegerField(min_value=0, max_value=365, required=False)

    def validate_url(self, value):
        parts = urlsplit(value)
        if parts.username or parts.password:
            raise serializers.ValidationError("No incluyas credenciales en la URL; usa encabezados.")
        return value

    def validate_headers(self, value):
        if len(value) > 30:
            raise serializers.ValidationError("Demasiados encabezados (máximo 30).")
        clean = {}
        for name, header_value in value.items():
            name = name.strip()
            if not name or any(c in name for c in " :\r\n\t") or name.lower() in FORBIDDEN_HEADERS:
                raise serializers.ValidationError(f"Encabezado no permitido: {name or '(vacío)'}.")
            if "\r" in header_value or "\n" in header_value:
                raise serializers.ValidationError(f"Valor inválido para el encabezado {name}.")
            clean[name] = header_value
        return clean

    def validate_expectedStatus(self, value):  # noqa: N802
        try:
            parse_expected_status(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return value.replace(" ", "")

    def validate(self, attrs):
        if self.context.get("instance") is None:
            if not attrs.get("url"):
                raise serializers.ValidationError({"url": ["Indica la URL a monitorear."]})
        return attrs


UPTIME_FIELDS = {
    "name": "name",
    "url": "url",
    "method": "method",
    "headers": "headers",
    "body": "body",
    "intervalMinutes": "interval_minutes",
    "timeoutSeconds": "timeout_seconds",
    "expectedStatus": "expected_status",
    "responseContains": "response_contains",
    "followRedirects": "follow_redirects",
    "environment": "environment",
    "active": "active",
    "failureThreshold": "failure_threshold",
    "recoveryThreshold": "recovery_threshold",
    "sslWarningDays": "ssl_warning_days",
    **ALERT_FIELDS,
}


def _uptime_percentages(ids: list[int], now: datetime) -> dict[int, dict]:
    out: dict[int, dict] = {i: {"24h": None, "7d": None, "30d": None} for i in ids}
    for label, delta in (("24h", timedelta(hours=24)), ("7d", timedelta(days=7)), ("30d", timedelta(days=30))):
        rows = (
            UptimeCheck.objects.filter(monitor_id__in=ids, checked_at__gte=now - delta)
            .values("monitor_id")
            .annotate(total=Count("id"), up=Count("id", filter=Q(status="up")))
            .order_by()
        )
        for row in rows:
            if row["total"]:
                out[row["monitor_id"]][label] = round(100.0 * row["up"] / row["total"], 3)
    return out


def _hourly_response(ids: list[int], hours: int, now: datetime) -> dict[int, list[dict]]:
    current = now.replace(minute=0, second=0, microsecond=0)
    start = current - timedelta(hours=hours - 1)
    out = {i: [{"avgMs": None, "up": 0, "down": 0} for _ in range(hours)] for i in ids}
    rows = (
        UptimeCheck.objects.filter(monitor_id__in=ids, checked_at__gte=start)
        .annotate(bucket=TruncHour("checked_at"))
        .values("monitor_id", "bucket")
        .annotate(
            avg=Avg("response_time_ms", filter=Q(status="up")),
            up=Count("id", filter=Q(status="up")),
            down=Count("id", filter=Q(status="down")),
        )
        .order_by()
    )
    for row in rows:
        index = int((row["bucket"] - start).total_seconds() // 3600)
        if 0 <= index < hours:
            out[row["monitor_id"]][index] = {
                "avgMs": round(row["avg"]) if row["avg"] is not None else None,
                "up": row["up"],
                "down": row["down"],
            }
    return out


def _mask_headers(headers: dict, full: bool) -> dict:
    return dict(headers or {}) if full else {k: "••••" for k in (headers or {})}


def uptime_check_dict(check: UptimeCheck) -> dict:
    return {
        "id": check.pk,
        "status": check.status,
        "statusCode": check.status_code,
        "responseTimeMs": check.response_time_ms,
        "error": check.error or None,
        "finalUrl": check.final_url or None,
        "checkedAt": iso(check.checked_at),
    }


def uptime_incident_dict(incident: UptimeIncident) -> dict:
    return {
        "id": incident.pk,
        "startedAt": iso(incident.started_at),
        "resolvedAt": iso(incident.resolved_at),
        "downtimeSeconds": incident.downtime_seconds,
        "error": incident.error or None,
        "statusCode": incident.status_code,
    }


def uptime_dicts(monitors: list[UptimeMonitor], full_headers: bool) -> list[dict]:
    now = timezone.now()
    ids = [m.pk for m in monitors]
    percentages = _uptime_percentages(ids, now)
    series = _hourly_response(ids, 24, now)
    open_incidents = {
        i.monitor_id: i for i in UptimeIncident.objects.filter(monitor_id__in=ids, resolved_at__isnull=True)
    }
    last_checks = {}
    for monitor in monitors:
        last_checks[monitor.pk] = UptimeCheck.objects.filter(monitor=monitor).order_by("-checked_at", "-id").first()
    out = []
    for monitor in monitors:
        hours = series[monitor.pk]
        values = [h["avgMs"] for h in hours if h["avgMs"] is not None]
        incident = open_incidents.get(monitor.pk)
        last = last_checks[monitor.pk]
        out.append(
            {
                "id": monitor.pk,
                "name": monitor.name,
                "url": monitor.url,
                "method": monitor.method,
                "headers": _mask_headers(monitor.headers, full_headers),
                "body": monitor.body if full_headers else ("••••" if monitor.body else ""),
                "intervalMinutes": monitor.interval_minutes,
                "timeoutSeconds": monitor.timeout_seconds,
                "expectedStatus": monitor.expected_status,
                "responseContains": monitor.response_contains,
                "followRedirects": monitor.follow_redirects,
                "environment": monitor.environment or None,
                "active": monitor.active,
                "failureThreshold": monitor.failure_threshold,
                "recoveryThreshold": monitor.recovery_threshold,
                "sslWarningDays": monitor.ssl_warning_days,
                **_alert_targets_dict(monitor),
                "status": monitor.status if monitor.active else "paused",
                "lastCheckedAt": iso(monitor.last_checked_at),
                "nextCheckAt": iso(monitor.next_check_at) if monitor.active else None,
                "sslExpiresAt": iso(monitor.ssl_expires_at),
                "sslDaysLeft": cert_days_left(monitor.ssl_expires_at, now),
                "uptime": percentages[monitor.pk],
                "avgResponseMs24h": round(sum(values) / len(values)) if values else None,
                "series24h": [h["avgMs"] for h in hours],
                "openIncident": uptime_incident_dict(incident) if incident else None,
                "lastCheck": uptime_check_dict(last) if last else None,
                "createdAt": iso(monitor.created_at),
            }
        )
    return out


def _get_uptime(project, monitor_id) -> UptimeMonitor:
    monitor = UptimeMonitor.objects.filter(project=project, pk=monitor_id).first()
    if monitor is None:
        raise exceptions.NotFound("Monitor de uptime no encontrado.")
    return monitor


class UptimeListView(APIView):
    def get(self, request, org, project):
        membership, project_obj = get_project(request, org, project)
        monitors = list(UptimeMonitor.objects.filter(project=project_obj).order_by("name", "id"))
        return Response(uptime_dicts(monitors, _is_admin(membership)))

    def post(self, request, org, project):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        serializer = UptimeSerializer(data=request.data, context={"project": project_obj})
        serializer.is_valid(raise_exception=True)
        if UptimeMonitor.objects.filter(project=project_obj).count() >= MAX_UPTIME_MONITORS_PER_PROJECT:
            raise bad_request("El proyecto alcanzó el máximo de monitores de uptime.")
        data = serializer.validated_data
        monitor = UptimeMonitor(project=project_obj)
        _apply_fields(monitor, data, UPTIME_FIELDS)
        if not monitor.name:
            monitor.name = (urlsplit(monitor.url).hostname or monitor.url)[:128]
        monitor.next_check_at = timezone.now()
        monitor.save()
        return Response(uptime_dicts([monitor], True)[0], status=status.HTTP_201_CREATED)


class UptimeDetailView(APIView):
    def get(self, request, org, project, monitor_id):
        membership, project_obj = get_project(request, org, project)
        return Response(uptime_dicts([_get_uptime(project_obj, monitor_id)], _is_admin(membership))[0])

    def patch(self, request, org, project, monitor_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        monitor = _get_uptime(project_obj, monitor_id)
        serializer = UptimeSerializer(data=request.data, context={"project": project_obj, "instance": monitor})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        was_active, old_interval = monitor.active, monitor.interval_minutes
        changed = _apply_fields(monitor, data, UPTIME_FIELDS)
        if (monitor.active and not was_active) or monitor.interval_minutes != old_interval:
            monitor.next_check_at = timezone.now()
            changed.append("next_check_at")
        if changed:
            monitor.save(update_fields=[*set(changed), "updated_at"])
        return Response(uptime_dicts([monitor], True)[0])

    put = patch

    def delete(self, request, org, project, monitor_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        _get_uptime(project_obj, monitor_id).delete()
        return no_content()


class UptimeChecksView(APIView):
    def get(self, request, org, project, monitor_id):
        _, project_obj = get_project(request, org, project)
        monitor = _get_uptime(project_obj, monitor_id)
        checks = UptimeCheck.objects.filter(monitor=monitor)
        status_filter = request.query_params.get("status")
        if status_filter in ("up", "down"):
            checks = checks.filter(status=status_filter)
        total = checks.count()
        page, limit, offset, pages = paginate(request, total, default_limit=50)
        rows = checks.order_by("-checked_at", "-id")[offset : offset + limit]
        return Response({"results": [uptime_check_dict(c) for c in rows], "total": total, "page": page, "pages": pages})


class UptimeIncidentsView(APIView):
    def get(self, request, org, project, monitor_id):
        _, project_obj = get_project(request, org, project)
        monitor = _get_uptime(project_obj, monitor_id)
        return Response([uptime_incident_dict(i) for i in UptimeIncident.objects.filter(monitor=monitor)[:100]])


class UptimeSeriesView(APIView):
    """Response-time chart: raw checks for 24h, hourly averages for 7d / 30d."""

    def get(self, request, org, project, monitor_id):
        _, project_obj = get_project(request, org, project)
        monitor = _get_uptime(project_obj, monitor_id)
        window = request.query_params.get("window") or "24h"
        now = timezone.now()
        if window == "24h":
            rows = (
                UptimeCheck.objects.filter(monitor=monitor, checked_at__gte=now - timedelta(hours=24))
                .order_by("checked_at", "id")
                .values_list("checked_at", "response_time_ms", "status")[:2000]
            )
            points = [{"t": iso(t), "ms": ms, "status": s} for t, ms, s in rows]
            return Response({"window": window, "bucketSeconds": None, "points": points})
        hours = {"7d": 168, "30d": 720}.get(window)
        if hours is None:
            raise bad_request("Parámetro `window` inválido (24h, 7d o 30d).")
        start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=hours - 1)
        buckets = _hourly_response([monitor.pk], hours, now)[monitor.pk]
        points = [
            {"t": iso(start + timedelta(hours=i)), "ms": b["avgMs"], "up": b["up"], "down": b["down"]}
            for i, b in enumerate(buckets)
        ]
        return Response({"window": window, "bucketSeconds": 3600, "points": points})


class UptimeCheckNowView(APIView):
    """Run the monitor's check right away and record it (admin+)."""

    def post(self, request, org, project, monitor_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        monitor = _get_uptime(project_obj, monitor_id)
        result = run_check(CheckSpec.from_monitor(monitor))
        check = record_result(monitor, result)
        return Response(uptime_check_dict(check))


class UptimeTestView(APIView):
    """Try an (unsaved) configuration: same SSRF rules, nothing is stored (admin+)."""

    def post(self, request, org, project):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        serializer = UptimeSerializer(data=request.data, context={"project": project_obj})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        spec = CheckSpec(
            url=data["url"],
            method=data.get("method", "GET"),
            headers=data.get("headers", {}),
            body=data.get("body", ""),
            timeout=data.get("timeoutSeconds", 10),
            expected_status=data.get("expectedStatus", "2xx"),
            response_contains=data.get("responseContains", ""),
            follow_redirects=data.get("followRedirects", True),
        )
        result = run_check(spec)
        now = timezone.now()
        return Response(
            {
                "status": result.status,
                "statusCode": result.status_code,
                "responseTimeMs": result.response_time_ms,
                "error": result.error or None,
                "finalUrl": result.final_url or None,
                "sslExpiresAt": iso(result.ssl_expires_at),
                "sslDaysLeft": cert_days_left(result.ssl_expires_at, now),
            }
        )


class UptimeTestNotificationView(APIView):
    def post(self, request, org, project, monitor_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        notify.queue_test(_get_uptime(project_obj, monitor_id))
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)
