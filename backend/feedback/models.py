from django.db import models
from django.utils import timezone

from issues.models import Issue
from orgs.models import Project

# Size limits (characters) applied to every ingestion path.
MAX_NAME = 128
MAX_EMAIL = 254
MAX_MESSAGE = 4096
MAX_URL = 1000
MAX_USER_AGENT = 500


class FeedbackSource(models.TextChoices):
    WIDGET = "widget", "Widget de feedback"
    USER_REPORT = "user_report", "User report (SDK)"
    CRASH_REPORT = "crash_report", "Diálogo de error"
    API = "api", "API"


class FeedbackStatus(models.TextChoices):
    UNRESOLVED = "unresolved", "Sin resolver"
    RESOLVED = "resolved", "Resuelto"
    ARCHIVED = "archived", "Archivado"


class UserFeedback(models.Model):
    """Feedback sent by an end user, optionally attached to an error event (and through it, an issue)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="user_feedback")
    # Identity of the feedback itself (the feedback event id for the widget; random for user reports).
    feedback_id = models.CharField(max_length=32)
    # Error event the feedback is about (may arrive before or after the feedback, or never).
    event_id = models.CharField(max_length=32, blank=True)
    issue = models.ForeignKey(Issue, null=True, blank=True, on_delete=models.SET_NULL, related_name="user_feedback")
    source = models.CharField(max_length=16, choices=FeedbackSource.choices)
    status = models.CharField(max_length=12, choices=FeedbackStatus.choices, default=FeedbackStatus.UNRESOLVED)
    name = models.CharField(max_length=MAX_NAME, blank=True)
    email = models.CharField(max_length=MAX_EMAIL, blank=True)
    message = models.TextField()
    url = models.CharField(max_length=MAX_URL, blank=True)
    environment = models.CharField(max_length=64, blank=True)
    release = models.CharField(max_length=250, blank=True)
    user_agent = models.CharField(max_length=MAX_USER_AGENT, blank=True)
    replay_id = models.CharField(max_length=32, blank=True)
    # Small extra context (user, tags, sdk) kept for display.
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "feedback de usuario"
        verbose_name_plural = "feedback de usuarios"
        constraints = [models.UniqueConstraint(fields=["project", "feedback_id"], name="uniq_feedback_id")]
        indexes = [
            models.Index(fields=["project", "status", "created_at"]),
            models.Index(fields=["project", "event_id"]),
            models.Index(fields=["issue", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.project} · {self.email or self.name or 'anónimo'} · {self.message[:40]}"


class FeedbackRateWindow(models.Model):
    """Feedback accepted per scope (`ip:<addr>` / `key:<public_key>`) in one wall-clock minute."""

    scope = models.CharField(max_length=80)
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "window_start"], name="uniq_feedback_rate_window")]
        indexes = [models.Index(fields=["window_start"])]

    def __str__(self) -> str:
        return f"{self.scope} · {self.window_start:%H:%M} · {self.count}"
