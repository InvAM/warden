from django.conf import settings
from django.db import models
from django.utils import timezone

from issues.models import Issue
from orgs.models import Project


class NotificationKind(models.TextChoices):
    # Legacy kinds (per-project AlertSettings, before alert rules existed).
    NEW_ISSUE = "new_issue", "Nuevo issue"
    REGRESSION = "regression", "Regresión"
    TEST = "test", "Prueba"
    ISSUE_ALERT = "issue_alert", "Regla de issue"
    METRIC_ALERT = "metric_alert", "Alerta de métrica"


class NotificationStatus(models.TextChoices):
    PENDING = "pending", "Pendiente"
    SENT = "sent", "Enviada"
    FAILED = "failed", "Fallida"


class MatchMode(models.TextChoices):
    ALL = "all", "Todas"
    ANY = "any", "Cualquiera"


class AlertRule(models.Model):
    """Issue alert rule: when an event is stored, `conditions` (all/any) and `filters` decide whether
    the rule fires for the event's issue; `actions` are then queued in the Notification outbox.

    The JSON shapes of `conditions`, `filters` and `actions` are validated by `alerts.schema`."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="alert_rules")
    name = models.CharField(max_length=200)
    enabled = models.BooleanField(default=True)
    match = models.CharField(max_length=3, choices=MatchMode.choices, default=MatchMode.ANY)
    filter_match = models.CharField(max_length=3, choices=MatchMode.choices, default=MatchMode.ALL)
    conditions = models.JSONField(default=list, blank=True)
    filters = models.JSONField(default=list, blank=True)
    actions = models.JSONField(default=list, blank=True)
    # Action interval: do not fire again for the same issue within this many minutes.
    frequency = models.PositiveIntegerField(default=30)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_fired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name", "id"]
        indexes = [models.Index(fields=["project", "enabled"])]

    def __str__(self) -> str:
        return f"{self.project} · {self.name}"


class RuleFireHistory(models.Model):
    rule = models.ForeignKey(AlertRule, on_delete=models.CASCADE, related_name="fires")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="rule_fires")
    issue = models.ForeignKey(Issue, null=True, blank=True, on_delete=models.CASCADE, related_name="rule_fires")
    event_id = models.CharField(max_length=32, blank=True)
    fired_at = models.DateTimeField(default=timezone.now)
    # Conditions that matched (their `type`), e.g. ["first_seen"].
    reasons = models.JSONField(default=list, blank=True)
    notification = models.ForeignKey("Notification", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-fired_at", "-id"]
        indexes = [
            models.Index(fields=["rule", "issue", "fired_at"]),
            models.Index(fields=["project", "fired_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.rule_id} @ {self.fired_at:%Y-%m-%d %H:%M}"


class MetricAggregate(models.TextChoices):
    COUNT = "count", "count()"
    UNIQUE_USERS = "count_unique_users", "count_unique(users)"
    # AI agents (computed by `performance.alerting`).
    AI_FAILED_RUNS = "ai_failed_runs", "Ejecuciones de IA fallidas"
    AI_FAILURE_RATE = "ai_failure_rate", "% de ejecuciones de IA fallidas"
    AI_TOKENS = "ai_tokens", "Tokens de IA"
    AI_P95_DURATION = "ai_p95_duration", "Duración p95 de las ejecuciones de IA"
    AI_NEGATIVE_SCORES = "ai_negative_scores", "Opiniones negativas de IA"


AI_AGGREGATES = frozenset(
    {
        MetricAggregate.AI_FAILED_RUNS,
        MetricAggregate.AI_FAILURE_RATE,
        MetricAggregate.AI_TOKENS,
        MetricAggregate.AI_P95_DURATION,
        MetricAggregate.AI_NEGATIVE_SCORES,
    }
)


class ThresholdType(models.TextChoices):
    ABOVE = "above", "Por encima"
    BELOW = "below", "Por debajo"


class MetricStatus(models.TextChoices):
    OK = "ok", "Normal"
    WARNING = "warning", "Advertencia"
    CRITICAL = "critical", "Crítico"


class MetricAlert(models.Model):
    """Project-level metric alert, evaluated every minute by the worker (`alerts.metric`)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="metric_alerts")
    name = models.CharField(max_length=200)
    enabled = models.BooleanField(default=True)
    aggregate = models.CharField(max_length=20, choices=MetricAggregate.choices, default=MetricAggregate.COUNT)
    # Optional query filter.
    environment = models.CharField(max_length=64, blank=True)
    level = models.CharField(max_length=10, blank=True)
    unresolved_only = models.BooleanField(default=False)
    # AI aggregates only: name of the agent (run) to watch; blank = every run of the project.
    agent = models.CharField(max_length=200, blank=True)
    time_window = models.PositiveIntegerField(default=5)  # minutes: 1, 5, 15, 60, 1440
    threshold_type = models.CharField(max_length=5, choices=ThresholdType.choices, default=ThresholdType.ABOVE)
    critical_threshold = models.FloatField()
    warning_threshold = models.FloatField(null=True, blank=True)
    resolve_threshold = models.FloatField(null=True, blank=True)
    actions = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=8, choices=MetricStatus.choices, default=MetricStatus.OK)
    last_value = models.FloatField(null=True, blank=True)
    last_evaluated_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return f"{self.project} · {self.name}"


