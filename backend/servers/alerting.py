"""Server alerts: one editable rule per kind and organization (created with defaults), evaluated every minute by the
worker into incidents (opened, escalated, resolved), plus restart notices queued at ingestion.

Notifications go through this app's outbox (`ServerNotification`, like the monitors' outbox) and are delivered with
the alert channels of `alerts.senders` (email, Slack, Teams, Discord, webhook). Actions use the alert rules' schema
(`alerts.schema.normalize_actions`) plus `{"type": "email", "target": "admins"}` (org admins and owners), the default.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from alerts.schema import SchemaError
from alerts.schema import normalize_actions as normalize_alert_actions
from alerts.senders import (
    COLOR_ERROR,
    COLOR_OK,
    COLOR_WARNING,
    DeliveryError,
    Message,
    discord_payload,
    post_json,
    send_email,
    slack_payload,
    teams_payload,
    webhook_payload,
)
from orgs.models import Membership, Organization, Role
from orgs.services import recipient_emails

from . import catalog
from .models import (
    DeliveryStatus,
    Host,
    HostProject,
    MinutePoint,
    RuleKind,
    Series,
    ServerAlertRule,
    ServerIncident,
    ServerNotification,
    Severity,
)

logger = logging.getLogger("warden.servers")

ADMINS_ACTION = {"type": "email", "target": "admins"}
DEFAULT_RULES: dict[str, dict] = {
    RuleKind.CPU: {"threshold": 90.0, "warning_threshold": 75.0, "minutes": 5},
    RuleKind.MEMORY: {"threshold": 90.0, "warning_threshold": 80.0, "minutes": 5},
    RuleKind.DISK: {"threshold": 85.0, "warning_threshold": 75.0, "minutes": 0},
    RuleKind.UNIT_DOWN: {"threshold": 0.0, "minutes": 0},
    RuleKind.UNIT_RESTART: {"threshold": 0.0, "minutes": 15},
    RuleKind.SILENT: {"threshold": 5.0, "minutes": 0},
    RuleKind.HTTP_5XX: {"threshold": 5.0, "warning_threshold": 2.0, "minutes": 5, "min_requests": 20},
}
RULE_ORDER = list(DEFAULT_RULES)
# Hosts not seen for this long are "Sin datos" even when the silent rule is disabled.
SILENT_MINUTES = 5
# Services are only judged when their project sent data recently.
FRESH = timedelta(minutes=5)
MAX_ATTEMPTS = 5
BACKOFF_BASE_SECONDS = 30
LEASE = timedelta(minutes=2)


# --- rules ---------------------------------------------------------------------------------------------------


def ensure_rules(organization) -> list[ServerAlertRule]:
    """The organization's rules in display order, creating the missing ones with their defaults."""
    rules = {r.kind: r for r in ServerAlertRule.objects.filter(organization=organization)}
    missing = [kind for kind in RULE_ORDER if kind not in rules]
    if missing:
        ServerAlertRule.objects.bulk_create(
            [
                ServerAlertRule(organization=organization, kind=kind, actions=[ADMINS_ACTION], **DEFAULT_RULES[kind])
                for kind in missing
            ],
            ignore_conflicts=True,
        )
        rules = {r.kind: r for r in ServerAlertRule.objects.filter(organization=organization)}
    return [rules[kind] for kind in RULE_ORDER if kind in rules]


def normalize_actions(value, member_ids: set[int]) -> list[dict]:
    if not isinstance(value, list):
        raise SchemaError("`actions` debe ser una lista.")
    admins = [a for a in value if isinstance(a, dict) and a.get("type") == "email" and a.get("target") == "admins"]
    rest = [a for a in value if a not in admins]
    out = ([ADMINS_ACTION] if admins else []) + normalize_alert_actions(rest, member_ids=member_ids, require=False)
    if len(out) > 20:
        raise SchemaError("Demasiadas acciones.")
    return out


