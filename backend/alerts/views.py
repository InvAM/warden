"""Web API for issue alert rules, fire history and metric alerts (members read, admin+ manage)."""

import math
from datetime import UTC, datetime, timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from access import audit
from issues.models import LEVELS, base36
from orgs.models import Role, role_at_least
from orgs.services import recipient_user_ids
from warden.api import bad_request, get_project, int_param, iso, no_content, paginate

from . import schema
from .metric import close_open_incidents
from .models import (
    AI_AGGREGATES,
    AlertRule,
    MetricAggregate,
    MetricAlert,
    Notification,
    NotificationKind,
    RuleFireHistory,
    ThresholdType,
)
from .schema import SchemaError

SERIES_HOURS = 24
SERIES_BUCKET_MINUTES = 5

# --- output -----------------------------------------------------------------------------------


def _user_dict(user) -> dict | None:
    if user is None:
        return None
    return {"id": user.pk, "email": user.email, "name": user.display_name}


def _actions_for(actions: list, admin: bool) -> list:
    return list(actions or []) if admin else schema.masked_actions(actions)


def rule_dict(rule: AlertRule, admin: bool) -> dict:
    return {
        "id": rule.pk,
        "name": rule.name,
        "enabled": rule.enabled,
        "match": rule.match,
        "filterMatch": rule.filter_match,
        "conditions": rule.conditions,
        "filters": rule.filters,
        "actions": _actions_for(rule.actions, admin),
        "frequency": rule.frequency,
        "createdBy": _user_dict(rule.created_by),
        "createdAt": iso(rule.created_at),
        "updatedAt": iso(rule.updated_at),
        "lastFired": iso(rule.last_fired_at),
    }


def fire_dict(fire: RuleFireHistory) -> dict:
    issue = fire.issue
    notification = fire.notification
    return {
        "id": fire.pk,
        "firedAt": iso(fire.fired_at),
        "rule": {"id": fire.rule_id, "name": fire.rule.name},
        "issue": {
            "id": issue.pk,
            "shortId": f"{fire.project.short_prefix}-{base36(issue.short_id)}",
            "title": issue.title,
            "culprit": issue.culprit,
            "level": issue.level,
            "status": issue.status,
        }
        if issue
        else None,
        "eventId": fire.event_id or None,
        "reasons": fire.reasons,
        "notification": {
            "status": notification.status,
            "attempts": notification.attempts,
            "lastError": notification.last_error,
        }
        if notification
        else None,
    }


def metric_dict(alert: MetricAlert, admin: bool) -> dict:
    incident = alert.incidents.filter(resolved_at__isnull=True).first()
    return {
        "id": alert.pk,
        "name": alert.name,
        "enabled": alert.enabled,
        "aggregate": alert.aggregate,
        "query": {
            "environment": alert.environment,
            "level": alert.level,
            "unresolvedOnly": alert.unresolved_only,
            "agent": alert.agent,
        },
        "timeWindow": alert.time_window,
        "thresholdType": alert.threshold_type,
        "criticalThreshold": alert.critical_threshold,
        "warningThreshold": alert.warning_threshold,
        "resolveThreshold": alert.resolve_threshold,
        "actions": _actions_for(alert.actions, admin),
        "status": alert.status,
        "lastValue": alert.last_value,
        "lastEvaluatedAt": iso(alert.last_evaluated_at),
        "openIncident": {"id": incident.pk, "severity": incident.severity, "startedAt": iso(incident.started_at)}
        if incident
        else None,
        "createdBy": _user_dict(alert.created_by),
        "createdAt": iso(alert.created_at),
        "updatedAt": iso(alert.updated_at),
    }


def incident_dict(incident) -> dict:
    return {
        "id": incident.pk,
        "severity": incident.severity,
        "startedAt": iso(incident.started_at),
        "resolvedAt": iso(incident.resolved_at),
        "peakValue": incident.peak_value,
        "activities": [{"kind": a.kind, "value": a.value, "at": iso(a.at)} for a in incident.activities.all()],
    }


def metric_series(alert: MetricAlert, now=None) -> list[dict]:
    """Last 24 h of evaluated values, downsampled to the worst value per 5 minutes."""
    now = now or timezone.now()
    since = now - timedelta(hours=SERIES_HOURS)
    worst = max if alert.threshold_type == ThresholdType.ABOVE else min
    buckets: dict[int, float] = {}
    step = SERIES_BUCKET_MINUTES * 60
    for at, value in alert.samples.filter(at__gte=since).values_list("at", "value"):
        key = math.floor(at.timestamp() / step) * step
        buckets[key] = worst(buckets[key], value) if key in buckets else value
    return [{"at": iso(datetime.fromtimestamp(k, tz=UTC)), "value": v} for k, v in sorted(buckets.items())]


