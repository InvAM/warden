"""Periodic jobs of the performance app (registered in `PerformanceConfig.ready()`)."""

import logging
from datetime import timedelta

from django.utils import timezone

from . import conf
from .models import PerformanceIssue, RunScore, Span, Transaction, TransactionRateWindow, WebVitalSample

logger = logging.getLogger("warden.performance")

DELETE_BATCH = 500
# Batches per model and run, so the sequential worker loop stays responsive; the rest goes on the next run.
MAX_BATCHES = 40


def _delete_old(queryset) -> int:
    deleted = 0
    for _ in range(MAX_BATCHES):
        ids = list(queryset.values_list("pk", flat=True)[:DELETE_BATCH])
        if not ids:
            break
        queryset.model.objects.filter(pk__in=ids).delete()
        deleted += len(ids)
    return deleted


def retention(now=None) -> dict[str, int]:
    """Delete performance data older than `conf.retention_days()` (at most EVENT_RETENTION_DAYS).

    Transactions cascade to their spans, tags, gen_ai spans, agent runs and N+1 samples. Per-project retention
    and purges are run by the privacy app through `warden.retention`."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=conf.retention_days())
    result = {
        "transactions": _delete_old(Transaction.objects.filter(timestamp__lt=cutoff)),
        "standaloneSpans": _delete_old(Span.objects.filter(transaction__isnull=True, start_timestamp__lt=cutoff)),
        "vitals": _delete_old(WebVitalSample.objects.filter(timestamp__lt=cutoff)),
        "issues": _delete_old(PerformanceIssue.objects.filter(last_seen__lt=cutoff)),
        "runScores": _delete_old(RunScore.objects.filter(created_at__lt=cutoff)),
    }
    TransactionRateWindow.objects.filter(window_start__lt=now - timedelta(hours=1)).delete()
    if any(result.values()):
        logger.info("performance retention: %s", result)
    return result
