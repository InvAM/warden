"""Background work: deliver queued notifications and apply event retention."""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from issues.models import Event, Issue
from orgs.models import RateLimitWindow

from .models import Notification, NotificationKind, NotificationStatus
from .senders import DeliveryError, build_message, channel_sender

logger = logging.getLogger("warden.worker")

MAX_ATTEMPTS = 5
BACKOFF_BASE_SECONDS = 30
DELETE_BATCH = 2000
# A claimed notification is retried after this lease if the worker dies mid-delivery.
LEASE = timedelta(minutes=2)


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=BACKOFF_BASE_SECONDS * 2 ** max(0, attempts - 1))


def _deliver(notification: Notification) -> None:
    """Send every action of the notification not yet delivered. Raises DeliveryError on any failure.

    Channels are named `<index>:<type>` (position in the actions snapshot) in `delivered_channels`."""
    message = build_message(notification)
    channels = []
    for index, action in enumerate(notification.actions or []):
        if not isinstance(action, dict):
            continue
        send = channel_sender(notification, message, action)
        if send is not None:
            channels.append((f"{index}:{action.get('type')}", send))

    if not channels and notification.kind == NotificationKind.TEST:
        raise DeliveryError("No hay canales de alerta configurados.")

    errors = []
    delivered = list(notification.delivered_channels or [])
    for name, send in channels:
        if name in delivered:
            continue
        try:
            send()
        except DeliveryError as exc:
            errors.append(f"{name}: {exc}")
        except Exception as exc:  # SMTP and other email backend errors (never contain webhook URLs)
            errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:200]}")
        else:
            delivered.append(name)
    notification.delivered_channels = delivered
    if errors:
        raise DeliveryError("; ".join(errors))


def _claim_next() -> Notification | None:
    """Lock the next due notification and lease it, so delivery happens outside the transaction."""
    with transaction.atomic():
        notification = (
            Notification.objects.select_for_update(skip_locked=True)
            .filter(status=NotificationStatus.PENDING, next_attempt_at__lte=timezone.now())
            .order_by("next_attempt_at", "id")
            .first()
        )
        if notification is None:
            return None
        notification.attempts += 1
        notification.next_attempt_at = timezone.now() + LEASE
        notification.save(update_fields=["attempts", "next_attempt_at"])
    return Notification.objects.select_related("project__organization", "issue").get(pk=notification.pk)


def process_notifications(limit: int = 100) -> int:
    """Deliver due notifications. Returns how many were processed."""
    processed = 0
    while processed < limit:
        notification = _claim_next()
        if notification is None:
            break
        try:
            _deliver(notification)
        except Exception as exc:
            if isinstance(exc, DeliveryError):
                notification.last_error = str(exc)[:1000]
            else:
                logger.exception("unexpected error delivering notification %s", notification.pk)
                notification.last_error = f"Error interno: {type(exc).__name__}"
            if notification.attempts >= MAX_ATTEMPTS:
                notification.status = NotificationStatus.FAILED
            else:
                notification.next_attempt_at = timezone.now() + _backoff(notification.attempts)
            logger.warning(
                "notification %s (%s) attempt %s failed: %s",
                notification.pk,
                notification.kind,
                notification.attempts,
                notification.last_error,
            )
        else:
            notification.status = NotificationStatus.SENT
            notification.sent_at = timezone.now()
            notification.last_error = ""
            logger.info("notification %s (%s) sent", notification.pk, notification.kind)
        notification.save(update_fields=["status", "sent_at", "last_error", "next_attempt_at", "delivered_channels"])
        processed += 1
    return processed


def cleanup(retention_days: int | None = None) -> dict[str, int]:
    """Delete events older than the retention window, then issues left without events."""
    days = retention_days or settings.EVENT_RETENTION_DAYS
    cutoff = timezone.now() - timedelta(days=days)
    events_deleted = 0
    while True:
        ids = list(Event.objects.filter(timestamp__lt=cutoff).values_list("id", flat=True)[:DELETE_BATCH])
        if not ids:
            break
        events_deleted += Event.objects.filter(id__in=ids).delete()[0]
    issues_deleted = 0
    orphans = Issue.objects.filter(~Exists(Event.objects.filter(issue=OuterRef("pk"))))
    while True:
        ids = list(orphans.values_list("id", flat=True)[:DELETE_BATCH])
        if not ids:
            break
        # Re-check inside the delete: an event may have arrived meanwhile.
        issues_deleted += (
            Issue.objects.filter(id__in=ids)
            .filter(~Exists(Event.objects.filter(issue=OuterRef("pk"))))
            .delete()[1]
            .get("issues.Issue", 0)
        )
        if len(ids) < DELETE_BATCH:
            break
    old_notifications = Notification.objects.filter(
        status__in=[NotificationStatus.SENT, NotificationStatus.FAILED], created_at__lt=cutoff
    ).delete()[0]
    RateLimitWindow.objects.filter(window_start__lt=timezone.now() - timedelta(hours=1)).delete()
    if events_deleted or issues_deleted:
        logger.info("retention: deleted %s events and %s issues", events_deleted, issues_deleted)
    return {"events": events_deleted, "issues": issues_deleted, "notifications": old_notifications}