# --- input ------------------------------------------------------------------------------------


def _member_ids(project) -> set[int]:
    """Users an alert may notify by name: members and Pattern people."""
    return recipient_user_ids(project.organization)


def _name(data: dict) -> str:
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise SchemaError("El nombre es obligatorio.")
    if len(name.strip()) > 200:
        raise SchemaError("El nombre es demasiado largo (máximo 200 caracteres).")
    return name.strip()


def _bool(value, field: str) -> bool:
    if not isinstance(value, bool):
        raise SchemaError(f"`{field}` debe ser verdadero o falso.")
    return value


def parse_rule(data, project, partial: bool = False) -> dict:
    """Validated model fields from the request body (`partial` = PATCH)."""
    if not isinstance(data, dict):
        raise SchemaError("El cuerpo debe ser un objeto JSON.")
    parsers = {
        "name": ("name", lambda v: _name({"name": v})),
        "enabled": ("enabled", lambda v: _bool(v, "enabled")),
        "match": ("match", lambda v: schema.normalize_match(v, "any")),
        "filterMatch": ("filter_match", lambda v: schema.normalize_match(v, "all")),
        "conditions": ("conditions", schema.normalize_conditions),
        "filters": ("filters", schema.normalize_filters),
        "actions": ("actions", lambda v: schema.normalize_actions(v, member_ids=_member_ids(project))),
        "frequency": ("frequency", schema.normalize_frequency),
    }
    required = {"name", "conditions", "actions"}
    fields = {}
    for key, (field, parse) in parsers.items():
        if key in data or (not partial and key in required):
            fields[field] = parse(data.get(key))
    return fields


def _number(value, field: str, *, required: bool) -> float | None:
    if value is None or value == "":
        if required:
            raise SchemaError("El umbral crítico es obligatorio.")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SchemaError(f"`{field}` debe ser un número.")
    if not math.isfinite(value) or abs(value) > 1e12:
        raise SchemaError(f"`{field}` está fuera de rango.")
    return float(value)


def parse_metric(data, project, current: MetricAlert | None = None) -> dict:
    """Validated model fields. With `current` (PATCH) missing keys keep their values."""
    if not isinstance(data, dict):
        raise SchemaError("El cuerpo debe ser un objeto JSON.")
    partial = current is not None
    fields: dict = {}
    if "name" in data or not partial:
        fields["name"] = _name(data)
    if "enabled" in data:
        fields["enabled"] = _bool(data["enabled"], "enabled")
    if "aggregate" in data or not partial:
        aggregate = data.get("aggregate", MetricAggregate.COUNT)
        if aggregate not in MetricAggregate.values:
            raise SchemaError(f"Agregación inválida ({', '.join(f'`{v}`' for v in MetricAggregate.values)}).")
        fields["aggregate"] = aggregate
    if "query" in data or not partial:
        query = data.get("query") or {}
        if not isinstance(query, dict):
            raise SchemaError("`query` debe ser un objeto.")
        environment = query.get("environment") or ""
        if not isinstance(environment, str) or len(environment) > 64:
            raise SchemaError("Entorno inválido.")
        level = query.get("level") or ""
        if level and level not in LEVELS:
            raise SchemaError("Nivel inválido.")
        unresolved = query.get("unresolvedOnly", False)
        agent = query.get("agent") or ""
        if not isinstance(agent, str) or len(agent) > 200:
            raise SchemaError("Agente inválido.")
        fields.update(
            environment=environment.strip(),
            level=level,
            unresolved_only=_bool(unresolved, "unresolvedOnly"),
            agent=agent.strip(),
        )
    if "timeWindow" in data or not partial:
        window = data.get("timeWindow", 5)
        if window not in schema.TIME_WINDOWS or isinstance(window, bool):
            raise SchemaError("Ventana de tiempo inválida (1, 5, 15, 60 o 1440 minutos).")
        fields["time_window"] = int(window)
    if "thresholdType" in data or not partial:
        threshold_type = data.get("thresholdType", ThresholdType.ABOVE)
        if threshold_type not in ThresholdType.values:
            raise SchemaError("Comparación inválida (`above` o `below`).")
        fields["threshold_type"] = threshold_type
    for key, field in (
        ("criticalThreshold", "critical_threshold"),
        ("warningThreshold", "warning_threshold"),
        ("resolveThreshold", "resolve_threshold"),
    ):
        if key in data or not partial:
            fields[field] = _number(data.get(key), key, required=key == "criticalThreshold")
    if "actions" in data or not partial:
        fields["actions"] = schema.normalize_actions(
            data.get("actions") or [], member_ids=_member_ids(project), require=False
        )

    def value(field):
        return fields[field] if field in fields else getattr(current, field)

    # Filters that do not apply to the chosen metric are cleared, so the alert never hides a stale one.
    if "aggregate" in fields or "query" in fields:
        if value("aggregate") in AI_AGGREGATES:
            fields.update(level="", unresolved_only=False)
        else:
            fields["agent"] = ""

    above = value("threshold_type") == ThresholdType.ABOVE
    critical, warning, resolve = value("critical_threshold"), value("warning_threshold"), value("resolve_threshold")
    if critical is not None and critical < 0:
        raise SchemaError("Los umbrales no pueden ser negativos.")
    if warning is not None and (warning >= critical if above else warning <= critical):
        raise SchemaError(
            "El umbral de advertencia debe ser menor que el crítico."
            if above
            else "El umbral de advertencia debe ser mayor que el crítico."
        )
    if resolve is not None:
        trigger = warning if warning is not None else critical
        if resolve > trigger if above else resolve < trigger:
            raise SchemaError(
                "El umbral de resolución no puede superar al de advertencia/crítico."
                if above
                else "El umbral de resolución no puede ser menor que el de advertencia/crítico."
            )
    return fields


