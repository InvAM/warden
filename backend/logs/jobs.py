"""Periodic jobs of the logs app (registered in `LogsConfig.ready()`)."""

import logging
from datetime import timedelta

from django.db.models import Exists, OuterRef
from django.utils import timezone

from . import conf
from .models import LogDailyStat, LogEntry, LogRateWindow, LogSettings, LogStream

logger = logging.getLogger("warden.logs")

DELETE_BATCH = 5000
# Batches per run (all projects), so the sequential worker loop stays responsive; the rest goes on the next run.
MAX_BATCHES = 20
STATS_RETENTION_DAYS = 400


def _retention_by_project() -> dict[int, int]:
    overrides = dict(
        LogSettings.objects.filter(retention_days__isnull=False).values_list("project_id", "retention_days")
    )
    return {pid: min(days, conf.max_retention_days()) for pid, days in overrides.items() if days}


def retention(now=None) -> dict[str, int]:
    """Delete log lines older than their project's retention (`WARDEN_LOG_RETENTION_DAYS` or the project's
    override), in batches; then empty streams past retention, old rate windows and old daily counters.

    Per-project privacy retention and purges also cover lines through `warden.retention` ("logs.entries")."""
    now = now or timezone.now()
    default_days = conf.retention_days()
    overrides = _retention_by_project()
    batches = 0
    deleted = 0
    project_ids = list(LogStream.objects.order_by().values_list("project_id", flat=True).distinct())
    for project_id in project_ids:
        cutoff = now - timedelta(days=overrides.get(project_id, default_days))
        old = LogEntry.objects.filter(project_id=project_id, timestamp__lt=cutoff)
        while batches < MAX_BATCHES:
            ids = list(old.values_list("pk", flat=True)[:DELETE_BATCH])
            if not ids:
                break
            LogEntry.objects.filter(pk__in=ids).delete()
            deleted += len(ids)
            batches += 1
            if len(ids) < DELETE_BATCH:
                break
    shortest = min([default_days, *overrides.values()])
    empty = LogStream.objects.filter(last_seen__lt=now - timedelta(days=shortest)).filter(
        ~Exists(LogEntry.objects.filter(stream=OuterRef("pk")))
    )
    streams = empty.delete()[1].get("logs.LogStream", 0) if batches < MAX_BATCHES else 0
    LogRateWindow.objects.filter(window_start__lt=now - timedelta(hours=1)).delete()
    LogDailyStat.objects.filter(date__lt=(now - timedelta(days=STATS_RETENTION_DAYS)).date()).delete()
    result = {"entries": deleted, "streams": streams}
    if deleted or streams:
        logger.info("logs retention: %s", result)
    return result
