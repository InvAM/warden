"""Periodic jobs of the profiling app (registered in `ProfilingConfig.ready`, run by `warden_worker`)."""

import logging
from datetime import timedelta

from django.utils import timezone

from . import conf
from .models import FunctionStat, Profile, ProfileQuotaWindow, TransactionStat

logger = logging.getLogger("warden.profiling")

DELETE_BATCH = 500


def _delete_in_batches(queryset, batch: int = DELETE_BATCH) -> int:
    deleted = 0
    while True:
        ids = list(queryset.values_list("id", flat=True)[:batch])
        if not ids:
            return deleted
        deleted += queryset.model.objects.filter(id__in=ids).delete()[0]


def retention(days: int | None = None) -> dict[str, int]:
    """Delete profiles (and, through the post_delete signal, their blobs) and stats past retention."""
    now = timezone.now()
    cutoff = now - timedelta(days=days or conf.retention_days())
    stats = {
        # Row-by-row deletes fire `post_delete`, which removes each blob after the batch commits.
        "profiles": _delete_in_batches(Profile.objects.filter(timestamp__lt=cutoff)),
        "transactionStats": _delete_in_batches(TransactionStat.objects.filter(bucket__lt=cutoff), 5000),
        "functionStats": _delete_in_batches(FunctionStat.objects.filter(bucket__lt=cutoff), 5000),
        "quotaWindows": ProfileQuotaWindow.objects.filter(window_start__lt=now - timedelta(days=2)).delete()[0],
    }
    if any(stats.values()):
        logger.info("profiling retention: %s", stats)
    return stats