def rule_text(rule: ServerAlertRule) -> str:
    """Plain Spanish description of the rule (UI and notifications)."""
    t, w, m = rule.threshold, rule.warning_threshold, rule.minutes
    warn = f" (aviso desde {w:g} %)" if w is not None else ""
    return {
        RuleKind.CPU: f"CPU sobre {t:g} % durante {m} min{warn}",
        RuleKind.MEMORY: f"Memoria sobre {t:g} % durante {m} min{warn}",
        RuleKind.DISK: f"Un disco sobre {t:g} % de uso{warn}",
        RuleKind.UNIT_DOWN: "Un servicio systemd de un proyecto deja de estar activo",
        RuleKind.UNIT_RESTART: f"Un servicio se reinicia (un aviso cada {m} min como máximo por servicio)",
        RuleKind.SILENT: f"El servidor deja de enviar datos por más de {t:g} min",
        RuleKind.HTTP_5XX: (
            f"Más de {t:g} % de respuestas 5xx en {m} min (con al menos {rule.min_requests} peticiones){warn}"
        ),
    }.get(rule.kind, rule.kind)


# --- evaluation ----------------------------------------------------------------------------------------------


def _minute_values(series_ids: list[int], since) -> dict[int, list[tuple]]:
    out: dict[int, list[tuple]] = {}
    rows = MinutePoint.objects.filter(series_id__in=series_ids, ts__gte=since).order_by("ts")
    for sid, ts, n, total in rows.values_list("series_id", "ts", "n", "sum"):
        out.setdefault(sid, []).append((ts, total / n if n else None))
    return out


def _sustained(values: list, threshold: float | None, minutes: int) -> bool:
    """All minute averages of the window above the threshold, with (almost) every minute present."""
    if threshold is None:
        return False
    present = [v for _, v in values if v is not None]
    return len(present) >= max(1, minutes - 1) and all(v > threshold for v in present)


def _level(rule: ServerAlertRule, critical: bool, warning: bool) -> str | None:
    if critical:
        return Severity.CRITICAL
    if warning and rule.warning_threshold is not None:
        return Severity.WARNING
    return None


def _findings(organization, rules: dict[str, ServerAlertRule], now) -> list[tuple]:
    """(rule, host, project or None, target, severity, value) of every condition currently true."""
    out: list[tuple] = []
    hosts = list(Host.objects.filter(organization=organization))
    silent_rule = rules.get(RuleKind.SILENT)
    live = []
    for host in hosts:
        idle = (now - host.last_seen).total_seconds() / 60
        if silent_rule is not None and idle > silent_rule.threshold:
            out.append((silent_rule, host, None, "", Severity.CRITICAL, round(idle, 1)))
        if idle <= max(SILENT_MINUTES, silent_rule.threshold if silent_rule else 0):
            live.append(host)
    if not live:
        return out
    by_host = {h.pk: h for h in live}
    for kind, metric in ((RuleKind.CPU, "cpu.percent"), (RuleKind.MEMORY, "mem.used_percent")):
        rule = rules.get(kind)
        if rule is None:
            continue
        series = dict(
            Series.objects.filter(host_id__in=by_host, project__isnull=True, metric=metric).values_list("id", "host_id")
        )
        values = _minute_values(list(series), now - timedelta(minutes=max(1, rule.minutes)))
        for sid, host_id in series.items():
            window = values.get(sid, [])
            severity = _level(
                rule,
                _sustained(window, rule.threshold, rule.minutes),
                _sustained(window, rule.warning_threshold, rule.minutes),
            )
            if severity:
                out.append((rule, by_host[host_id], None, "", severity, round(window[-1][1], 1)))
    rule = rules.get(RuleKind.DISK)
    if rule is not None:
        for host in live:
            for mount in (host.current or {}).get("mounts") or []:
                value = mount.get("usedPercent") if isinstance(mount, dict) else None
                if not isinstance(value, int | float):
                    continue
                warning = rule.warning_threshold is not None and value > rule.warning_threshold
                severity = _level(rule, value > rule.threshold, warning)
                if severity:
                    out.append((rule, host, None, str(mount.get("mount"))[:200], severity, round(value, 1)))
    links = list(HostProject.objects.filter(host_id__in=by_host, last_seen__gte=now - FRESH).select_related("project"))
    rule = rules.get(RuleKind.UNIT_DOWN)
    if rule is not None:
        for link in links:
            for unit in (link.current or {}).get("units") or []:
                if not isinstance(unit, dict) or unit.get("load") == "not-found" or not unit.get("active"):
                    continue
                if unit["active"] not in catalog.ACTIVE_STATES:
                    out.append(
                        (rule, by_host[link.host_id], link.project, str(unit.get("name"))[:200], Severity.CRITICAL, 0)
                    )
    rule = rules.get(RuleKind.HTTP_5XX)
    if rule is not None and links:
        since = now - timedelta(minutes=max(1, rule.minutes))
        series = Series.objects.filter(
            host_id__in=by_host,
            project_id__in={link.project_id for link in links},
            metric__in=["http.requests", "http.5xx"],
        )
        totals = (
            MinutePoint.objects.filter(series__in=series, ts__gte=since)
            .values("series__host_id", "series__project_id", "series__target", "series__metric")
            .annotate(total=Sum("sum"))
        )
        counts: dict[tuple, dict] = {}
        for row in totals:
            key = (row["series__host_id"], row["series__project_id"], row["series__target"])
            counts.setdefault(key, {})[row["series__metric"]] = row["total"] or 0
        projects = {link.project_id: link.project for link in links}
        for (host_id, project_id, vhost), c in counts.items():
            requests = c.get("http.requests", 0)
            if not requests or requests < max(1, rule.min_requests):
                continue
            rate = 100.0 * c.get("http.5xx", 0) / requests
            warning = rule.warning_threshold is not None and rate > rule.warning_threshold
            severity = _level(rule, rate > rule.threshold, warning)
            if severity:
                out.append((rule, by_host[host_id], projects.get(project_id), vhost, severity, round(rate, 2)))
    return out


