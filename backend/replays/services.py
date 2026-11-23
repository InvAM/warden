"""Replay settings, drop counters, merging of replay_event payloads, error linking and retention."""

import logging
from datetime import UTC, datetime, timedelta

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from ingest.normalize import _contexts_from_user_agent, normalize_event_id, parse_timestamp

from . import conf
from .models import MAX_IDS, MAX_URLS, Replay, ReplayDropStat, ReplaySegment, ReplaySettings

logger = logging.getLogger("warden.replays")

DELETE_BATCH = 1000
DROP_STATS_RETENTION_DAYS = 90
USER_KEYS = ("id", "username", "email", "name")
MAX_TAGS = 50


# --- settings and counters --------------------------------------------------------------------


def settings_for(project) -> ReplaySettings:
    """The project's settings row, or an unsaved one with the defaults (replays off)."""
    return ReplaySettings.objects.filter(project=project).first() or ReplaySettings(project=project)


def replay_config(project) -> tuple[bool, bool]:
    """(enabled, require_masking) with one indexed lookup."""
    row = ReplaySettings.objects.filter(project=project).values_list("enabled", "require_masking").first()
    return (bool(row[0]), bool(row[1])) if row else (False, True)


def count_drop(project, reason: str) -> None:
    """Add one dropped segment to today's counter; never fails ingestion."""
    today = timezone.now().date()
    rows = ReplayDropStat.objects.filter(project=project, date=today, reason=reason)
    try:
        with transaction.atomic():
            if not rows.update(count=F("count") + 1):
                with transaction.atomic():
                    ReplayDropStat.objects.create(project=project, date=today, reason=reason, count=1)
    except IntegrityError:
        rows.update(count=F("count") + 1)
    except Exception:
        logger.exception("could not count a dropped replay segment (project %s)", project.pk)


# --- replay_event merging ---------------------------------------------------------------------


def _str(value, limit: int) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value)[:limit]


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _merge(existing: list, new, limit: int, normalize) -> list:
    out = list(existing)
    seen = set(out)
    for value in new if isinstance(new, list) else []:
        value = normalize(value)
        if value and value not in seen and len(out) < limit:
            out.append(value)
            seen.add(value)
    return out


def _url(value) -> str | None:
    return value[:1000] if isinstance(value, str) and value.strip() else None


def _user_agent(event: dict) -> str:
    headers = _dict(_dict(event.get("request")).get("headers"))
    for key, value in headers.items():
        if str(key).lower() == "user-agent" and isinstance(value, str):
            return value
    return ""


def _tags(value) -> list[list[str]]:
    if isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, list):
        pairs = [tuple(p) for p in value if isinstance(p, (list, tuple)) and len(p) == 2]
    else:
        pairs = []
    return [[str(k)[:64], str(v)[:200]] for k, v in pairs[:MAX_TAGS] if v is not None]


def client_info(event: dict) -> dict:
    """Browser and OS of a replay_event, read before scrubbing (versions such as `155.0.0.0` look like IPs)."""
    contexts = _dict(event.get("contexts"))
    parsed = _contexts_from_user_agent(_user_agent(event))
    browser = _dict(contexts.get("browser")) or parsed.get("browser", {})
    os_ = _dict(contexts.get("os")) or parsed.get("os", {})
    return {
        "browser_name": _str(browser.get("name"), 64),
        "browser_version": _str(browser.get("version"), 32),
        "os_name": _str(os_.get("name"), 64),
        "os_version": _str(os_.get("version"), 32),
    }


def new_replay(project, replay_id: str, event: dict, now: datetime) -> Replay:
    timestamp = parse_timestamp(event.get("timestamp"), now)
    started = parse_timestamp(event.get("replay_start_timestamp"), timestamp)
    return Replay.objects.create(
        project=project, replay_id=replay_id, started_at=min(started, timestamp), finished_at=timestamp
    )


