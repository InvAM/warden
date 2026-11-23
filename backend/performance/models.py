"""Performance monitoring: transactions, spans, web-vital samples, N+1 performance issues and the error ↔ trace links.

Volume notes (PostgreSQL in production):
- `Transaction` and `Span` are append-only and deleted by age (`performance.retention`); spans are written with
  `bulk_create` and never updated.
- Every list/aggregate query filters by project + time range and hits one of the composite indexes below.
- Spans carry `project` (denormalized) and `category` (op prefix: `db`, `http`, `ui`, …) so the DB-query views scan
  `(project, category, start_timestamp)` without joining transactions.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from issues.models import Event
from orgs.models import Project


class PerformanceSettings(models.Model):
    """Per-project performance configuration (created on first write; defaults otherwise)."""

    project = models.OneToOneField(
        Project, on_delete=models.CASCADE, primary_key=True, related_name="performance_settings"
    )
    apdex_threshold_ms = models.PositiveIntegerField(default=300)
    # Transactions (and standalone spans) accepted per minute; None = WARDEN_TRANSACTION_RATE_LIMIT, 0 = unlimited.
    transaction_rate_limit_per_minute = models.PositiveIntegerField(null=True, blank=True)
    # Keep what the SDK sends of AI conversations (prompts, answers, tool arguments and results), after the
    # privacy scrubbers. Off: only tokens, models and times are stored.
    store_ai_content = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"performance settings of {self.project_id}"


class TransactionRateWindow(models.Model):
    """Per-minute transaction counter shared by all gunicorn workers (independent of the error counter)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "window_start"], name="uniq_transaction_rate_window")]

    def __str__(self) -> str:
        return f"{self.project_id}@{self.window_start}: {self.count}"


class Transaction(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="transactions")
    event_id = models.CharField(max_length=32)
    trace_id = models.CharField(max_length=32)
    span_id = models.CharField(max_length=16)
    parent_span_id = models.CharField(max_length=16, blank=True)
    name = models.CharField(max_length=200)
    source = models.CharField(max_length=16, blank=True)  # transaction_info.source: url, route, view, custom, ...
    op = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=32, default="unknown")
    is_failure = models.BooleanField(default=False)
    start_timestamp = models.DateTimeField()
    timestamp = models.DateTimeField()  # end
    duration_ms = models.FloatField()
    received_at = models.DateTimeField(auto_now_add=True)
    platform = models.CharField(max_length=32, default="other")
    environment = models.CharField(max_length=64, blank=True)
    release = models.CharField(max_length=250, blank=True)
    user_key = models.CharField(max_length=200, blank=True)
    tags = models.JSONField(default=list, blank=True)  # [[key, value], ...]
    measurements = models.JSONField(default=dict, blank=True)  # {name: {"value": float, "unit": str}}
    breakdown = models.JSONField(default=dict, blank=True)  # {op category: ms covered by its spans}
    span_count = models.PositiveIntegerField(default=0)
    spans_dropped = models.PositiveIntegerField(default=0)
    data = models.JSONField(default=dict, blank=True)  # contexts, user, request, sdk, ... (normalized)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "event_id"], name="uniq_transaction_event_id")]
        indexes = [
            models.Index(fields=["project", "timestamp"], name="perf_txn_project_ts"),
            models.Index(fields=["project", "name", "timestamp"], name="perf_txn_project_name_ts"),
            models.Index(fields=["project", "environment", "timestamp"], name="perf_txn_project_env_ts"),
            models.Index(fields=["trace_id"], name="perf_txn_trace"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.event_id})"


