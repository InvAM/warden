"""Web API of the servers feature (session auth; members read, admins change alerts and settings).

Endpoints under `/api/orgs/{org}/servers...` and `/api/orgs/{org}/projects/{project}/servers...` (see
docs/features/servers.md). Project-level data (units, vhosts, folders, databases) is only shown for projects the
member can see; host-level data (CPU, memory, disks, network) for every member of the organization.
"""

from datetime import UTC, datetime, timedelta

from django.db.models import Q
from django.utils import timezone
from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import APIView

from access import audit
from access.platform import check_retention, require_platform_admin
from alerts.schema import SchemaError, masked_actions
from orgs.models import Membership, role_at_least
from orgs.services import recipient_user_ids
from warden.api import bad_request, get_membership, get_project, int_param, iso, no_content, visible_projects

from . import alerting, catalog, conf
from .models import (
    Host,
    HostProject,
    HourPoint,
    MinutePoint,
    RuleKind,
    Series,
    ServerAlertRule,
    ServerIncident,
    ServerSettings,
    Severity,
)

# period -> (span, bucket seconds, point model)
PERIODS = {
    "1h": (timedelta(hours=1), 60, MinutePoint),
    "6h": (timedelta(hours=6), 300, MinutePoint),
    "24h": (timedelta(hours=24), 600, MinutePoint),
    "7d": (timedelta(days=7), 3600, HourPoint),
    "30d": (timedelta(days=30), 6 * 3600, HourPoint),
}
MAX_METRICS = 20
SPARK_MINUTES = 60
USAGE_WINDOW = timedelta(hours=1)


def _epoch(dt: datetime) -> int:
    return int(dt.timestamp())


def _is_admin(membership: Membership) -> bool:
    return role_at_least(membership.role, "admin")


def _get_host(membership: Membership, host_id) -> Host:
    host = Host.objects.filter(organization_id=membership.organization_id, pk=host_id).first()
    if host is None:
        raise exceptions.NotFound("Servidor no encontrado.")
    return host


def _silent_minutes(organization) -> float:
    rule = ServerAlertRule.objects.filter(organization=organization, kind=RuleKind.SILENT, enabled=True).first()
    return rule.threshold if rule is not None else alerting.SILENT_MINUTES


def _open_severities(organization) -> dict[int, set[str]]:
    out: dict[int, set[str]] = {}
    rows = ServerIncident.objects.filter(organization=organization, resolved_at__isnull=True)
    for host_id, severity in rows.values_list("host_id", "severity"):
        out.setdefault(host_id, set()).add(severity)
    return out


def host_status(host: Host, now, silent_minutes: float, severities: set[str]) -> str:
    if (now - host.last_seen).total_seconds() > silent_minutes * 60:
        return "silent"
    if Severity.CRITICAL in severities:
        return "critical"
    if Severity.WARNING in severities:
        return "warning"
    return "ok"


