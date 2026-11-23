"""Configuration of the monitors app.

Read from Django settings when defined there (tests override them with `settings`), else from the
environment, so the shared `warden/settings.py` does not need to know about this feature.
"""

import os

from django.conf import settings


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    try:
        return int(value) if value else default
    except ValueError:
        return default


def _setting(name: str, default):
    if hasattr(settings, name):
        return getattr(settings, name)
    if isinstance(default, bool):
        return _env_bool(name, default)
    return _env_int(name, default)


def uptime_allow_private() -> bool:
    """`WARDEN_UPTIME_ALLOW_PRIVATE=true` lets uptime checks reach private/loopback/link-local addresses."""
    return bool(_setting("WARDEN_UPTIME_ALLOW_PRIVATE", False))


def uptime_workers() -> int:
    """Concurrent uptime checks per worker turn (bounded thread pool)."""
    return max(1, min(32, int(_setting("WARDEN_UPTIME_WORKERS", 8))))


def uptime_batch() -> int:
    """Maximum uptime checks started per worker turn."""
    return max(1, int(_setting("WARDEN_UPTIME_BATCH", 50)))


def retention_days() -> int:
    """Days to keep cron check-ins, uptime check results and delivered monitor notifications."""
    return max(1, int(_setting("WARDEN_MONITORS_RETENTION_DAYS", 90)))
