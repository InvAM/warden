"""Configuration of the servers app (server metrics sent by warden-agent).

Read from Django settings when defined there (tests override them with `settings`), else from the environment,
like `logs.conf`. Per-organization overrides of the retention live in `ServerSettings` (null = these defaults).
"""

import os

from django.conf import settings


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    try:
        return int(value) if value else default
    except ValueError:
        return default


def _setting(name: str, default: int) -> int:
    if hasattr(settings, name):
        return int(getattr(settings, name))
    return _env_int(name, default)


def minute_retention_days() -> int:
    """Days of per-minute points (`WARDEN_SERVER_MINUTE_RETENTION_DAYS`, default 7)."""
    return max(1, _setting("WARDEN_SERVER_MINUTE_RETENTION_DAYS", 7))


def hour_retention_days() -> int:
    """Days of hourly points (`WARDEN_SERVER_HOUR_RETENTION_DAYS`, default 90); also how long a silent host,
    its projects and series are kept."""
    return max(minute_retention_days(), _setting("WARDEN_SERVER_HOUR_RETENTION_DAYS", 90))


def max_retention_days() -> int:
    """Upper bound for an organization's own retention override."""
    return max(hour_retention_days(), _setting("WARDEN_SERVER_MAX_RETENTION_DAYS", 400))


def rate_limit() -> int:
    """Metrics requests per minute and project before 429 (the agent sends ~4); 0 = unlimited."""
    return max(0, _setting("WARDEN_SERVER_RATE_LIMIT", 120))


def max_body() -> int:
    """Bytes of a metrics request, compressed and decompressed."""
    return max(64 * 1024, _setting("WARDEN_SERVER_MAX_BODY", 4 * 1024 * 1024))


def max_samples() -> int:
    """Samples in one request (the agent sends a few; a spool replay sends one batch per request)."""
    return max(1, _setting("WARDEN_SERVER_MAX_SAMPLES", 500))


def max_series_per_host() -> int:
    """Distinct series (metric + target) per host; new ones beyond it are ignored."""
    return max(100, _setting("WARDEN_SERVER_MAX_SERIES_PER_HOST", 3000))


def max_hosts_per_org() -> int:
    return max(1, _setting("WARDEN_SERVER_MAX_HOSTS", 200))


def max_future_seconds() -> int:
    """Samples further in the future than this are clamped to the reception time."""
    return 600