def apply_replay_event(replay: Replay, event: dict, now: datetime, client: dict | None = None) -> None:
    """Merge one segment's (scrubbed) replay_event into the replay (`client`: see `client_info`). Not saved."""
    timestamp = parse_timestamp(event.get("timestamp"), now)
    if event.get("replay_start_timestamp") is not None:
        replay.started_at = min(replay.started_at, parse_timestamp(event.get("replay_start_timestamp"), timestamp))
    replay.started_at = min(replay.started_at, timestamp)
    replay.finished_at = max(replay.finished_at, timestamp)

    for field, key, limit in (
        ("replay_type", "replay_type", 16),
        ("environment", "environment", 64),
        ("release", "release", 250),
        ("dist", "dist", 64),
        ("platform", "platform", 32),
    ):
        if not getattr(replay, field):
            setattr(replay, field, _str(event.get(key), limit))

    request_url = _url(_dict(event.get("request")).get("url"))
    replay.urls = _merge(replay.urls, event.get("urls"), MAX_URLS, _url)
    if not replay.urls and request_url:
        replay.urls = [request_url]
    if not replay.url:
        replay.url = replay.urls[0] if replay.urls else request_url or ""
    replay.error_ids = _merge(replay.error_ids, event.get("error_ids"), MAX_IDS, normalize_event_id)
    replay.error_count = len(replay.error_ids)
    replay.trace_ids = _merge(replay.trace_ids, event.get("trace_ids"), MAX_IDS, normalize_event_id)

    for field, value in (client or {}).items():
        if not getattr(replay, field):
            setattr(replay, field, value)
    sdk = _dict(event.get("sdk"))
    if sdk and not replay.sdk_name:
        replay.sdk_name = _str(sdk.get("name"), 64)
        replay.sdk_version = _str(sdk.get("version"), 32)
    user = _dict(event.get("user"))
    if user and not replay.user:
        replay.user = {k: _str(user[k], 200) for k in USER_KEYS if user.get(k) not in (None, "", {}, [])}
    if not replay.tags:
        replay.tags = _tags(event.get("tags"))


# --- error events <-> replays -----------------------------------------------------------------


def replay_id_of(data: dict) -> str | None:
    return normalize_event_id(_dict(_dict(data.get("contexts")).get("replay")).get("replay_id"))


def add_replay_context(ctx, event) -> None:
    """Event enricher: `contexts.replay.replay_id` from the `replayId` tag or the envelope's trace header.

    The browser SDK tags errors with `replayId` (session and buffer mode) and puts the replay id in the
    dynamic sampling context; Sentry exposes it as `contexts.replay.replay_id`, so Warden does too.
    """
    contexts = event.data.get("contexts")
    if not isinstance(contexts, dict) or replay_id_of(event.data):
        return
    replay_id = None
    for key, value in event.tags:
        if key == "replayId":
            replay_id = normalize_event_id(value)
            break
    if replay_id is None and ctx is not None:
        replay_id = normalize_event_id(_dict(ctx.envelope_headers.get("trace")).get("replay_id"))
    if replay_id:
        contexts["replay"] = {"type": "replay", "replay_id": replay_id}


def link_error(ctx, stored) -> None:
    """Event-stored hook: an error captured during a replay counts in its `error_ids`.

    The SDK lists the errors of each segment in `error_ids`; errors stored after their segment (or never
    listed) are added here.
    """
    event = stored.event
    replay_id = replay_id_of(event.data or {})
    if replay_id is None:
        return
    with transaction.atomic():
        replay = Replay.objects.select_for_update().filter(project_id=event.project_id, replay_id=replay_id).first()
        if replay is None or event.event_id in replay.error_ids or len(replay.error_ids) >= MAX_IDS:
            return
        replay.error_ids = [*replay.error_ids, event.event_id]
        replay.error_count = len(replay.error_ids)
        replay.save(update_fields=["error_ids", "error_count", "updated_at"])


# --- retention --------------------------------------------------------------------------------


def _delete_in_batches(queryset) -> int:
    total = 0
    while True:
        ids = list(queryset.values_list("pk", flat=True)[:DELETE_BATCH])
        if not ids:
            return total
        queryset.model.objects.filter(pk__in=ids).delete()
        total += len(ids)


def cleanup(now: datetime | None = None) -> dict:
    """Periodic job: delete replays (and segments) older than the retention, and old drop counters."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=conf.retention_days())
    counts = {
        "replays": _delete_in_batches(Replay.objects.filter(started_at__lt=cutoff)),
        "segments": _delete_in_batches(ReplaySegment.objects.filter(timestamp__lt=cutoff)),
    }
    stats_cutoff = (now - timedelta(days=DROP_STATS_RETENTION_DAYS)).astimezone(UTC).date()
    counts["dropStats"] = ReplayDropStat.objects.filter(date__lt=stats_cutoff).delete()[0]
    if counts["replays"] or counts["segments"]:
        logger.info("replays retention: %s", counts)
    return counts
