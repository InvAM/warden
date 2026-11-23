"""Time-series helpers shared by project and issue endpoints."""

from collections import defaultdict
from datetime import datetime, timedelta

from django.db.models import Count, QuerySet
from django.db.models.functions import TruncDay, TruncHour
from django.utils import timezone


def hour_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or timezone.now()
    current = now.replace(minute=0, second=0, microsecond=0)
    return current - timedelta(hours=23), current


def day_window(days: int = 14, now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or timezone.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=days - 1), today


def hourly_series(events: QuerySet, group_field: str, now: datetime | None = None) -> dict[int, list[int]]:
    """24 hourly buckets (oldest first, last = current hour) per value of `group_field`."""
    start, _ = hour_window(now)
    series: dict[int, list[int]] = defaultdict(lambda: [0] * 24)
    rows = (
        events.filter(timestamp__gte=start)
        .annotate(bucket=TruncHour("timestamp"))
        .values(group_field, "bucket")
        .annotate(count=Count("id"))
        .order_by()
    )
    for row in rows:
        index = int((row["bucket"] - start).total_seconds() // 3600)
        if 0 <= index < 24:
            series[row[group_field]][index] += row["count"]
    return series


def daily_series(events: QuerySet, days: int = 14, now: datetime | None = None) -> list[int]:
    """`days` daily buckets (oldest first, last = today, UTC)."""
    start, _ = day_window(days, now)
    series = [0] * days
    rows = (
        events.filter(timestamp__gte=start)
        .annotate(bucket=TruncDay("timestamp"))
        .values("bucket")
        .annotate(count=Count("id"))
        .order_by()
    )
    for row in rows:
        index = (row["bucket"].date() - start.date()).days
        if 0 <= index < days:
            series[index] += row["count"]
    return series