class Span(models.Model):
    """A span of a transaction, or a standalone span (`transaction` null, e.g. INP interactions)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, null=True, blank=True, related_name="spans")
    trace_id = models.CharField(max_length=32)
    span_id = models.CharField(max_length=16)
    parent_span_id = models.CharField(max_length=16, blank=True)
    op = models.CharField(max_length=64, blank=True)
    category = models.CharField(max_length=32, blank=True)
    description = models.TextField(blank=True)
    group_hash = models.CharField(max_length=16, blank=True)  # hash of op category + normalized description
    normalized = models.TextField(blank=True)  # literals stripped (db, http, cache spans only)
    status = models.CharField(max_length=32, blank=True)
    start_timestamp = models.DateTimeField()
    duration_ms = models.FloatField()
    data = models.JSONField(default=dict, blank=True)
    measurements = models.JSONField(null=True, blank=True)
    # Standalone spans: the segment (transaction root span) they belong to, to attach them when it arrives.
    segment_id = models.CharField(max_length=16, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["project", "category", "start_timestamp"], name="perf_span_project_cat_ts"),
            models.Index(fields=["project", "group_hash", "start_timestamp"], name="perf_span_project_group_ts"),
            models.Index(fields=["trace_id"], name="perf_span_standalone_trace", condition=Q(transaction__isnull=True)),
            models.Index(
                fields=["start_timestamp"], name="perf_span_standalone_ts", condition=Q(transaction__isnull=True)
            ),
        ]

    def __str__(self) -> str:
        return f"{self.op}: {self.description[:60]}"


class WebVitalSample(models.Model):
    """One measured vital (lcp, fcp, cls, inp, fid, ttfb, app start, ...) of one page load / interaction."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    page = models.CharField(max_length=200)  # transaction name (route or URL)
    name = models.CharField(max_length=32)
    value = models.FloatField()
    timestamp = models.DateTimeField()
    environment = models.CharField(max_length=64, blank=True)
    release = models.CharField(max_length=250, blank=True)
    trace_id = models.CharField(max_length=32, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["project", "name", "timestamp"], name="perf_vital_project_name_ts"),
            models.Index(fields=["timestamp"], name="perf_vital_ts"),
        ]

    def __str__(self) -> str:
        return f"{self.name}={self.value} {self.page}"


class PerfIssueStatus(models.TextChoices):
    UNRESOLVED = "unresolved", "Sin resolver"
    RESOLVED = "resolved", "Resuelto"
    IGNORED = "ignored", "Ignorado"


class PerformanceIssue(models.Model):
    """A detected performance problem (N+1 queries). Kept apart from error issues on purpose."""

    KIND_N_PLUS_ONE = "n_plus_one_db"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="performance_issues")
    kind = models.CharField(max_length=32, default=KIND_N_PLUS_ONE)
    fingerprint = models.CharField(max_length=40)
    transaction_name = models.CharField(max_length=200)
    title = models.CharField(max_length=300)
    status = models.CharField(max_length=12, choices=PerfIssueStatus.choices, default=PerfIssueStatus.UNRESOLVED)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    times_seen = models.PositiveBigIntegerField(default=1)
    resolved_at = models.DateTimeField(null=True, blank=True)
    last_trace_id = models.CharField(max_length=32, blank=True)
    last_event_id = models.CharField(max_length=32, blank=True)
    data = models.JSONField(default=dict, blank=True)  # op, query example, parent span, repeats, durationMs

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "fingerprint"], name="uniq_perf_issue_fingerprint")]
        indexes = [models.Index(fields=["project", "status", "last_seen"], name="perf_issue_project_status")]

    def __str__(self) -> str:
        return f"{self.kind}: {self.title[:60]}"


class PerformanceIssueSample(models.Model):
    """One occurrence of a performance issue (deleted with its transaction)."""

    issue = models.ForeignKey(PerformanceIssue, on_delete=models.CASCADE, related_name="samples")
    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name="+")
    repeats = models.PositiveIntegerField()
    duration_ms = models.FloatField()
    timestamp = models.DateTimeField()
    span_ids = models.JSONField(default=list, blank=True)

    class Meta:
        indexes = [models.Index(fields=["issue", "timestamp"], name="perf_issue_sample_ts")]

    def __str__(self) -> str:
        return f"{self.issue_id} x{self.repeats}"


class ErrorTraceLink(models.Model):
    """Index of error events by `contexts.trace.trace_id` (filled by an event-stored hook)."""

    event = models.OneToOneField(Event, on_delete=models.CASCADE, primary_key=True, related_name="+")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    trace_id = models.CharField(max_length=32)
    span_id = models.CharField(max_length=16, blank=True)

    class Meta:
        indexes = [models.Index(fields=["trace_id"], name="perf_error_link_trace")]

    def __str__(self) -> str:
        return f"{self.trace_id} -> {self.event_id}"


