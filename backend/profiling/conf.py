"""Configuration of the profiling app.

Read from Django settings when defined there (tests override them with `settings`), else from the
environment, so the shared `warden/settings.py` does not need to know about this feature.
"""

import os
from pathlib import Path

from django.conf import settings


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    try:
        return int(value) if value else default
    except ValueError:
        return default


def _int_setting(name: str, default: int) -> int:
    if hasattr(settings, name):
        return int(getattr(settings, name))
    return _env_int(name, default)


def retention_days() -> int:
    """Days to keep profiles (rows + blobs) and their pre-aggregated stats.

    `WARDEN_PROFILE_RETENTION_DAYS` (default 14: profiles are much larger than events), never longer than
    the global `EVENT_RETENTION_DAYS`."""
    days = _int_setting("WARDEN_PROFILE_RETENTION_DAYS", 14)
    global_days = getattr(settings, "EVENT_RETENTION_DAYS", None)
    if global_days:
        days = min(days, int(global_days))
    return max(1, days)


def default_quota_per_hour() -> int:
    """Profiles (transaction profiles + chunks) accepted per project and hour; 0 = unlimited."""
    return max(0, _int_setting("WARDEN_PROFILE_QUOTA_PER_HOUR", 1000))


def max_profile_size() -> int:
    """Maximum size (bytes, decompressed JSON) of one `profile` / `profile_chunk` item."""
    return max(1024, _int_setting("WARDEN_PROFILE_MAX_SIZE", 10 * 1024 * 1024))


def max_samples() -> int:
    """Maximum samples kept per profile (the rest are dropped and the profile is marked truncated)."""
    return max(100, _int_setting("WARDEN_PROFILE_MAX_SAMPLES", 100_000))


def storage_dir() -> Path:
    """Root directory of the compressed profile blobs (`WARDEN_PROFILE_STORAGE_DIR`)."""
    value = getattr(settings, "WARDEN_PROFILE_STORAGE_DIR", None) or os.environ.get("WARDEN_PROFILE_STORAGE_DIR", "")
    if value:
        return Path(value)
    return Path(settings.BASE_DIR) / "media" / "profiles"


# Hard limits of the normalizer (not configurable: they bound memory and blob size).
MAX_FRAMES = 20_000
MAX_STACKS = 50_000
MAX_STACK_DEPTH = 256
MAX_THREADS = 256
# Function stats stored per profile (the functions with most total time; in-app ones are always kept).
MAX_FUNCTIONS_PER_PROFILE = 300
# Profiles merged into an aggregated flame graph.
MAX_AGGREGATED_PROFILES = 200