def evaluate(organization, now=None) -> dict[str, int]:
    """Open, escalate and resolve the organization's incidents; queue their notifications."""
    now = now or timezone.now()
    all_rules = ensure_rules(organization)
    rules = {r.kind: r for r in all_rules if r.enabled and r.kind != RuleKind.UNIT_RESTART}
    findings = _findings(organization, rules, now)
    counts = {"opened": 0, "escalated": 0, "resolved": 0}
    with transaction.atomic():
        open_incidents = {
            (i.rule_id, i.host_id, i.project_id, i.target): i
            for i in ServerIncident.objects.select_for_update(of=("self",))
            .filter(organization=organization, resolved_at__isnull=True)
            .select_related("rule", "host", "project")
        }
        seen = set()
        for rule, host, project, target, severity, value in findings:
            key = (rule.pk, host.pk, project.pk if project else None, target)
            seen.add(key)
            incident = open_incidents.get(key)
            threshold = rule.threshold if severity == Severity.CRITICAL else rule.warning_threshold
            if incident is None:
                incident = ServerIncident.objects.create(
                    rule=rule,
                    organization=organization,
                    host=host,
                    project=project,
                    target=target,
                    severity=severity,
                    started_at=now,
                    threshold=threshold,
                    last_value=value,
                    peak_value=value,
                )
                queue_incident(incident, "opened")
                counts["opened"] += 1
                continue
            incident.last_value = value
            if value is not None and (incident.peak_value is None or value > incident.peak_value):
                incident.peak_value = value
            if severity == Severity.CRITICAL and incident.severity == Severity.WARNING:
                incident.severity, incident.threshold = severity, threshold
                incident.save()
                queue_incident(incident, "escalated")
                counts["escalated"] += 1
            else:
                incident.save(update_fields=["last_value", "peak_value"])
        for key, incident in open_incidents.items():
            if key in seen:
                continue
            incident.resolved_at = now
            incident.save(update_fields=["resolved_at"])
            if incident.rule.enabled:
                queue_incident(incident, "resolved")
            counts["resolved"] += 1
    return counts


def evaluate_all(now=None) -> dict[str, int]:
    totals = {"opened": 0, "escalated": 0, "resolved": 0}
    organization_ids = set(Host.objects.values_list("organization_id", flat=True)) | set(
        ServerIncident.objects.filter(resolved_at__isnull=True).values_list("organization_id", flat=True)
    )
    from orgs.models import Organization

    for organization in Organization.objects.filter(pk__in=organization_ids):
        try:
            for key, value in evaluate(organization, now).items():
                totals[key] += value
        except Exception:
            logger.exception("server alerts of organization %s failed", organization.pk)
    return totals


# --- notifications -------------------------------------------------------------------------------------------


def _fmt(rule: ServerAlertRule, value) -> str:
    if value is None:
        return "-"
    if rule.kind == RuleKind.SILENT:
        return f"{value:g} min sin datos"
    if rule.kind == RuleKind.UNIT_DOWN:
        return "inactivo"
    return f"{value:g} %"