def _sparklines(hosts: list[Host], now) -> dict[int, list[float | None]]:
    start = (now - timedelta(minutes=SPARK_MINUTES - 1)).replace(second=0, microsecond=0)
    series = dict(
        Series.objects.filter(host__in=hosts, project__isnull=True, metric="cpu.percent").values_list("id", "host_id")
    )
    out: dict[int, list[float | None]] = {h.pk: [None] * SPARK_MINUTES for h in hosts}
    rows = MinutePoint.objects.filter(series_id__in=series, ts__gte=start)
    for sid, ts, n, total in rows.values_list("series_id", "ts", "n", "sum"):
        index = int((ts - start).total_seconds() // 60)
        if 0 <= index < SPARK_MINUTES and n:
            out[series[sid]][index] = round(total / n, 1)
    return out


def _max_disk(current: dict) -> dict | None:
    mounts = [m for m in current.get("mounts") or [] if isinstance(m, dict) and m.get("usedPercent") is not None]
    if not mounts:
        return None
    worst = max(mounts, key=lambda m: m["usedPercent"])
    return {"mount": worst.get("mount"), "usedPercent": worst["usedPercent"], "free": worst.get("free")}


def host_dict(host: Host, now, silent_minutes: float, severities: set[str]) -> dict:
    current = host.current or {}
    memory = current.get("memory") if isinstance(current.get("memory"), dict) else {}
    cpu = current.get("cpu") if isinstance(current.get("cpu"), dict) else {}
    return {
        "id": host.pk,
        "name": host.name,
        "hostname": host.hostname,
        "os": host.os,
        "kernel": host.kernel,
        "agentVersion": host.agent_version,
        "cpuCount": host.cpu_count,
        "memTotal": host.mem_total,
        "bootTime": iso(host.boot_time),
        "labels": host.labels,
        "firstSeen": iso(host.first_seen),
        "lastSeen": iso(host.last_seen),
        "currentAt": iso(host.current_at),
        "status": host_status(host, now, silent_minutes, severities),
        "cpu": cpu.get("percent"),
        "memory": memory.get("usedPercent"),
        "disk": _max_disk(current),
        "load": current.get("load"),
        "uptime": current.get("uptime"),
    }


def _visible_links(membership: Membership, hosts) -> dict[int, list[HostProject]]:
    visible = visible_projects(membership)
    out: dict[int, list[HostProject]] = {}
    links = HostProject.objects.filter(host__in=hosts, project__in=visible).select_related("project")
    for link in links.order_by("project__name"):
        out.setdefault(link.host_id, []).append(link)
    return out


def _project_brief(project) -> dict:
    return {"id": project.pk, "slug": project.slug, "name": project.name, "platform": project.platform}


def project_usage(links: list[HostProject], now) -> dict[tuple[int, int], dict]:
    """Last hour per (host, project): CPU / memory (latest and average), requests per minute, 5xx, p95, disk."""
    if not links:
        return {}
    since = now - USAGE_WINDOW
    keys = {(link.host_id, link.project_id) for link in links}
    q = Q()
    for host_id, project_id in keys:
        q |= Q(host_id=host_id, project_id=project_id)
    series = list(
        Series.objects.filter(
            q, metric__in=["project.cpu", "project.memory", "http.requests", "http.5xx", "http.p95", "path.bytes"]
        ).values_list("id", "host_id", "project_id", "metric")
    )
    info = {sid: (host_id, project_id, metric) for sid, host_id, project_id, metric in series}
    usage: dict[tuple[int, int], dict] = {
        key: {
            "cpu": None,
            "cpuAvg": None,
            "memory": None,
            "requestsPerMin": None,
            "errors5xx": None,
            "p95": None,
            "diskBytes": None,
        }
        for key in keys
    }
    sums: dict[tuple, list[float]] = {}
    latest: dict[tuple, tuple] = {}
    latest_folder: dict[int, tuple] = {}  # per series: every folder of the project counts
    rows = MinutePoint.objects.filter(series_id__in=info, ts__gte=since)
    for sid, ts, n, total, last in rows.values_list("series_id", "ts", "n", "sum", "last"):
        host_id, project_id, metric = info[sid]
        if metric == "path.bytes":
            if sid not in latest_folder or ts > latest_folder[sid][0]:
                latest_folder[sid] = (ts, last)
            continue
        key = (host_id, project_id, metric)
        acc = sums.setdefault(key, [0.0, 0])
        acc[0] += total
        acc[1] += n
        if key not in latest or ts > latest[key][0]:
            latest[key] = (ts, last, total / n if n else None)
    for (host_id, project_id, metric), (total, n) in sums.items():
        u = usage[(host_id, project_id)]
        if metric == "project.cpu":
            u["cpu"] = _round(latest[(host_id, project_id, metric)][2])
            u["cpuAvg"] = _round(total / n if n else None)
        elif metric == "project.memory":
            u["memory"] = latest[(host_id, project_id, metric)][2]
        elif metric == "http.requests":
            u["requestsPerMin"] = _round(total / 60.0)
        elif metric == "http.5xx":
            u["errors5xx"] = int(total)
        elif metric == "http.p95":
            u["p95"] = _round(total / n if n else None)
    for sid, (_, last) in latest_folder.items():
        host_id, project_id, _ = info[sid]
        u = usage[(host_id, project_id)]
        u["diskBytes"] = (u["diskBytes"] or 0) + last
    return usage


def _round(value, digits: int = 2):
    return None if value is None else round(value, digits)


def link_dict(link: HostProject, usage: dict | None) -> dict:
    current = link.current or {}
    return {
        "project": _project_brief(link.project),
        "firstSeen": iso(link.first_seen),
        "lastSeen": iso(link.last_seen),
        "units": current.get("units") or [],
        "paths": current.get("paths") or [],
        "databases": current.get("databases") or [],
        "vhosts": current.get("vhosts") or {},
        "usage": usage or {},
    }


def incident_dict(incident: ServerIncident, visible_ids: set[int]) -> dict:
    project = incident.project if incident.project_id in visible_ids else None
    return {
        "id": incident.pk,
        "kind": incident.rule.kind,
        "title": alerting._what(incident),
        "severity": incident.severity,
        "host": {"id": incident.host_id, "name": incident.host.name},
        "project": _project_brief(project) if project is not None else None,
        "target": incident.target if incident.project_id is None or project is not None else "",
        "startedAt": iso(incident.started_at),
        "resolvedAt": iso(incident.resolved_at),
        "threshold": incident.threshold,
        "lastValue": incident.last_value,
        "peakValue": incident.peak_value,
    }


def _period(request) -> str:
    period = request.query_params.get("period") or "24h"
    if period not in PERIODS:
        raise bad_request(f"`period` debe ser uno de {', '.join(PERIODS)}.")
    return period


def _metric_list(request) -> list[str]:
    raw = request.query_params.get("metrics") or ""
    metrics = [m.strip() for m in raw.split(",") if m.strip()]
    if not metrics:
        raise bad_request("Indica `metrics` (p. ej. cpu.percent,mem.used_percent).")
    if len(metrics) > MAX_METRICS:
        raise bad_request(f"Máximo {MAX_METRICS} métricas por consulta.")
    unknown = [m for m in metrics if m not in catalog.METRICS]
    if unknown:
        raise bad_request(f"Métrica desconocida: {unknown[0]}.")
    return metrics


def series_payload(series: list[Series], period: str, now) -> dict:
    span, step, model = PERIODS[period]
    end = now
    start = datetime.fromtimestamp((_epoch(now - span) // step) * step, tz=UTC)
    by_id = {s.pk: s for s in series}
    buckets: dict[int, dict[int, list]] = {sid: {} for sid in by_id}
    rows = model.objects.filter(series_id__in=by_id, ts__gte=start, ts__lte=end)
    for sid, ts, n, total, high in rows.values_list("series_id", "ts", "n", "sum", "max"):
        bucket = (_epoch(ts) // step) * step
        acc = buckets[sid].get(bucket)
        if acc is None:
            buckets[sid][bucket] = [n, total, high]
        else:
            acc[0] += n
            acc[1] += total
            acc[2] = max(acc[2], high)
    out = []
    for sid, s in by_id.items():
        spec = catalog.METRICS[s.metric]
        points = []
        for bucket, (n, total, high) in sorted(buckets[sid].items()):
            if spec.agg == "sum":
                value = total / (step / 60)  # counts are shown per minute, whatever the bucket size
            else:
                value = total / n if n else None
            points.append([bucket, _round(value, 3), _round(high, 3)])
        out.append(
            {
                "metric": s.metric,
                "label": spec.label,
                "unit": spec.unit,
                "agg": spec.agg,
                "perMinute": spec.agg == "sum",
                "target": s.target,
                "project": s.project.slug if s.project_id else None,
                "points": points,
            }
        )
    out.sort(key=lambda d: (d["metric"], d["target"]))
    return {"period": period, "step": step, "start": iso(start), "end": iso(end), "series": out}


# --- organization ------------------------------------------------------------------------------------------


class ServerListView(APIView):
    """`GET /api/orgs/{org}/servers`: hosts with status, current values, last-hour CPU and visible projects."""

    def get(self, request, org):
        membership = get_membership(request, org)
        organization = membership.organization
        now = timezone.now()
        hosts = list(Host.objects.filter(organization=organization))
        silent = _silent_minutes(organization)
        severities = _open_severities(organization)
        sparks = _sparklines(hosts, now)
        links = _visible_links(membership, hosts)
        open_counts: dict[int, dict[str, int]] = {}
        for host_id, severity in ServerIncident.objects.filter(
            organization=organization, resolved_at__isnull=True
        ).values_list("host_id", "severity"):
            counts = open_counts.setdefault(host_id, {"critical": 0, "warning": 0})
            counts[severity] = counts.get(severity, 0) + 1
        results = []
        for host in hosts:
            item = host_dict(host, now, silent, severities.get(host.pk, set()))
            item["sparkline"] = sparks.get(host.pk, [])
            item["projects"] = [_project_brief(link.project) for link in links.get(host.pk, [])]
            item["incidents"] = open_counts.get(host.pk, {"critical": 0, "warning": 0})
            results.append(item)
        order = {"critical": 0, "warning": 1, "silent": 2, "ok": 3}
        results.sort(key=lambda h: (order[h["status"]], h["name"]))
        return Response({"hosts": results, "silentMinutes": silent, "canManage": _is_admin(membership)})


class ServerDetailView(APIView):
    """`GET /api/orgs/{org}/servers/{id}`: the host, its mounts / disks / network, projects and open incidents.
    `DELETE` (admin): forget the host and its data (it comes back if its agent keeps sending)."""

    def get(self, request, org, host_id):
        membership = get_membership(request, org)
        host = _get_host(membership, host_id)
        now = timezone.now()
        silent = _silent_minutes(membership.organization)
        severities = _open_severities(membership.organization).get(host.pk, set())
        links = _visible_links(membership, [host]).get(host.pk, [])
        usage = project_usage(links, now)
        visible_ids = {link.project_id for link in links}
        incidents = (
            ServerIncident.objects.filter(host=host, resolved_at__isnull=True)
            .filter(Q(project__isnull=True) | Q(project_id__in=visible_ids))
            .select_related("rule", "host", "project")
        )
        current = host.current or {}
        return Response(
            {
                "host": {**host_dict(host, now, silent, severities), "current": current},
                "projects": [link_dict(link, usage.get((link.host_id, link.project_id))) for link in links],
                "incidents": [incident_dict(i, visible_ids) for i in incidents],
                "canManage": _is_admin(membership),
            }
        )

    def delete(self, request, org, host_id):
        membership = get_membership(request, org, "admin")
        require_platform_admin(request, "eliminar servidores y sus métricas")
        host = _get_host(membership, host_id)
        audit.log(request, membership.organization, "server.delete", target=("server", host.pk, host.hostname))
        host.delete()
        return no_content()


class ServerSeriesView(APIView):
    """`GET /api/orgs/{org}/servers/{id}/series?metrics=cpu.percent,mem.used_percent&period=24h[&project=][&target=]`"""

    def get(self, request, org, host_id):
        membership = get_membership(request, org)
        host = _get_host(membership, host_id)
        metrics = _metric_list(request)
        period = _period(request)
        qs = Series.objects.filter(host=host, metric__in=metrics).select_related("project")
        slug = request.query_params.get("project")
        if slug:
            project = visible_projects(membership).filter(slug=slug).first()
            if project is None:
                raise exceptions.NotFound("Proyecto no encontrado.")
            qs = qs.filter(project=project)
        else:
            qs = qs.filter(project__isnull=True)
        target = request.query_params.get("target")
        if target is not None:
            qs = qs.filter(target=target)
        return Response(series_payload(list(qs[:200]), period, timezone.now()))


def _rule_dict(rule: ServerAlertRule, admin: bool) -> dict:
    return {
        "kind": rule.kind,
        "label": rule.get_kind_display(),
        "description": alerting.rule_text(rule),
        "enabled": rule.enabled,
        "threshold": rule.threshold,
        "warningThreshold": rule.warning_threshold,
        "minutes": rule.minutes,
        "minRequests": rule.min_requests,
        "actions": list(rule.actions) if admin else masked_actions(rule.actions),
        "updatedAt": iso(rule.updated_at),
    }


# (threshold range, warning allowed, minutes range)
RULE_LIMITS = {
    RuleKind.CPU: ((1, 100), True, (1, 60)),
    RuleKind.MEMORY: ((1, 100), True, (1, 60)),
    RuleKind.DISK: ((1, 100), True, (0, 0)),
    RuleKind.UNIT_DOWN: ((0, 0), False, (0, 0)),
    RuleKind.UNIT_RESTART: ((0, 0), False, (0, 1440)),
    RuleKind.SILENT: ((1, 1440), False, (0, 0)),
    RuleKind.HTTP_5XX: ((0.1, 100), True, (1, 60)),
}


def _number(value, low, high, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise bad_request(f"{what} debe estar entre {low:g} y {high:g}.")
    return float(value)


class ServerAlertsView(APIView):
    """`GET /api/orgs/{org}/servers/alerts`: the rules (created with defaults). `PUT` (admin) `{"rules": [...]}`."""

    def get(self, request, org):
        membership = get_membership(request, org)
        rules = alerting.ensure_rules(membership.organization)
        admin = _is_admin(membership)
        return Response({"rules": [_rule_dict(r, admin) for r in rules], "canManage": admin})

    def put(self, request, org):
        membership = get_membership(request, org, "admin")
        organization = membership.organization
        items = request.data.get("rules") if isinstance(request.data, dict) else None
        if not isinstance(items, list):
            raise bad_request("Envía `rules`: una lista de reglas.")
        rules = {r.kind: r for r in alerting.ensure_rules(organization)}
        member_ids = recipient_user_ids(organization)
        changed = []
        for item in items:
            if not isinstance(item, dict) or item.get("kind") not in rules:
                raise bad_request("Tipo de regla desconocido.")
            rule = rules[item["kind"]]
            (low, high), warning_ok, (min_low, min_high) = RULE_LIMITS[rule.kind]
            label = rule.get_kind_display()
            if "enabled" in item:
                if not isinstance(item["enabled"], bool):
                    raise bad_request("`enabled` debe ser true o false.")
                rule.enabled = item["enabled"]
            if "threshold" in item and high > 0:
                rule.threshold = _number(item["threshold"], low, high, f"El umbral de «{label}»")
            if "warningThreshold" in item and warning_ok:
                value = item["warningThreshold"]
                if value is None:
                    rule.warning_threshold = None
                else:
                    rule.warning_threshold = _number(value, low, high, f"El umbral de aviso de «{label}»")
                    if rule.warning_threshold >= rule.threshold:
                        raise bad_request(f"En «{label}» el umbral de aviso debe ser menor que el crítico.")
            if "minutes" in item and min_high > 0:
                rule.minutes = int(_number(item["minutes"], min_low, min_high, f"Los minutos de «{label}»"))
            if "minRequests" in item and rule.kind == RuleKind.HTTP_5XX:
                rule.min_requests = int(_number(item["minRequests"], 0, 1_000_000, "El mínimo de peticiones"))
            if "actions" in item:
                try:
                    rule.actions = alerting.normalize_actions(item["actions"], member_ids)
                except SchemaError as exc:
                    raise bad_request(str(exc)) from None
            changed.append(rule)
        for rule in changed:
            rule.save()
        return Response(
            {"rules": [_rule_dict(r, True) for r in alerting.ensure_rules(organization)], "canManage": True}
        )


class ServerAlertTestView(APIView):
    """`POST /api/orgs/{org}/servers/alerts/test` (admin) `{"actions": [...]}`: queue a test notification."""

    def post(self, request, org):
        membership = get_membership(request, org, "admin")
        organization = membership.organization
        raw = request.data.get("actions") if isinstance(request.data, dict) else None
        if raw is None:
            actions = alerting.ensure_rules(organization)[0].actions
        else:
            member_ids = recipient_user_ids(organization)
            try:
                actions = alerting.normalize_actions(raw, member_ids)
            except SchemaError as exc:
                raise bad_request(str(exc)) from None
        if not actions:
            raise bad_request("Agrega al menos un canal para la prueba.")
        notification = alerting.queue_test(organization, actions)
        return Response({"id": notification.pk, "status": notification.status}, status=202)


class ServerIncidentsView(APIView):
    """`GET /api/orgs/{org}/servers/incidents?status=open|all&host=&limit=`"""

    def get(self, request, org):
        membership = get_membership(request, org)
        visible_ids = set(visible_projects(membership).values_list("id", flat=True))
        qs = (
            ServerIncident.objects.filter(organization=membership.organization)
            .filter(Q(project__isnull=True) | Q(project_id__in=visible_ids))
            .select_related("rule", "host", "project")
        )
        if request.query_params.get("status", "open") == "open":
            qs = qs.filter(resolved_at__isnull=True)
        host = request.query_params.get("host")
        if host:
            if not host.isdecimal():
                raise bad_request("`host` inválido.")
            qs = qs.filter(host_id=int(host))
        limit = int_param(request, "limit", 50, 1, 200)
        return Response({"results": [incident_dict(i, visible_ids) for i in qs[:limit]]})


class ServerSettingsView(APIView):
    """`GET/PUT /api/orgs/{org}/servers/settings`: data retention (`null` = default)."""

    def _payload(self, organization, admin: bool) -> dict:
        row = ServerSettings.objects.filter(organization=organization).first()
        return {
            "minuteRetentionDays": row.minute_retention_days if row else None,
            "hourRetentionDays": row.hour_retention_days if row else None,
            "defaults": {
                "minuteRetentionDays": conf.minute_retention_days(),
                "hourRetentionDays": conf.hour_retention_days(),
            },
            "maxRetentionDays": conf.max_retention_days(),
            "canManage": admin,
        }

    def get(self, request, org):
        membership = get_membership(request, org)
        return Response(self._payload(membership.organization, _is_admin(membership)))

    def put(self, request, org):
        membership = get_membership(request, org, "admin")
        data = request.data if isinstance(request.data, dict) else {}
        row, _ = ServerSettings.objects.get_or_create(organization=membership.organization)
        top = conf.max_retention_days()
        for key, attr in (
            ("minuteRetentionDays", "minute_retention_days"),
            ("hourRetentionDays", "hour_retention_days"),
        ):
            if key in data:
                value = data[key]
                days = None if value is None else int(_number(value, 1, top, "Los días de retención"))
                default_days = (
                    conf.minute_retention_days() if attr == "minute_retention_days" else conf.hour_retention_days()
                )
                check_retention(request, membership.organization, days, default_days, "métricas de servidores")
                setattr(row, attr, days)
        minutes = row.minute_retention_days or conf.minute_retention_days()
        hours = row.hour_retention_days or conf.hour_retention_days()
        if hours < minutes:
            raise bad_request("La retención por hora debe ser al menos la retención por minuto.")
        row.save()
        return Response(self._payload(membership.organization, True))


# --- project -----------------------------------------------------------------------------------------------


class ProjectServersView(APIView):
    """`GET /api/orgs/{org}/projects/{project}/servers`: the hosts running the project, its usage on each."""

    def get(self, request, org, project):
        membership, project = get_project(request, org, project)
        now = timezone.now()
        links = list(HostProject.objects.filter(project=project).select_related("host", "project"))
        silent = _silent_minutes(membership.organization)
        severities = _open_severities(membership.organization)
        usage = project_usage(links, now)
        incidents = ServerIncident.objects.filter(project=project, resolved_at__isnull=True).select_related(
            "rule", "host", "project"
        )
        results = []
        for link in sorted(links, key=lambda link: link.host.name):
            results.append(
                {
                    "host": host_dict(link.host, now, silent, severities.get(link.host_id, set())),
                    **link_dict(link, usage.get((link.host_id, link.project_id))),
                }
            )
        return Response({"hosts": results, "incidents": [incident_dict(i, {project.pk}) for i in incidents]})


class ProjectServerSeriesView(APIView):
    """`GET .../projects/{project}/servers/series?host={id}&metrics=project.cpu,http.requests&period=24h`"""

    def get(self, request, org, project):
        membership, project = get_project(request, org, project)
        host_id = request.query_params.get("host", "")
        if not host_id.isdecimal():
            raise bad_request("Indica `host` (id del servidor).")
        host = _get_host(membership, int(host_id))
        metrics = _metric_list(request)
        qs = Series.objects.filter(host=host, project=project, metric__in=metrics).select_related("project")
        target = request.query_params.get("target")
        if target is not None:
            qs = qs.filter(target=target)
        return Response(series_payload(list(qs[:200]), _period(request), timezone.now()))
