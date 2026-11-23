"""Periodic jobs of the monitors app (registered in `MonitorsConfig.ready`, run by `warden_worker`)."""

import logging
from datetime import timedelta

from django.utils import timezone

from . import conf
from .checkins import detect_missed, detect_timeouts
from .models import (
    CheckIn,
    DeliveryStatus,
    MonitorIncident,
    MonitorNotification,
    PendingCheckIn,
    UptimeCheck,
    UptimeIncident,
)
from .notify import process_notifications
from .uptime import run_due_checks

logger = logging.getLogger("warden.monitors")

DELETE_BATCH = 2000


def check_crons() -> dict[str, int]:
    """Timeouts first (a timed-out run is a failure), then missed check-ins."""
    return {"timeouts": detect_timeouts(), "missed": detect_missed()}


def run_uptime() -> int:
    return run_due_checks()


def send_notifications() -> int:
    return process_notifications()


def _delete_in_batches(queryset) -> int:
    deleted = 0
    while True:
        ids = list(queryset.values_list("id", flat=True)[:DELETE_BATCH])
        if not ids:
            return deleted
        deleted += queryset.model.objects.filter(id__in=ids).delete()[0]


def retention(days: int | None = None) -> dict[str, int]:
    """Delete check-ins, uptime results, resolved incidents and finished notifications past retention."""
    cutoff = timezone.now() - timedelta(days=days or conf.retention_days())
    stats = {
        "checkins": _delete_in_batches(CheckIn.objects.filter(created_at__lt=cutoff).exclude(status="in_progress")),
        "incidents": _delete_in_batches(MonitorIncident.objects.filter(resolved_at__lt=cutoff)),
        "uptimeChecks": _delete_in_batches(UptimeCheck.objects.filter(checked_at__lt=cutoff)),
        "uptimeIncidents": _delete_in_batches(UptimeIncident.objects.filter(resolved_at__lt=cutoff)),
        "notifications": _delete_in_batches(
            MonitorNotification.objects.filter(
                created_at__lt=cutoff, status__in=[DeliveryStatus.SENT, DeliveryStatus.FAILED]
            )
        ),
    }
    PendingCheckIn.objects.filter(created_at__lt=timezone.now() - timedelta(hours=1)).delete()
    if any(stats.values()):
        logger.info("monitors retention: %s", stats)
    return stats
