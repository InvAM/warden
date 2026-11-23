"""Per-project settings, the compiled-rules cache, the ingestion hook and the detection counters."""

import logging
import threading
from collections import Counter

from django.conf import settings as django_settings
from django.db import connection, transaction
from django.utils import timezone

from .models import PrivacySettings, ScrubStat
from .rules import RuleSet, compile_ruleset
from .scrubber import Scrubber

logger = logging.getLogger("warden.privacy")

# Compiled rules per project, keyed by the settings' `updated_at` (None = no row, defaults). Every save bumps
# `updated_at`, so every gunicorn worker recompiles on its next event: no cross-process invalidation needed.
_cache: dict[int, tuple[object, RuleSet]] = {}
_cache_lock = threading.Lock()
_MAX_CACHED = 4096
_default_ruleset: RuleSet | None = None


def settings_for(project) -> PrivacySettings:
    """Saved settings, or an unsaved instance with the defaults (rows are created on the first save)."""
    return PrivacySettings.objects.filter(project=project).first() or PrivacySettings(project=project)


def default_ruleset() -> RuleSet:
    global _default_ruleset
    if _default_ruleset is None:
        _default_ruleset = compile_ruleset(PrivacySettings())
    return _default_ruleset


def ruleset_for(project_id: int | None) -> RuleSet:
    if project_id is None:
        return default_ruleset()
    row = PrivacySettings.objects.filter(project_id=project_id).first()
    if row is None:
        return default_ruleset()
    version = row.updated_at
    cached = _cache.get(project_id)
    if cached is not None and cached[0] == version:
        return cached[1]
    ruleset = compile_ruleset(row)
    with _cache_lock:
        if len(_cache) >= _MAX_CACHED:
            _cache.clear()
        _cache[project_id] = (version, ruleset)
    return ruleset


def forget(project_id: int) -> None:
    _cache.pop(project_id, None)


def effective_retention_days(config: PrivacySettings) -> int:
    global_days = django_settings.EVENT_RETENTION_DAYS
    return min(config.retention_days, global_days) if config.retention_days else global_days


# --- ingestion hook ---------------------------------------------------------------------------


def scrub_payload(ctx, kind: str, payload: dict) -> None:
    """`register_payload_scrubber` hook. Raises on failure/timeout so the payload is dropped (fail closed)."""
    if not isinstance(payload, dict):
        return
    project = getattr(ctx, "project", None)
    ruleset = ruleset_for(project.pk if project is not None else None)
    if not ruleset.active:
        return
    if ruleset.drop_ip and ctx is not None:
        ctx.client_ip = None
    scrubber = Scrubber(ruleset)
    scrubber.payload(payload)
    if scrubber.counts and project is not None:
        record_counts(project.pk, scrubber.counts)


def record_counts(project_id: int, counts: Counter) -> None:
    """One multi-row upsert per payload (`count = count + excluded.count`); never fails ingestion."""
    rows = [(rule[:40], n) for rule, n in counts.items() if n > 0]
    if not rows:
        return
    table = connection.ops.quote_name(ScrubStat._meta.db_table)
    today = connection.ops.adapt_datefield_value(timezone.now().date())
    values = ", ".join(["(%s, %s, %s, %s)"] * len(rows))
    params = []
    for rule, n in rows:
        params += [project_id, today, rule, n]
    sql = (
        f"INSERT INTO {table} (project_id, date, rule, count) VALUES {values} "
        f"ON CONFLICT (project_id, date, rule) DO UPDATE SET count = {table}.count + excluded.count"
    )
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)
    except Exception:
        logger.exception("could not record privacy scrub counters (project %s)", project_id)
