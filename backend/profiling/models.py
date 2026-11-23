"""Profiling models: profile metadata (samples live in compressed blobs, see `storage.py`) and the
pre-aggregated per-hour stats that back the list/table queries."""

from django.db import models
from django.utils import timezone

from orgs.models import Project


class ProfileKind(models.TextChoices):
    TRANSACTION = "transaction", "Perfil de transacción"
    CHUNK = "chunk", "Fragmento de perfilado continuo"


class Profile(models.Model):
    """One `profile` item (transaction profile, sample format v1) or one `profile_chunk` (continuous, v2)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="profiles")
    # `event_id` of a transaction profile or `chunk_id` of a chunk (32 hex chars).
    profile_id = models.CharField(max_length=32)
    kind = models.CharField(max_length=16, choices=ProfileKind.choices)
    platform = models.CharField(max_length=32, default="other")
    environment = models.CharField(max_length=64, blank=True, default="")
    release = models.CharField(max_length=200, blank=True, default="")
    # Links to the performance feature (transactions / traces). Empty for chunks.
    transaction_name = models.CharField(max_length=200, blank=True, default="")
    transaction_id = models.CharField(max_length=32, blank=True, default="")
    trace_id = models.CharField(max_length=32, blank=True, default="")
    # Continuous profiling session id (chunks; also set on transaction profiles when present).
    profiler_id = models.CharField(max_length=32, blank=True, default="")
    timestamp = models.DateTimeField(help_text="Start of the profile (UTC).")
    duration_ns = models.BigIntegerField(default=0)
    sample_count = models.PositiveIntegerField(default=0)
    thread_count = models.PositiveSmallIntegerField(default=0)
    active_thread_id = models.CharField(max_length=64, blank=True, default="")
    truncated = models.BooleanField(default=False)
    sdk_name = models.CharField(max_length=64, blank=True, default="")
    sdk_version = models.CharField(max_length=64, blank=True, default="")
    runtime = models.CharField(max_length=100, blank=True, default="")
    os = models.CharField(max_length=100, blank=True, default="")
    device_arch = models.CharField(max_length=64, blank=True, default="")
    # Storage key of the gzip JSON blob (relative to the storage root) and its compressed size.
    blob_key = models.CharField(max_length=300)
    blob_size = models.PositiveIntegerField(default=0)
    received_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "profile_id"], name="profile_unique_per_project")]
        indexes = [
            models.Index(fields=["project", "timestamp"], name="profile_project_ts"),
            models.Index(fields=["project", "transaction_name", "timestamp"], name="profile_project_txn_ts"),
            models.Index(fields=["project", "trace_id"], name="profile_project_trace"),
            models.Index(fields=["project", "transaction_id"], name="profile_project_txn_id"),
            models.Index(fields=["project", "profiler_id", "timestamp"], name="profile_project_profiler"),
            models.Index(fields=["timestamp"], name="profile_ts"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.profile_id} ({self.transaction_name or self.profiler_id})"


class TransactionStat(models.Model):
    """Profiles per hour, transaction name, environment and release, with a duration histogram."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    bucket = models.DateTimeField()
    transaction_name = models.CharField(max_length=200, blank=True, default="")
    environment = models.CharField(max_length=64, blank=True, default="")
    release = models.CharField(max_length=200, blank=True, default="")
    count = models.PositiveIntegerField(default=0)
    duration_sum_ns = models.BigIntegerField(default=0)
    # Sparse log-bucket histogram {"<bucket>": count} (see `aggregate.hist_bucket`).
    duration_hist = models.JSONField(default=dict)
    last_seen = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "bucket", "transaction_name", "environment", "release"],
                name="profiling_txnstat_unique",
            )
        ]
        indexes = [models.Index(fields=["project", "bucket"], name="profiling_txnstat_bucket")]

    def __str__(self) -> str:
        return f"{self.transaction_name or '(continuo)'} @ {self.bucket:%Y-%m-%d %H}h: {self.count}"


class FunctionStat(models.Model):
    """Self/total time of one function (function + package) per hour, transaction, environment and release."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    bucket = models.DateTimeField()
    transaction_name = models.CharField(max_length=200, blank=True, default="")
    environment = models.CharField(max_length=64, blank=True, default="")
    release = models.CharField(max_length=200, blank=True, default="")
    fingerprint = models.CharField(max_length=16)
    function = models.CharField(max_length=256)
    package = models.CharField(max_length=256, blank=True, default="")
    in_app = models.BooleanField(default=False)
    self_ns = models.BigIntegerField(default=0)
    total_ns = models.BigIntegerField(default=0)
    self_samples = models.PositiveIntegerField(default=0)
    total_samples = models.PositiveIntegerField(default=0)
    # Profiles in which the function appeared, and the histogram of its total time per profile.
    occurrences = models.PositiveIntegerField(default=0)
    duration_hist = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "bucket", "transaction_name", "environment", "release", "fingerprint"],
                name="profiling_funcstat_unique",
            )
        ]
        indexes = [
            models.Index(fields=["project", "bucket"], name="profiling_funcstat_bucket"),
            models.Index(fields=["project", "transaction_name", "bucket"], name="profiling_funcstat_txn"),
        ]

    def __str__(self) -> str:
        return f"{self.package}:{self.function} @ {self.bucket:%Y-%m-%d %H}h"


class ProfilingSettings(models.Model):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="profiling_settings")
    # Profiles accepted per hour; null = server default (WARDEN_PROFILE_QUOTA_PER_HOUR), 0 = unlimited.
    quota_per_hour = models.PositiveIntegerField(null=True, blank=True)

    def __str__(self) -> str:
        return f"profiling settings of project {self.project_id}"


class ProfileQuotaWindow(models.Model):
    """Accepted / dropped profiles of a project in one wall-clock hour (shared by all workers)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)
    dropped = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "window_start"], name="profiling_quota_window_unique")
        ]

    def __str__(self) -> str:
        return f"{self.window_start:%Y-%m-%d %H}h: {self.count} (+{self.dropped} dropped)"
