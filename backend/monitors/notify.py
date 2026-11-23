"""Monitor notifications: own outbox (`MonitorNotification`) delivered with the alert senders.

Channels per monitor: email to all org members or to chosen members (plus the cron monitor's owner),
Slack incoming webhook and generic JSON webhook. Delivery retries with exponential backoff and never
re-sends a channel that already succeeded.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from alerts.senders import DeliveryError, Message, post_json, send_email, slack_payload
from orgs.services import recipient_emails

from .models import DeliveryStatus, Monitor, MonitorNotification, MonitorNotificationKind, UptimeMonitor

logger = logging.getLogger("warden.monitors")

MAX_ATTEMPTS = 5
BACKOFF_BASE_SECONDS = 30
LEASE = timedelta(minutes=2)


def _project_info(project) -> dict:
    return {"id": project.pk, "slug": project.slug, "name": project.name, "organization": project.organization.slug}


def cron_url(monitor: Monitor) -> str:
    project = monitor.project
    return f"{settings.WARDEN_PUBLIC_URL}/{project.organization.slug}/{project.slug}/crons/{monitor.slug}"


def uptime_url(monitor: UptimeMonitor) -> str:
    project = monitor.project
    return f"{settings.WARDEN_PUBLIC_URL}/{project.organization.slug}/{project.slug}/uptime/{monitor.pk}"


def has_channels(target: Monitor | UptimeMonitor) -> bool:
    return bool(
        target.notify_all_members
        or target.notify_user_ids
        or target.slack_webhook_url
        or target.webhook_url
        or (isinstance(target, Monitor) and target.owner_id)
    )


def email_recipients(target: Monitor | UptimeMonitor) -> list[str]:
    """Current, active org members only (a removed member stops receiving mail)."""
    members = target.project.organization.memberships.filter(user__is_active=True)
    emails: set[str] = set()
    if target.notify_all_members:
        emails.update(members.values_list("user__email", flat=True))
    ids = [i for i in (target.notify_user_ids or []) if isinstance(i, int) and not isinstance(i, bool)]
    if isinstance(target, Monitor) and target.owner_id:
        ids.append(target.owner_id)
    if ids:
        emails.update(recipient_emails(target.project.organization, ids))
    return sorted(e.lower() for e in emails if e)


def queue(
    kind: str,
    target: Monitor | UptimeMonitor,
    *,
    subject: str,
    headline: str,
    details: list[tuple[str, str]],
    url: str,
    extra: dict | None = None,
    force: bool = False,
) -> MonitorNotification | None:
    """Queue a notification for `target` unless it has no channels (or is a muted cron monitor)."""
    if not force:
        if isinstance(target, Monitor) and target.muted:
            return None
        if not has_channels(target):
            return None
    message = {
        "subject": subject,
        "headline": headline,
        "details": [[k, v] for k, v in details],
        "url": url,
        **(extra or {}),
    }
    return MonitorNotification.objects.create(
        project=target.project,
        monitor=target if isinstance(target, Monitor) else None,
        uptime_monitor=target if isinstance(target, UptimeMonitor) else None,
        kind=kind,
        message=message,
    )


def queue_test(target: Monitor | UptimeMonitor) -> MonitorNotification:
    is_cron = isinstance(target, Monitor)
    url = cron_url(target) if is_cron else uptime_url(target)
    what = "cron" if is_cron else "uptime"
    return queue(
        MonitorNotificationKind.TEST,
        target,
        subject=f"[Warden] {target.project.name} · Prueba de alertas del monitor {target.name}",
        headline=f"Notificación de prueba del monitor {what} «{target.name}»",
        details=[("Proyecto", target.project.name), ("Monitor", target.name)],
        url=url,
        force=True,
    )


# --- delivery ------------------------------------------------------------------------------------


def _target(notification: MonitorNotification) -> Monitor | UptimeMonitor | None:
    return notification.monitor or notification.uptime_monitor


def build_message(notification: MonitorNotification) -> Message:
    data = notification.message or {}
    details = [(str(k), str(v)) for k, v in data.get("details") or []]
    environment = next((v for k, v in details if k == "Entorno"), None)
    headline = data.get("headline") or notification.get_kind_display()
    return Message(
        kind=notification.kind,
        subject=data.get("subject") or f"[Warden] {headline}",
        text=f"[Warden] {notification.project.name} · {headline}",
        headline=headline,
        project=_project_info(notification.project),
        issue=None,
        url=data.get("url") or settings.WARDEN_PUBLIC_URL,
        culprit="",
        environment=environment,
    )


def slack_body(message: Message, details: list[tuple[str, str]]) -> dict:
    payload = slack_payload(message)
    if details:
        fields = [{"type": "mrkdwn", "text": f"*{k}*\n{_slack_escape(v)}"} for k, v in details[:10]]
        payload["blocks"].insert(1, {"type": "section", "fields": fields})
    return payload


def _slack_escape(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def webhook_body(notification: MonitorNotification, message: Message) -> dict:
    data = notification.message or {}
    return {
        "text": f"{message.text} {message.url}",
        "event": notification.kind,
        "project": message.project,
        "monitor": data.get("monitor"),
        "incident": data.get("incident"),
        "details": dict(data.get("details") or []),
        "url": message.url,
    }


def deliver(notification: MonitorNotification) -> None:
    """Send every channel not yet delivered. Raises DeliveryError on any failure."""
    target = _target(notification)
    if target is None:
        return
    message = build_message(notification)
    details = [(str(k), str(v)) for k, v in (notification.message or {}).get("details") or []]
    if details:
        # The alerts email template only shows the headline: append the details to it.
        message.headline = message.headline + " — " + " · ".join(f"{k}: {v}" for k, v in details[:6])
    channels = []
    recipients = email_recipients(target)
    if recipients:
        channels.append(("email", lambda: send_email(message, recipients)))
    if target.slack_webhook_url:
        channels.append(("slack", lambda: post_json(target.slack_webhook_url, slack_body(message, details))))
    if target.webhook_url:
        channels.append(("webhook", lambda: post_json(target.webhook_url, webhook_body(notification, message))))
    if not channels and notification.kind == MonitorNotificationKind.TEST:
        raise DeliveryError("No hay canales de notificación configurados en este monitor.")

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


def _claim_next() -> MonitorNotification | None:
    with transaction.atomic():
        notification = (
            MonitorNotification.objects.select_for_update(skip_locked=True)
            .filter(status=DeliveryStatus.PENDING, next_attempt_at__lte=timezone.now())
            .order_by("next_attempt_at", "id")
            .first()
        )
        if notification is None:
            return None
        notification.attempts += 1
        notification.next_attempt_at = timezone.now() + LEASE
        notification.save(update_fields=["attempts", "next_attempt_at"])
    return MonitorNotification.objects.select_related(
        "project__organization", "monitor__project__organization", "uptime_monitor__project__organization"
    ).get(pk=notification.pk)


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
                logger.exception("unexpected error delivering monitor notification %s", notification.pk)
                notification.last_error = f"Error interno: {type(exc).__name__}"
            if notification.attempts >= MAX_ATTEMPTS:
                notification.status = DeliveryStatus.FAILED
            else:
                backoff = BACKOFF_BASE_SECONDS * 2 ** max(0, notification.attempts - 1)
                notification.next_attempt_at = timezone.now() + timedelta(seconds=backoff)
            logger.warning(
                "monitor notification %s (%s) attempt %s failed: %s",
                notification.pk,
                notification.kind,
                notification.attempts,
                notification.last_error,
            )
        else:
            notification.status = DeliveryStatus.SENT
            notification.sent_at = timezone.now()
            notification.last_error = ""
        notification.save(update_fields=["status", "sent_at", "last_error", "next_attempt_at", "delivered_channels"])
        processed += 1
    return processed