class TransactionTag(models.Model):
    """Explicit tags of a transaction (e.g. `store_id`), indexed to filter transactions and agent runs by tag.

    Only the tags the SDK sent are indexed (implicit ones such as environment/release have their own columns)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name="tag_rows")
    key = models.CharField(max_length=64)
    value = models.CharField(max_length=200)
    timestamp = models.DateTimeField()

    class Meta:
        indexes = [
            models.Index(fields=["project", "key", "value", "timestamp"], name="perf_tag_project_kv_ts"),
            models.Index(fields=["project", "timestamp"], name="perf_tag_project_ts"),
        ]

    def __str__(self) -> str:
        return f"{self.key}={self.value}"


class GenAiSpan(models.Model):
    """One gen_ai span (LLM call, agent invocation, tool execution) with its token counters (no content)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name="gen_ai_spans")
    trace_id = models.CharField(max_length=32)
    span_id = models.CharField(max_length=16)
    kind = models.CharField(max_length=16)  # llm | agent | tool | embedding | other
    operation = models.CharField(max_length=64, blank=True)
    op = models.CharField(max_length=64, blank=True)
    model = models.CharField(max_length=100, blank=True)
    agent_name = models.CharField(max_length=200, blank=True)
    tool_name = models.CharField(max_length=200, blank=True)
    within_agent = models.CharField(max_length=200, blank=True)
    within_tool = models.CharField(max_length=200, blank=True)
    input_tokens = models.PositiveBigIntegerField(default=0)
    output_tokens = models.PositiveBigIntegerField(default=0)
    cached_tokens = models.PositiveBigIntegerField(default=0)
    cache_write_tokens = models.PositiveBigIntegerField(default=0)
    reasoning_tokens = models.PositiveBigIntegerField(default=0)
    total_tokens = models.PositiveBigIntegerField(default=0)
    # False for spans whose usage is already counted by the LLM calls below them (see genai.py).
    counts_tokens = models.BooleanField(default=False)
    status = models.CharField(max_length=32, blank=True)
    is_failure = models.BooleanField(default=False)
    duration_ms = models.FloatField()
    timestamp = models.DateTimeField()  # span start
    environment = models.CharField(max_length=64, blank=True)
    release = models.CharField(max_length=250, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["project", "timestamp"], name="perf_genai_project_ts"),
            models.Index(fields=["project", "kind", "timestamp"], name="perf_genai_project_kind_ts"),
        ]

    def __str__(self) -> str:
        return f"{self.op} {self.model or self.tool_name}"


class AgentRun(models.Model):
    """A top-level `invoke_agent` span, or a transaction with gen_ai spans outside any agent span."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name="agent_runs")
    trace_id = models.CharField(max_length=32)
    span_id = models.CharField(max_length=16)
    kind = models.CharField(max_length=16)  # agent | transaction
    name = models.CharField(max_length=200)
    transaction_name = models.CharField(max_length=200)
    timestamp = models.DateTimeField()  # run start
    duration_ms = models.FloatField()
    status = models.CharField(max_length=32, blank=True)
    is_failure = models.BooleanField(default=False)
    error_count = models.PositiveIntegerField(default=0)  # linked error events on the run's spans
    llm_calls = models.PositiveIntegerField(default=0)
    tool_calls = models.PositiveIntegerField(default=0)
    input_tokens = models.PositiveBigIntegerField(default=0)
    output_tokens = models.PositiveBigIntegerField(default=0)
    cached_tokens = models.PositiveBigIntegerField(default=0)
    total_tokens = models.PositiveBigIntegerField(default=0)
    llm_models = models.JSONField(default=list, blank=True)
    tools = models.JSONField(default=list, blank=True)
    span_ids = models.JSONField(default=list, blank=True)  # spans of the run (error attribution)
    environment = models.CharField(max_length=64, blank=True)
    release = models.CharField(max_length=250, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["project", "timestamp"], name="perf_run_project_ts"),
            models.Index(fields=["trace_id"], name="perf_run_trace"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.trace_id})"


class ScoreSource(models.TextChoices):
    APP = "app", "Aplicación"  # sent by the customer's app (its end users' 👍/👎 or an evaluation score)
    TEAM = "team", "Equipo"  # a Warden member reviewing the run


class RunScore(models.Model):
    """A judgement about an AI run, tied to its trace (and optionally a span): never prompt or response content.

    `value` is 0..1 (👎 = 0, 👍 = 1). Rows are matched to runs by `trace_id` when read, so a score may arrive
    before its transaction. App scores are unique per (trace, span, name): a user changing their vote updates
    it. Team scores are unique per (trace, span, author). `comment` went through the privacy scrubbing."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    trace_id = models.CharField(max_length=32)
    span_id = models.CharField(max_length=16, blank=True)
    name = models.CharField(max_length=64)
    value = models.FloatField()
    comment = models.TextField(blank=True)
    source = models.CharField(max_length=8, choices=ScoreSource.choices)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    environment = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()

    class Meta:
        indexes = [
            models.Index(fields=["project", "trace_id"], name="perf_score_project_trace"),
            models.Index(fields=["project", "created_at"], name="perf_score_project_ts"),
        ]

    def __str__(self) -> str:
        return f"{self.name}={self.value} ({self.trace_id})"