def _schema_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except SchemaError as exc:
        raise bad_request(str(exc)) from None


def _is_admin(membership) -> bool:
    return role_at_least(membership.role, Role.ADMIN)


# --- issue alert rules ------------------------------------------------------------------------


def _get_rule(project, rule_id) -> AlertRule:
    rule = AlertRule.objects.select_related("created_by").filter(project=project, pk=rule_id).first()
    if rule is None:
        raise exceptions.NotFound("Regla no encontrada.")
    return rule


class RuleListView(APIView):
    def get(self, request, org, project):
        membership, project_obj = get_project(request, org, project)
        rules = AlertRule.objects.filter(project=project_obj).select_related("created_by").order_by("name", "id")
        admin = _is_admin(membership)
        return Response([rule_dict(r, admin) for r in rules])

    def post(self, request, org, project):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        fields = _schema_call(parse_rule, request.data, project_obj)
        rule = AlertRule.objects.create(project=project_obj, created_by=request.user, **fields)
        audit.log(
            request, membership.organization, "alert_rule.create", target=rule, data={"project": project_obj.slug}
        )
        return Response(rule_dict(rule, True), status=status.HTTP_201_CREATED)


class RuleDetailView(APIView):
    def get(self, request, org, project, rule_id):
        membership, project_obj = get_project(request, org, project)
        return Response(rule_dict(_get_rule(project_obj, rule_id), _is_admin(membership)))

    def _update(self, request, org, project, rule_id, partial: bool):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        rule = _get_rule(project_obj, rule_id)
        fields = _schema_call(parse_rule, request.data, project_obj, partial=partial)
        changed = sorted(f for f, v in fields.items() if getattr(rule, f) != v)
        for field, value in fields.items():
            setattr(rule, field, value)
        rule.save()
        if changed:
            # Field names only: actions embed webhook URLs, which are secrets.
            audit.log(request, membership.organization, "alert_rule.update", target=rule, data={"changed": changed})
        return Response(rule_dict(rule, True))

    def put(self, request, org, project, rule_id):
        return self._update(request, org, project, rule_id, partial=False)

    def patch(self, request, org, project, rule_id):
        return self._update(request, org, project, rule_id, partial=True)

    def delete(self, request, org, project, rule_id):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        rule = _get_rule(project_obj, rule_id)
        audit.log(
            request, membership.organization, "alert_rule.delete", target=rule, data={"project": project_obj.slug}
        )
        rule.delete()
        return no_content()


class RuleTestView(APIView):
    def post(self, request, org, project, rule_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        rule = _get_rule(project_obj, rule_id)
        if not rule.actions:
            raise bad_request("La regla no tiene acciones configuradas.")
        Notification.objects.create(
            project=project_obj,
            kind=NotificationKind.TEST,
            rule=rule,
            actions=rule.actions,
            payload={"ruleId": rule.pk, "ruleName": rule.name},
        )
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)


