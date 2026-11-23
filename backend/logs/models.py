"""Log storage: streams (one per distinct label set and project) and their lines, plus per-project settings,
daily ingestion counters and the per-minute rate window."""

from django.db import models
from django.db.models import Q

from orgs.models import Project

SEVERITIES = ["trace", "debug", "info", "warn", "error", "fatal", "unknown"]


class LogStream(models.Model):
    """A distinct label set of a project (Loki's stream). `labels_hash` = sha1 of the canonical JSON."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="log_streams", db_index=False)
    labels = models.JSONField(default=dict)
    labels_hash = models.CharField(max_length=40)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "labels_hash"], name="uniq_log_stream")]
        indexes = [models.Index(fields=["project", "last_seen"], name="logs_stream_seen")]

    def __str__(self) -> str:
        return f"{self.project_id} {self.labels}"


class LogEntry(models.Model):
    """One log line. The FKs have no own index: the composite indexes below start with them."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="log_entries", db_index=False)
    stream = models.ForeignKey(LogStream, on_delete=models.CASCADE, related_name="entries", db_index=False)
    timestamp = models.DateTimeField()
    received_at = models.DateTimeField()
    severity = models.CharField(max_length=8, default="unknown")
    severity_number = models.PositiveSmallIntegerField(default=0)
    body = models.TextField(blank=True)
    truncated = models.BooleanField(default=False)
    attributes = models.JSONField(default=dict, blank=True)
    trace_id = models.CharField(max_length=32, blank=True, default="")
    span_id = models.CharField(max_length=16, blank=True, default="")
    environment = models.CharField(max_length=64, blank=True, default="")
    release = models.CharField(max_length=200, blank=True, default="")
    source = models.CharField(max_length=8, default="loki")  # sentry | loki | otlp

    class Meta:
        indexes = [
            models.Index(fields=["project", "-timestamp", "-id"], name="logs_entry_project_ts"),
            models.Index(fields=["stream", "timestamp", "id"], name="logs_entry_stream_ts"),
            models.Index(fields=["project", "trace_id"], name="logs_entry_trace", condition=~Q(trace_id="")),
        ]

    def __str__(self) -> str:
        return f"{self.timestamp} {self.severity} {self.body[:60]}"


class LogSettings(models.Model):
    """Per-project overrides of the global defaults (`logs.conf`); null = default."""

    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="log_settings")
    retention_days = models.PositiveIntegerField(null=True, blank=True)
    # MB per UTC day; 0 = unlimited.
    daily_quota_mb = models.PositiveIntegerField(null=True, blank=True)
    # Lines per minute; 0 = unlimited.
    rate_limit_per_minute = models.PositiveIntegerField(null=True, blank=True)
    max_streams = models.PositiveIntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "configuración de logs"
        verbose_name_plural = "configuración de logs"

    def __str__(self) -> str:
        return f"Logs de {self.project}"


class LogDailyStat(models.Model):
    """Ingestion counters per project and UTC day (usage panel and quota)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="log_stats", db_index=False)
    date = models.DateField()
    accepted_lines = models.PositiveBigIntegerField(default=0)
    accepted_bytes = models.PositiveBigIntegerField(default=0)
    # Lines dropped, by reason.
    dropped_quota = models.PositiveBigIntegerField(default=0)
    dropped_rate = models.PositiveBigIntegerField(default=0)
    dropped_cardinality = models.PositiveBigIntegerField(default=0)
    dropped_invalid = models.PositiveBigIntegerField(default=0)
    dropped_scrub = models.PositiveBigIntegerField(default=0)
    # Accepted lines where the privacy scrubbers replaced something.
    scrubbed_lines = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "date"], name="uniq_log_daily_stat")]
        indexes = [models.Index(fields=["date"], name="logs_stat_date")]

    def __str__(self) -> str:
        return f"{self.project_id} · {self.date}: {self.accepted_lines}"


class LogRateWindow(models.Model):
    """Lines received per project and wall-clock minute (shared by every gunicorn worker)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+", db_index=False)
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "window_start"], name="uniq_log_rate_window")]

    def __str__(self) -> str:
        return f"{self.project_id} · {self.window_start}: {self.count}"
