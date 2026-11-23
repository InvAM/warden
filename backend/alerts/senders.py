"""Notification channels: email, Slack, Microsoft Teams, Discord and generic JSON webhooks.

`build_message` turns an outbox row into a channel-agnostic `Message`; each channel renders it.
"""

from dataclasses import dataclass, field
from html import escape

import requests
from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from issues.models import Event, base36
from orgs.services import members_with_project_access, platform_user_ids, recipient_emails

from .models import MetricStatus, Notification, NotificationKind

HTTP_TIMEOUT = 10

REASON_LABELS = {
    "first_seen": "Nuevo error",
    "regression": "Regresión",
    "reappeared": "Reapareció",
    "event_frequency": "Frecuencia alta",
    "event_unique_users": "Muchos usuarios afectados",
}
STATUS_LABELS = {MetricStatus.CRITICAL: "Crítico", MetricStatus.WARNING: "Advertencia", MetricStatus.OK: "Resuelto"}
AGGREGATE_LABELS = {
    "count": "count()",
    "count_unique_users": "count_unique(users)",
    "ai_failed_runs": "ejecuciones de IA fallidas",
    "ai_failure_rate": "% de ejecuciones de IA fallidas",
    "ai_tokens": "tokens de IA",
    "ai_p95_duration": "duración p95 de IA (ms)",
    "ai_negative_scores": "opiniones negativas de IA",
}
WINDOW_LABELS = {1: "1 min", 5: "5 min", 15: "15 min", 60: "1 h", 1440: "1 día"}
# Hex colors (no '#') for cards: red, amber, green, slate.
COLOR_ERROR = "E5484D"
COLOR_WARNING = "D98E04"
COLOR_OK = "00C26F"
COLOR_INFO = "737373"


@dataclass
class Message:
    kind: str
    subject: str
    text: str
    headline: str
    project: dict
    issue: dict | None
    url: str
    culprit: str
    environment: str | None
    color: str = COLOR_ERROR
    # Ordered (label, value) rows shown by every channel.
    facts: list[tuple[str, str]] = field(default_factory=list)
    # Extra keys for the generic webhook (rule, metricAlert, reasons...).
    extra: dict = field(default_factory=dict)


def _one_line(text: str, limit: int = 150) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _fmt_number(value) -> str:
    if value is None:
        return "-"
    value = float(value)
    return str(int(value)) if value.is_integer() else f"{value:.2f}"


def _project_info(project) -> dict:
    return {"id": project.pk, "slug": project.slug, "name": project.name, "organization": project.organization.slug}


def _issue_message(notification: Notification, base: str) -> Message:
    project, issue = notification.project, notification.issue
    org = project.organization
    payload = notification.payload or {}
    url = f"{base}/{org.slug}/{project.slug}/issues/{issue.pk}"
    reasons = list(payload.get("reasons") or [])
    if notification.kind == NotificationKind.REGRESSION:
        label = "Regresión"
    elif notification.kind == NotificationKind.NEW_ISSUE:
        label = "Nuevo error"
    else:
        label = next((REASON_LABELS[r] for r in reasons if r in REASON_LABELS), "Alerta")
    title = _one_line(issue.title)
    environment = payload.get("environment")
    if environment is None:
        environment = (
            Event.objects.filter(issue=issue)
            .order_by("-timestamp", "-id")
            .values_list("environment", flat=True)
            .first()
        )
    short_id = f"{project.short_prefix}-{base36(issue.short_id)}"
    issue_info = {
        "id": issue.pk,
        "shortId": short_id,
        "title": issue.title,
        "culprit": issue.culprit,
        "level": issue.level,
        "status": issue.status,
        "count": issue.times_seen,
        "firstSeen": issue.first_seen.isoformat(),
        "lastSeen": issue.last_seen.isoformat(),
        "url": url,
    }
    facts = [
        ("Proyecto", project.name),
        ("Issue", short_id),
        ("Culprit", issue.culprit or "-"),
        ("Entorno", environment or "-"),
        ("Eventos", str(issue.times_seen)),
    ]
    extra = {}
    if payload.get("ruleName"):
        facts.append(("Regla", payload["ruleName"]))
        extra["rule"] = {"id": payload.get("ruleId"), "name": payload["ruleName"]}
        extra["reasons"] = reasons
    return Message(
        kind=notification.kind,
        subject=f"[Warden] {project.name} · {label}: {title}",
        text=f"[Warden] {project.name} · {label}: {title}",
        headline=f"{label}: {title}",
        project=_project_info(project),
        issue=issue_info,
        url=url,
        culprit=issue.culprit,
        environment=environment or None,
        color=COLOR_WARNING if issue.level == "warning" else COLOR_ERROR,
        facts=facts,
        extra=extra,
    )