class HistoryView(APIView):
    def get(self, request, org, project):
        _, project_obj = get_project(request, org, project)
        fires = RuleFireHistory.objects.filter(project=project_obj)
        rule_id = request.query_params.get("rule")
        if rule_id:
            if not rule_id.isdigit():
                raise bad_request("Parámetro `rule` inválido.")
            fires = fires.filter(rule_id=int(rule_id))
        total = fires.count()
        page, limit, offset, pages = paginate(request, total)
        rows = fires.select_related("rule", "issue", "notification", "project").order_by("-fired_at", "-id")[
            offset : offset + limit
        ]
        return Response({"results": [fire_dict(f) for f in rows], "total": total, "page": page, "pages": pages})


# --- metric alerts ----------------------------------------------------------------------------


def _get_metric(project, alert_id) -> MetricAlert:
    alert = MetricAlert.objects.select_related("created_by").filter(project=project, pk=alert_id).first()
    if alert is None:
        raise exceptions.NotFound("Alerta no encontrada.")
    return alert


# Changing any of these invalidates the current incident (it was opened under other rules).
_METRIC_DEFINITION = {
    "aggregate",
    "environment",
    "level",
    "unresolved_only",
    "time_window",
    "threshold_type",
    "critical_threshold",
    "warning_threshold",
    "resolve_threshold",
}


class MetricListView(APIView):
    def get(self, request, org, project):
        membership, project_obj = get_project(request, org, project)
        alerts = MetricAlert.objects.filter(project=project_obj).select_related("created_by").order_by("name", "id")
        admin = _is_admin(membership)
        return Response([metric_dict(a, admin) for a in alerts])

    def post(self, request, org, project):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        fields = _schema_call(parse_metric, request.data, project_obj)
        alert = MetricAlert.objects.create(project=project_obj, created_by=request.user, **fields)
        audit.log(
            request, membership.organization, "metric_alert.create", target=alert, data={"project": project_obj.slug}
        )
        return Response(metric_dict(alert, True), status=status.HTTP_201_CREATED)


class MetricDetailView(APIView):
    def get(self, request, org, project, alert_id):
        membership, project_obj = get_project(request, org, project)
        alert = _get_metric(project_obj, alert_id)
        limit = int_param(request, "incidents", 20, 1, 100)
        incidents = alert.incidents.prefetch_related("activities").order_by("-started_at", "-id")[:limit]
        data = metric_dict(alert, _is_admin(membership))
        data["incidents"] = [incident_dict(i) for i in incidents]
        data["series"] = metric_series(alert)
        return Response(data)

    def _update(self, request, org, project, alert_id, partial: bool):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        with transaction.atomic():
            alert = MetricAlert.objects.select_for_update().filter(project=project_obj, pk=alert_id).first()
            if alert is None:
                raise exceptions.NotFound("Alerta no encontrada.")
            fields = _schema_call(parse_metric, request.data, project_obj, alert if partial else None)
            changed = {f for f, v in fields.items() if getattr(alert, f) != v}
            for field, value in fields.items():
                setattr(alert, field, value)
            alert.save()
            if changed & _METRIC_DEFINITION or not alert.enabled:
                close_open_incidents(alert)
            if changed:
                audit.log(
                    request,
                    membership.organization,
                    "metric_alert.update",
                    target=alert,
                    data={"changed": sorted(changed)},
                )
        return Response(metric_dict(alert, True))

    def put(self, request, org, project, alert_id):
        return self._update(request, org, project, alert_id, partial=False)

    def patch(self, request, org, project, alert_id):
        return self._update(request, org, project, alert_id, partial=True)

    def delete(self, request, org, project, alert_id):
        membership, project_obj = get_project(request, org, project, Role.ADMIN)
        alert = _get_metric(project_obj, alert_id)
        audit.log(
            request, membership.organization, "metric_alert.delete", target=alert, data={"project": project_obj.slug}
        )
        alert.delete()
        return no_content()


class MetricTestView(APIView):
    def post(self, request, org, project, alert_id):
        _, project_obj = get_project(request, org, project, Role.ADMIN)
        alert = _get_metric(project_obj, alert_id)
        if not alert.actions:
            raise bad_request("La alerta no tiene acciones configuradas.")
        Notification.objects.create(
            project=project_obj,
            kind=NotificationKind.TEST,
            metric_alert=alert,
            actions=alert.actions,
            payload={"alertId": alert.pk, "alertName": alert.name},
        )
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)
