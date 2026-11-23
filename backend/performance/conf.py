"""Configuration of the performance app.

Read from Django settings when defined there (tests override them with `settings`), else from the
environment, so the shared `warden/settings.py` does not need to know about this feature.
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


def retention_days() -> int:
    """Days to keep transactions, spans, gen_ai rows and web-vital samples: `EVENT_RETENTION_DAYS`, or the shorter
    `WARDEN_TRANSACTION_RETENTION_DAYS` when set (never longer than the error retention)."""
    global_days = max(1, int(getattr(settings, "EVENT_RETENTION_DAYS", 30)))
    own = _setting("WARDEN_TRANSACTION_RETENTION_DAYS", 0)
    return min(own, global_days) if own > 0 else global_days


def default_rate_limit() -> int:
    """Transactions (and standalone spans) per minute and project unless the project overrides it; 0 = unlimited."""
    return max(0, _setting("WARDEN_TRANSACTION_RATE_LIMIT", 1000))


def max_spans() -> int:
    """Spans kept per transaction; the rest are dropped (counted in `spansDropped`)."""
    return max(1, _setting("WARDEN_MAX_SPANS_PER_TRANSACTION", 1000))


def max_transaction_size() -> int:
    """Max size in bytes of one (decompressed) transaction or span envelope item; larger items get 413."""
    return max(1024, _setting("WARDEN_MAX_TRANSACTION_SIZE", 1024 * 1024))


def n_plus_one_min_repeats() -> int:
    """Sequential repetitions of the same normalized DB query that make an N+1 performance issue."""
    return max(2, _setting("WARDEN_N_PLUS_ONE_MIN_REPEATS", 5))


def n_plus_one_min_duration_ms() -> int:
    """Minimum total duration (ms) of the repeated queries to report an N+1 (0 = any)."""
    return max(0, _setting("WARDEN_N_PLUS_ONE_MIN_DURATION_MS", 0))


def sample_limit() -> int:
    """Max rows read into Python to compute percentiles on databases without `percentile_cont` (SQLite)."""
    return max(100, _setting("WARDEN_PERFORMANCE_SAMPLE_LIMIT", 50_000))
