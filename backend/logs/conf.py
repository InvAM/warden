"""Configuration of the logs app.

Read from Django settings when defined there (tests override them with `settings`), else from the environment,
so the shared `warden/settings.py` does not need to know about this feature. Per-project overrides live in
`LogSettings` (null = these defaults).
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
    """Days to keep log lines (`WARDEN_LOG_RETENTION_DAYS`, default 14). Independent from EVENT_RETENTION_DAYS."""
    return max(1, _setting("WARDEN_LOG_RETENTION_DAYS", 14))


def max_retention_days() -> int:
    """Upper bound for a project's own retention override."""
    return max(retention_days(), _setting("WARDEN_LOG_MAX_RETENTION_DAYS", 90))


def daily_quota_mb() -> int:
    """Accepted log volume per project and UTC day, in MB (line bytes + attributes); 0 = unlimited."""
    return max(0, _setting("WARDEN_LOG_DAILY_QUOTA_MB", 1024))


def rate_limit() -> int:
    """Log lines per minute and project before pushes get 429; 0 = unlimited."""
    return max(0, _setting("WARDEN_LOG_RATE_LIMIT", 60_000))


def max_streams() -> int:
    """Distinct label sets (streams) per project; lines of new streams beyond it are rejected."""
    return max(1, _setting("WARDEN_LOG_MAX_STREAMS", 1000))


def max_labels() -> int:
    """Labels per stream (Loki's `max_label_names_per_series` is 15 too)."""
    return max(1, _setting("WARDEN_LOG_MAX_LABELS", 15))


def max_label_name_length() -> int:
    return max(8, _setting("WARDEN_LOG_MAX_LABEL_NAME_LENGTH", 128))


def max_label_value_length() -> int:
    return max(8, _setting("WARDEN_LOG_MAX_LABEL_VALUE_LENGTH", 512))


def max_line_bytes() -> int:
    """Bytes of a log line kept; longer lines are truncated (`truncated: true`)."""
    return max(256, _setting("WARDEN_LOG_MAX_LINE_BYTES", 16 * 1024))


def max_attributes() -> int:
    """Attributes (structured metadata) kept per line."""
    return max(1, _setting("WARDEN_LOG_MAX_ATTRIBUTES", 64))


def max_attribute_value_length() -> int:
    return max(16, _setting("WARDEN_LOG_MAX_ATTRIBUTE_VALUE_LENGTH", 2048))


def max_lines_per_request() -> int:
    """Lines in one push / envelope item; larger requests get 413."""
    return max(1, _setting("WARDEN_LOG_MAX_LINES_PER_REQUEST", 20_000))


def max_future_seconds() -> int:
    """Timestamps further in the future than this are clamped to the reception time."""
    return 600


def scan_limit() -> int:
    """Rows read into Python per request when a query needs Python-side filtering (`| json`, label filters)."""
    return max(1000, _setting("WARDEN_LOG_SCAN_LIMIT", 20_000))


def query_timeout_ms() -> int:
    """PostgreSQL `statement_timeout` for log searches (regex and substring scans)."""
    return max(1000, _setting("WARDEN_LOG_QUERY_TIMEOUT_MS", 15_000))
