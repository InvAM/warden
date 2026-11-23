"""Configuration of the replays app.

Read from Django settings when defined there (tests override them with `settings`), else from the
environment, so the shared `warden/settings.py` does not need to know about this feature.
"""

import os

from django.conf import settings


def _setting_int(name: str, default: int) -> int:
    if hasattr(settings, name):
        return int(getattr(settings, name))
    value = os.environ.get(name, "").strip()
    try:
        return int(value) if value else default
    except ValueError:
        return default


def retention_days() -> int:
    """Days to keep replays: `REPLAYS_RETENTION_DAYS`, never longer than `EVENT_RETENTION_DAYS`."""
    global_days = settings.EVENT_RETENTION_DAYS
    days = _setting_int("REPLAYS_RETENTION_DAYS", global_days)
    return max(1, min(days, global_days))


def max_segment_size() -> int:
    """Largest accepted recording segment once decompressed (bytes)."""
    return max(1024, _setting_int("REPLAYS_MAX_SEGMENT_SIZE", 10 * 1024 * 1024))


def max_segments() -> int:
    """Segments kept per replay (the browser SDK sends one every ~5 s, and caps replays at 60 min)."""
    return max(1, _setting_int("REPLAYS_MAX_SEGMENTS", 1000))
