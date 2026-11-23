"""Periodic jobs of the servers app (registered in `ServersConfig.ready()`, run by `warden_worker`)."""

import logging
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from . import alerting, conf
from .models import (
    DeliveryStatus,
    DirtyHour,
    Host,
    HostProject,
    HourPoint,
    MetricRateWindow,
    MinutePoint,
    Series,
    ServerIncident,
    ServerNotification,
    ServerSettings,
)

logger = logging.getLogger("warden.servers")

DELETE_BATCH = 5000
MAX_BATCHES = 40
# Hours rolled up on each run when nothing is marked dirty: the current one and the previous ones (late samples).
RECENT_HOURS = 3
INCIDENT_RETENTION_DAYS = 90
NOTIFICATION_RETENTION_DAYS = 30


def evaluate_alerts() -> dict[str, int]:
    return alerting.evaluate_all()


def send_notifications() -> int:
    return alerting.process_notifications()


# --- hourly rollups -----------------------------------------------------------------------------------------


def rollup_hour(hour) -> int:
    """(Re)compute the hourly points of `hour` from its minute points (idempotent: rows are replaced)."""
    end = hour + timedelta(hours=1)
    merged: dict[int, list] = {}
    rows = MinutePoint.objects.filter(ts__gte=hour, ts__lt=end).order_by("series_id", "ts")
    for sid, n, total, low, high, last in rows.values_list("series_id", "n", "sum", "min", "max", "last").iterator(
        chunk_size=5000
    ):
        point = merged.get(sid)
        if point is None:
            merged[sid] = [n, total, low, high, last]
        else:
            point[0] += n
            point[1] += total
            point[2] = min(point[2], low)
            point[3] = max(point[3], high)
            point[4] = last
    HourPoint.objects.bulk_create(
        [
            HourPoint(series_id=sid, ts=hour, n=p[0], sum=p[1], min=p[2], max=p[3], last=p[4])
            for sid, p in merged.items()
        ],
        update_conflicts=True,
        unique_fields=["series", "ts"],
        update_fields=["n", "sum", "min", "max", "last"],
        batch_size=1000,
    )
    return len(merged)


def rollup(now=None) -> int:
    now = now or timezone.now()
    current = now.replace(minute=0, second=0, microsecond=0)
    hours = {current - timedelta(hours=i) for i in range(RECENT_HOURS)}
    dirty = list(DirtyHour.objects.order_by("ts")[:48])
    hours |= {d.ts for d in dirty}
    total = sum(rollup_hour(hour) for hour in sorted(hours))
    if dirty:
        DirtyHour.objects.filter(pk__in=[d.pk for d in dirty]).delete()
    return total


# --- retention ----------------------------------------------------------------------------------------------


def _delete_in_batches(queryset, budget: list[int]) -> int:
    deleted = 0
    while budget[0] > 0:
        ids = list(queryset.values_list("pk", flat=True)[:DELETE_BATCH])
        if not ids:
            break
        queryset.model.objects.filter(pk__in=ids).delete()
        deleted += len(ids)
        budget[0] -= 1
        if len(ids) < DELETE_BATCH:
            break
    return deleted


def retention_for(organization_id: int, overrides: dict) -> tuple[int, int]:
    """(minute days, hour days) of an organization."""
    row = overrides.get(organization_id)
    minutes = conf.minute_retention_days()
    hours = conf.hour_retention_days()
    if row is not None:
        if row[0]:
            minutes = min(row[0], conf.max_retention_days())
        if row[1]:
            hours = min(row[1], conf.max_retention_days())
    return minutes, max(minutes, hours)


def retention(now=None) -> dict[str, int]:
    """Delete minute / hourly points past their retention (per organization), then series, project links and
    hosts not seen within the hourly retention, old incidents, notifications and rate windows."""
    now = now or timezone.now()
    budget = [MAX_BATCHES]
    overrides = {
        org: (minutes, hours)
        for org, minutes, hours in ServerSettings.objects.values_list(
            "organization_id", "minute_retention_days", "hour_retention_days"
        )
    }
    result = {"minutes": 0, "hours": 0, "series": 0, "hosts": 0}
    for organization_id in Host.objects.order_by().values_list("organization_id", flat=True).distinct():
        minute_days, hour_days = retention_for(organization_id, overrides)
        in_org = Q(series__host__organization_id=organization_id)
        result["minutes"] += _delete_in_batches(
            MinutePoint.objects.filter(in_org, ts__lt=now - timedelta(days=minute_days)), budget
        )
        result["hours"] += _delete_in_batches(
            HourPoint.objects.filter(in_org, ts__lt=now - timedelta(days=hour_days)), budget
        )
        stale = now - timedelta(days=hour_days)
        result["series"] += (
            Series.objects.filter(host__organization_id=organization_id, last_seen__lt=stale)
            .delete()[1]
            .get("servers.Series", 0)
        )
        HostProject.objects.filter(host__organization_id=organization_id, last_seen__lt=stale).delete()
        result["hosts"] += (
            Host.objects.filter(organization_id=organization_id, last_seen__lt=stale).delete()[1].get("servers.Host", 0)
        )
    ServerIncident.objects.filter(
        resolved_at__lt=now - timedelta(days=INCIDENT_RETENTION_DAYS), resolved_at__isnull=False
    ).delete()
    ServerNotification.objects.filter(
        created_at__lt=now - timedelta(days=NOTIFICATION_RETENTION_DAYS),
        status__in=[DeliveryStatus.SENT, DeliveryStatus.FAILED],
    ).delete()
    MetricRateWindow.objects.filter(window_start__lt=now - timedelta(hours=1)).delete()
    DirtyHour.objects.filter(ts__lt=now - timedelta(days=conf.max_retention_days())).delete()
    if any(result.values()):
        logger.info("servers retention: %s", result)
    return result