def servers_url(organization, host: Host | None = None) -> str:
    base = f"{settings.WARDEN_PUBLIC_URL}/{organization.slug}/servers"
    return f"{base}/{host.pk}" if host is not None else base


def _what(incident: ServerIncident) -> str:
    rule, target = incident.rule, incident.target
    return {
        RuleKind.CPU: "CPU alta",
        RuleKind.MEMORY: "Memoria alta",
        RuleKind.DISK: f"Disco {target} casi lleno",
        RuleKind.UNIT_DOWN: f"Servicio {target} caído",
        RuleKind.SILENT: "Sin datos del servidor",
        RuleKind.HTTP_5XX: f"Errores 5xx en {target}",
    }.get(rule.kind, rule.get_kind_display())


def queue_incident(incident: ServerIncident, kind: str) -> ServerNotification | None:
    rule = incident.rule
    if not rule.actions:
        return None
    host = incident.host
    what = _what(incident)
    prefix = {"opened": "", "escalated": "Ahora crítico: ", "resolved": "Resuelto: "}[kind]
    severity = "Crítico" if incident.severity == Severity.CRITICAL else "Advertencia"
    facts = [
        ("Servidor", host.name),
        ("Estado", "Resuelto" if kind == "resolved" else severity),
        ("Valor", _fmt(rule, incident.last_value)),
        ("Regla", rule_text(rule)),
    ]
    if incident.project is not None:
        facts.insert(1, ("Proyecto", incident.project.name))
    if kind == "resolved":
        minutes = max(1, round((incident.resolved_at - incident.started_at).total_seconds() / 60))
        facts.append(("Duración", f"{minutes} min"))
    return ServerNotification.objects.create(
        organization=incident.organization,
        rule=rule,
        incident=incident,
        kind=kind,
        message={
            "subject": f"[Warden] {host.name} · {prefix}{what}",
            "headline": f"{prefix}{what} en {host.name}",
            "facts": [[k, v] for k, v in facts],
            "url": servers_url(incident.organization, host),
            "color": COLOR_OK
            if kind == "resolved"
            else COLOR_ERROR
            if incident.severity == "critical"
            else COLOR_WARNING,
            "project": incident.project_id,
        },
        actions=list(rule.actions),
    )


def queue_restarts(restarts: list[dict], now=None) -> int:
    """Restart notices (rule `unit_restart`), at most one per service every `minutes`."""
    now = now or timezone.now()
    queued = 0
    for item in restarts:
        host, project, unit = item["host"], item["project"], item["unit"]
        rule = next((r for r in ensure_rules(host.organization) if r.kind == RuleKind.UNIT_RESTART), None)
        if rule is None or not rule.enabled or not rule.actions:
            continue
        key = f"restart:{host.pk}:{project.pk}:{unit}"[:300]
        if ServerNotification.objects.filter(
            dedupe_key=key, created_at__gte=now - timedelta(minutes=max(1, rule.minutes))
        ).exists():
            continue
        facts = [("Servidor", host.name), ("Proyecto", project.name), ("Servicio", unit)]
        if item.get("restarts") is not None:
            facts.append(("Reinicios automáticos", str(item["restarts"])))
        ServerNotification.objects.create(
            organization=host.organization,
            rule=rule,
            kind="restart",
            dedupe_key=key,
            message={
                "subject": f"[Warden] {host.name} · Servicio {unit} reiniciado",
                "headline": f"El servicio {unit} de {project.name} se reinició en {host.name}",
                "facts": [[k, v] for k, v in facts],
                "url": servers_url(host.organization, host),
                "color": COLOR_WARNING,
                "project": project.pk,
            },
            actions=list(rule.actions),
        )
        queued += 1
    return queued


def queue_test(organization, actions: list[dict]) -> ServerNotification:
    return ServerNotification.objects.create(
        organization=organization,
        kind="test",
        message={
            "subject": "[Warden] Prueba de alertas de servidores",
            "headline": "Notificación de prueba de las alertas de servidores",
            "facts": [["Organización", organization.name]],
            "url": servers_url(organization),
            "color": COLOR_OK,
        },
        actions=list(actions),
    )