def metric_condition_text(payload: dict) -> str:
    """E.g. `count() en 5 min = 120 (crítico > 100)`."""
    aggregate = AGGREGATE_LABELS.get(payload.get("aggregate"), "count()")
    window = WINDOW_LABELS.get(payload.get("timeWindow"), f"{payload.get('timeWindow')} min")
    op = ">" if payload.get("thresholdType", "above") == "above" else "<"
    status = payload.get("status")
    if status == MetricStatus.WARNING and payload.get("warningThreshold") is not None:
        threshold = f"advertencia {op} {_fmt_number(payload['warningThreshold'])}"
    else:
        threshold = f"crítico {op} {_fmt_number(payload.get('criticalThreshold'))}"
    agent = f" · agente {payload['agent']}" if payload.get("agent") else ""
    return f"{aggregate}{agent} en {window} = {_fmt_number(payload.get('value'))} ({threshold})"


def _metric_message(notification: Notification, base: str) -> Message:
    project = notification.project
    org = project.organization
    payload = notification.payload or {}
    status = payload.get("status", MetricStatus.CRITICAL)
    label = STATUS_LABELS.get(status, "Alerta")
    name = _one_line(payload.get("alertName") or "Alerta de métrica")
    url = f"{base}/{org.slug}/{project.slug}/alerts/metrics/{payload.get('alertId', '')}"
    condition = metric_condition_text(payload)
    facts = [("Proyecto", project.name), ("Condición", condition)]
    if payload.get("environment"):
        facts.append(("Entorno", payload["environment"]))
    color = {MetricStatus.CRITICAL: COLOR_ERROR, MetricStatus.WARNING: COLOR_WARNING}.get(status, COLOR_OK)
    return Message(
        kind=notification.kind,
        subject=f"[Warden] {project.name} · {label}: {name}",
        text=f"[Warden] {project.name} · {label}: {name} — {condition}",
        headline=f"{label}: {name}",
        project=_project_info(project),
        issue=None,
        url=url,
        culprit="",
        environment=payload.get("environment") or None,
        color=color,
        facts=facts,
        extra={
            "metricAlert": {
                "id": payload.get("alertId"),
                "name": payload.get("alertName"),
                "status": status,
                "value": payload.get("value"),
                "incidentId": notification.incident_id,
            }
        },
    )


def _test_message(notification: Notification, base: str) -> Message:
    project = notification.project
    org = project.organization
    payload = notification.payload or {}
    source = payload.get("ruleName") or payload.get("alertName")
    url = f"{base}/{org.slug}/{project.slug}/alerts"
    if source:
        text = f"[Warden] {project.name}: notificación de prueba de la alerta «{source}». Las acciones funcionan."
    else:
        text = f"[Warden] {project.name}: notificación de prueba. Las alertas de este proyecto están funcionando."
    facts = [("Proyecto", project.name)] + ([("Alerta", source)] if source else [])
    return Message(
        kind=notification.kind,
        subject=f"[Warden] {project.name} · Notificación de prueba",
        text=text,
        headline="Notificación de prueba",
        project=_project_info(project),
        issue=None,
        url=url,
        culprit="",
        environment=None,
        color=COLOR_INFO,
        facts=facts,
        extra={"alert": {"name": source}} if source else {},
    )


def build_message(notification: Notification) -> Message:
    base = settings.WARDEN_PUBLIC_URL
    if notification.kind == NotificationKind.METRIC_ALERT:
        return _metric_message(notification, base)
    if notification.issue is None:
        return _test_message(notification, base)
    return _issue_message(notification, base)


# --- email ------------------------------------------------------------------------------------


def email_recipients(notification: Notification, action: dict) -> list[str]:
    """Recipients of one `email` action (members are resolved at delivery time)."""
    target = action.get("target", "all_members")
    if target == "emails":
        return sorted({e.strip().lower() for e in action.get("emails") or [] if isinstance(e, str) and e.strip()})
    # Only members who can see the project (teams / open membership, see `warden.api.visible_projects`).
    if target == "members":
        ids = [i for i in action.get("userIds") or [] if isinstance(i, int)]
        project = notification.project
        visible = set(members_with_project_access(project).values_list("user_id", flat=True))
        allowed = [i for i in ids if i in visible or i in platform_user_ids()]
        return recipient_emails(project.organization, allowed)
    memberships = members_with_project_access(notification.project).filter(user__is_active=True)
    return sorted({e.lower() for e in memberships.values_list("user__email", flat=True) if e})


