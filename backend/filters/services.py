from datetime import timedelta

from django.utils import timezone

from .models import FilteredStat

STATS_RETENTION_DAYS = 90


def cleanup_stats(now=None) -> int:
    """Periodic retention of the filtered-events counters."""
    now = now or timezone.now()
    return FilteredStat.objects.filter(date__lt=(now - timedelta(days=STATS_RETENTION_DAYS)).date()).delete()[0]