def email_recipients(notification: ServerNotification, action: dict) -> list[str]:
    target = action.get("target", "all_members")
    if target == "emails":
        return sorted({e.strip().lower() for e in action.get("emails") or [] if isinstance(e, str) and e.strip()})
    members = Membership.objects.filter(organization_id=notification.organization_id, user__is_active=True)
    if target == "admins":
        members = members.filter(role__in=[Role.ADMIN, Role.OWNER])
    elif target == "members":
        organization = Organization.objects.get(pk=notification.organization_id)
        return recipient_emails(organization, action.get("userIds") or [])
    return sorted({e.lower() for e in members.values_list("user__email", flat=True) if e})


def build_message(notification: ServerNotification) -> Message:
    data = notification.message or {}
    organization = notification.organization
    headline = data.get("headline") or "Alerta de servidor"
    facts = [(str(k), str(v)) for k, v in data.get("facts") or []]
    return Message(
        kind=f"server_{notification.kind}",
        subject=data.get("subject") or f"[Warden] {headline}",
        text=f"[Warden] {headline}",
        headline=headline,
        project={"id": data.get("project"), "slug": "", "name": "", "organization": organization.slug},
        issue=None,
        url=data.get("url") or settings.WARDEN_PUBLIC_URL,
        culprit="",
        environment=None,
        color=data.get("color") or COLOR_ERROR,
        facts=facts,
        extra={"server": dict(facts)},
    )


def _sender(notification: ServerNotification, message: Message, action: dict):
    kind = action.get("type")
    if kind == "email":
        recipients = email_recipients(notification, action)
        return (lambda: send_email(message, recipients)) if recipients else None
    url = action.get("url")
    if not url:
        return None
    if kind == "slack":
        return lambda: post_json(url, slack_payload(message))
    if kind == "teams":
        return lambda: post_json(url, teams_payload(message, action.get("format", "adaptive")))
    if kind == "discord":
        return lambda: post_json(url, discord_payload(message))
    if kind == "webhook":
        return lambda: post_json(url, webhook_payload(message))
    return None


def deliver(notification: ServerNotification) -> None:
    """Send every action not yet delivered (`<index>:<type>` in `delivered_channels`); DeliveryError on failure."""
    message = build_message(notification)
    channels = []
    for index, action in enumerate(notification.actions or []):
        if isinstance(action, dict):
            send = _sender(notification, message, action)
            if send is not None:
                channels.append((f"{index}:{action.get('type')}", send))
    if not channels and notification.kind == "test":
        raise DeliveryError("No hay canales configurados (o no hay destinatarios).")
    errors = []
    delivered = list(notification.delivered_channels or [])
    for name, send in channels:
        if name in delivered:
            continue
        try:
            send()
        except DeliveryError as exc:
            errors.append(f"{name}: {exc}")
        except Exception as exc:  # SMTP errors (never contain webhook URLs)
            errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:200]}")
        else:
            delivered.append(name)
    notification.delivered_channels = delivered
    if errors:
        raise DeliveryError("; ".join(errors))


def _claim_next() -> ServerNotification | None:
    with transaction.atomic():
        notification = (
            ServerNotification.objects.select_for_update(skip_locked=True)
            .filter(status=DeliveryStatus.PENDING, next_attempt_at__lte=timezone.now())
            .order_by("next_attempt_at", "id")
            .first()
        )
        if notification is None:
            return None
        notification.attempts += 1
        notification.next_attempt_at = timezone.now() + LEASE
        notification.save(update_fields=["attempts", "next_attempt_at"])
    return ServerNotification.objects.select_related("organization").get(pk=notification.pk)


def process_notifications(limit: int = 100) -> int:
    processed = 0
    while processed < limit:
        notification = _claim_next()
        if notification is None:
            break
        try:
            deliver(notification)
        except Exception as exc:
            if isinstance(exc, DeliveryError):
                notification.last_error = str(exc)[:1000]
            else:
                logger.exception("unexpected error delivering server notification %s", notification.pk)
                notification.last_error = f"Error interno: {type(exc).__name__}"
            if notification.attempts >= MAX_ATTEMPTS:
                notification.status = DeliveryStatus.FAILED
            else:
                backoff = BACKOFF_BASE_SECONDS * 2 ** max(0, notification.attempts - 1)
                notification.next_attempt_at = timezone.now() + timedelta(seconds=backoff)
        else:
            notification.status = DeliveryStatus.SENT
            notification.sent_at = timezone.now()
            notification.last_error = ""
        notification.save(update_fields=["status", "sent_at", "last_error", "next_attempt_at", "delivered_channels"])
        processed += 1
    return processed
