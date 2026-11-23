"""Per-project limits (effective settings, per-minute rate window, daily quota) and the daily counters."""

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from ingest.errors import RateLimited

from . import conf
from .models import LogDailyStat, LogRateWindow, LogSettings

STAT_FIELDS = (
    "accepted_lines",
    "accepted_bytes",
    "dropped_quota",
    "dropped_rate",
    "dropped_cardinality",
    "dropped_invalid",
    "dropped_scrub",
    "scrubbed_lines",
)


class LogRateLimited(RateLimited):
    """429 for log pushes. Sentry SDKs back off only the `log_item` category; Loki agents retry later."""

    def __init__(self, retry_after: int):
        super().__init__(retry_after)
        self.detail = "El proyecto superó su límite de líneas de log por minuto."
        self.args = (self.detail,)

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Retry-After": str(self.retry_after),
            "X-Sentry-Rate-Limits": f"{self.retry_after}:log_item;log_byte:project:rate_limited",
        }


class Limits:
    """Effective limits of a project (its `LogSettings` overrides, else the global defaults)."""

    def __init__(self, project):
        row = LogSettings.objects.filter(project=project).first()
        self.row = row
        self.retention_days = (
            min(row.retention_days, conf.max_retention_days()) if row and row.retention_days else conf.retention_days()
        )
        quota_mb = row.daily_quota_mb if row and row.daily_quota_mb is not None else conf.daily_quota_mb()
        self.daily_quota_bytes = quota_mb * 1024 * 1024
        self.rate_limit = (
            row.rate_limit_per_minute if row and row.rate_limit_per_minute is not None else conf.rate_limit()
        )
        self.max_streams = row.max_streams if row and row.max_streams else conf.max_streams()


def add_stats(project, **counts: int) -> None:
    """Add to today's counters (one UPDATE, or INSERT on the first batch of the day)."""
    counts = {k: v for k, v in counts.items() if v}
    if not counts:
        return
    today = timezone.now().date()
    rows = LogDailyStat.objects.filter(project=project, date=today)
    with transaction.atomic():
        if rows.update(**{k: F(k) + v for k, v in counts.items()}):
            return
        try:
            with transaction.atomic():
                LogDailyStat.objects.create(project=project, date=today, **counts)
        except IntegrityError:
            rows.update(**{k: F(k) + v for k, v in counts.items()})


def bytes_used_today(project) -> int:
    today = timezone.now().date()
    return (
        LogDailyStat.objects.filter(project=project, date=today).values_list("accepted_bytes", flat=True).first() or 0
    )


def consume_rate(project, limits: Limits, lines: int) -> None:
    """Count `lines` against the current minute; raise LogRateLimited (and count the drop) when over the limit."""
    if not limits.rate_limit or lines <= 0:
        return
    now = timezone.now()
    window = now.replace(second=0, microsecond=0)
    windows = LogRateWindow.objects.filter(project=project, window_start=window)
    with transaction.atomic():
        if not windows.update(count=F("count") + lines):
            try:
                with transaction.atomic():
                    LogRateWindow.objects.create(project=project, window_start=window, count=lines)
            except IntegrityError:
                windows.update(count=F("count") + lines)
        current = windows.values_list("count", flat=True).get()
    if current > limits.rate_limit:
        add_stats(project, dropped_rate=lines)
        raise LogRateLimited(retry_after=max(1, 60 - now.second))