class MetricAlertSample(models.Model):
    """Value seen by each evaluation (feeds the chart). Old samples are deleted by `alerts.retention`."""

    alert = models.ForeignKey(MetricAlert, on_delete=models.CASCADE, related_name="samples")
    at = models.DateTimeField()
    value = models.FloatField()

    class Meta:
        ordering = ["at"]
        indexes = [models.Index(fields=["alert", "at"])]

    def __str__(self) -> str:
        return f"{self.alert_id} @ {self.at:%Y-%m-%d %H:%M} = {self.value}"


class MetricIncident(models.Model):
    alert = models.ForeignKey(MetricAlert, on_delete=models.CASCADE, related_name="incidents")
    # Current severity while open; the last one before resolving afterwards.
    severity = models.CharField(max_length=8, choices=MetricStatus.choices)
    started_at = models.DateTimeField()
    resolved_at = models.DateTimeField(null=True, blank=True)
    peak_value = models.FloatField(default=0)

    class Meta:
        ordering = ["-started_at", "-id"]
        indexes = [models.Index(fields=["alert", "resolved_at"])]

    def __str__(self) -> str:
        return f"{self.alert} · {self.severity} desde {self.started_at:%Y-%m-%d %H:%M}"

    @property
    def is_open(self) -> bool:
        return self.resolved_at is None


class IncidentActivityKind(models.TextChoices):
    WARNING = "warning", "Advertencia"
    CRITICAL = "critical", "Crítico"
    RESOLVED = "resolved", "Resuelto"


class MetricIncidentActivity(models.Model):
    incident = models.ForeignKey(MetricIncident, on_delete=models.CASCADE, related_name="activities")
    kind = models.CharField(max_length=8, choices=IncidentActivityKind.choices)
    value = models.FloatField()
    at = models.DateTimeField()

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"{self.incident_id} · {self.kind} @ {self.at:%Y-%m-%d %H:%M}"


class Notification(models.Model):
    """Outbox row, delivered by the `warden_worker` command."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="notifications")
    issue = models.ForeignKey(Issue, null=True, blank=True, on_delete=models.CASCADE, related_name="notifications")
    kind = models.CharField(max_length=12, choices=NotificationKind.choices)
    status = models.CharField(max_length=8, choices=NotificationStatus.choices, default=NotificationStatus.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    # Worker bookkeeping (not part of the public API): retry schedule and channels already
    # delivered, so a retry never re-sends a channel that succeeded.
    next_attempt_at = models.DateTimeField(default=timezone.now)
    delivered_channels = models.JSONField(default=list, blank=True)
    # Source of the notification and a snapshot of the actions to deliver (taken when it was queued,
    # so editing or deleting the rule later does not change what is sent).
    rule = models.ForeignKey(AlertRule, null=True, blank=True, on_delete=models.SET_NULL, related_name="notifications")
    metric_alert = models.ForeignKey(
        MetricAlert, null=True, blank=True, on_delete=models.SET_NULL, related_name="notifications"
    )
    incident = models.ForeignKey(
        MetricIncident, null=True, blank=True, on_delete=models.SET_NULL, related_name="notifications"
    )
    actions = models.JSONField(default=list, blank=True)
    # Extra context for the message (matched conditions, metric values, rule name, ...).
    payload = models.JSONField(default=dict, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "next_attempt_at"])]
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.kind} #{self.pk} ({self.status})"