def send_email(message: Message, recipients: list[str]) -> None:
    lines = [message.headline, ""]
    lines += [f"{k}: {v}" for k, v in message.facts]
    lines += ["", f"Ver en Warden: {message.url}"]
    body = "\n".join(lines)
    details = ""
    if message.facts:
        details = "".join(
            f'<tr><td style="color:#737373;padding:2px 12px 2px 0">{escape(k)}</td><td>{escape(v)}</td></tr>'
            for k, v in message.facts
        )
        details = f'<table style="font-size:14px;border-collapse:collapse">{details}</table>'
    html = (
        '<div style="font-family:Inter,Arial,sans-serif;color:#111;max-width:600px">'
        f'<h2 style="font-size:18px;margin:0 0 12px;border-left:4px solid #{message.color};padding-left:10px">'
        f"{escape(message.headline)}</h2>{details}"
        f'<p style="margin-top:16px"><a href="{escape(message.url)}" '
        'style="background:#00C26F;color:#0A0A0A;padding:8px 14px;border-radius:6px;text-decoration:none">'
        "Ver en Warden</a></p></div>"
    )
    email = EmailMultiAlternatives(
        subject=_one_line(message.subject, 200), body=body, from_email=settings.DEFAULT_FROM_EMAIL, to=recipients
    )
    email.attach_alternative(html, "text/html")
    email.send()


# --- chat / webhooks --------------------------------------------------------------------------


def _slack_escape(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_payload(message: Message) -> dict:
    fields = [{"type": "mrkdwn", "text": f"*{_slack_escape(k)}*\n{_slack_escape(v)}"} for k, v in message.facts[:10]]
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{_slack_escape(message.headline)}*"}}]
    if fields:
        blocks.append({"type": "section", "fields": fields})
    blocks.append(
        {
            "type": "actions",
            "elements": [
                {"type": "button", "text": {"type": "plain_text", "text": "Ver en Warden"}, "url": message.url}
            ],
        }
    )
    return {"text": f"{message.text} {message.url}", "blocks": blocks}


def webhook_payload(message: Message) -> dict:
    return {
        "text": f"{message.text} {message.url}",
        "event": message.kind,
        "project": message.project,
        "issue": message.issue,
        "url": message.url,
        **message.extra,
    }


def teams_payload(message: Message, fmt: str = "adaptive") -> dict:
    """Microsoft Teams incoming webhook: legacy Office 365 connector MessageCard, or an Adaptive Card
    (Teams "Workflows" webhooks only accept the latter)."""
    if fmt == "messagecard":
        return {
            "@type": "MessageCard",
            "@context": "https://schema.org/extensions",
            "summary": _one_line(message.headline, 120),
            "themeColor": message.color,
            "title": message.headline,
            "sections": [{"facts": [{"name": k, "value": v} for k, v in message.facts], "markdown": False}],
            "potentialAction": [
                {"@type": "OpenUri", "name": "Ver en Warden", "targets": [{"os": "default", "uri": message.url}]}
            ],
        }
    style = {COLOR_ERROR: "attention", COLOR_WARNING: "warning", COLOR_OK: "good"}.get(message.color, "default")
    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": [
            {
                "type": "TextBlock",
                "text": message.headline,
                "weight": "Bolder",
                "size": "Medium",
                "wrap": True,
                "color": style,
            },
            {"type": "FactSet", "facts": [{"title": k, "value": v} for k, v in message.facts]},
        ],
        "actions": [{"type": "Action.OpenUrl", "title": "Ver en Warden", "url": message.url}],
    }
    return {
        "type": "message",
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}
        ],
    }


def discord_payload(message: Message) -> dict:
    return {
        "username": "Warden",
        "content": _one_line(message.text, 1900),
        "allowed_mentions": {"parse": []},
        "embeds": [
            {
                "title": _one_line(message.headline, 250),
                "url": message.url,
                "color": int(message.color, 16),
                "fields": [{"name": k, "value": _one_line(v, 1000) or "-", "inline": True} for k, v in message.facts],
            }
        ],
    }


class DeliveryError(Exception):
    pass


def post_json(url: str, payload: dict) -> None:
    try:
        response = requests.post(
            url,
            json=payload,
            timeout=HTTP_TIMEOUT,
            allow_redirects=False,
            headers={"User-Agent": "Warden/1.0 (+alerts)"},
        )
    except requests.RequestException as exc:
        # Webhook URLs embed secrets: never echo them back in errors.
        raise DeliveryError(type(exc).__name__) from None
    if not 200 <= response.status_code < 300:
        raise DeliveryError(f"HTTP {response.status_code}")


def channel_sender(notification: Notification, message: Message, action: dict):
    """Return a zero-argument callable delivering `action`, or None when it has nothing to send."""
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
