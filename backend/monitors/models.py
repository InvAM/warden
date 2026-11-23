"""Cron monitors (Sentry-compatible check-ins) and uptime monitors (HTTP checks)."""

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from orgs.models import Project

from .schedule import Schedule

# --- notification targets (shared by cron and uptime monitors) -------------------------------------


class AlertTargets(models.Model):
    """Who hears about incidents: org members (all or chosen ones) plus Slack / generic webhooks."""

    notify_all_members = models.BooleanField(default=False)
    notify_user_ids = models.JSONField(default=list, blank=True)
    slack_webhook_url = models.URLField(max_length=500, blank=True)
    webhook_url = models.URLField(max_length=500, blank=True)

    class Meta:
        abstract = True


# --- cron monitors -------------------------------------------------------------------------------


class ScheduleType(models.TextChoices):
    CRONTAB = "crontab", "Crontab"
    INTERVAL = "interval", "Intervalo"


class MonitorStatus(models.TextChoices):
    ACTIVE = "active", "Activo"
    PAUSED = "paused", "Pausado"


class Monitor(AlertTargets):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="cron_monitors")
    slug = models.SlugField(max_length=50)
    name = models.CharField(max_length=128)
    schedule_type = models.CharField(max_length=10, choices=ScheduleType.choices, default=ScheduleType.CRONTAB)
    crontab = models.CharField(max_length=100, blank=True)
    interval_value = models.PositiveIntegerField(null=True, blank=True)
    interval_unit = models.CharField(max_length=10, blank=True)
    timezone = models.CharField(max_length=64, default="UTC")
    checkin_margin = models.PositiveIntegerField(default=1, help_text="minutes")
    max_runtime = models.PositiveIntegerField(default=30, help_text="minutes")
    failure_issue_threshold = models.PositiveSmallIntegerField(default=1)
    recovery_threshold = models.PositiveSmallIntegerField(default=1)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    status = models.CharField(max_length=8, choices=MonitorStatus.choices, default=MonitorStatus.ACTIVE)
    muted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "slug"], name="uniq_cron_monitor_slug")]
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return f"{self.project} · {self.slug}"

    @property
    def schedule(self) -> Schedule:
        if self.schedule_type == ScheduleType.INTERVAL:
            return Schedule(
                "interval",
                interval_value=self.interval_value or 1,
                interval_unit=self.interval_unit or "hour",
                timezone=self.timezone or "UTC",
            )
        return Schedule("crontab", crontab=self.crontab or "* * * * *", timezone=self.timezone or "UTC")

    def apply_schedule(self, schedule: Schedule) -> None:
        self.schedule_type = schedule.type
        self.crontab = schedule.crontab if schedule.type == ScheduleType.CRONTAB else ""
        self.interval_value = schedule.interval_value if schedule.type == ScheduleType.INTERVAL else None
        self.interval_unit = schedule.interval_unit if schedule.type == ScheduleType.INTERVAL else ""
        self.timezone = schedule.timezone


class EnvironmentStatus(models.TextChoices):
    PENDING = "pending", "Esperando primer check-in"
    OK = "ok", "OK"
    ERROR = "error", "Error"
    MISSED = "missed", "Perdido"
    TIMEOUT = "timeout", "Timeout"


class MonitorEnvironment(models.Model):
    """State of a monitor in one environment (each environment checks in and fails independently)."""

    monitor = models.ForeignKey(Monitor, on_delete=models.CASCADE, related_name="environments")
    environment = models.CharField(max_length=64, default="production")
    status = models.CharField(max_length=8, choices=EnvironmentStatus.choices, default=EnvironmentStatus.PENDING)
    last_checkin = models.DateTimeField(null=True, blank=True)
    # Next expected check-in (null until the first check-in arrives, as in Sentry).
    next_checkin = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["monitor", "environment"], name="uniq_monitor_environment")]
        indexes = [models.Index(fields=["next_checkin"])]
        ordering = ["environment"]

    def __str__(self) -> str:
        return f"{self.monitor} [{self.environment}]"


class CheckInStatus(models.TextChoices):
    IN_PROGRESS = "in_progress", "En curso"
    OK = "ok", "OK"
    ERROR = "error", "Error"
    MISSED = "missed", "Perdido"
    TIMEOUT = "timeout", "Timeout"


FAILURE_STATUSES = (CheckInStatus.ERROR, CheckInStatus.MISSED, CheckInStatus.TIMEOUT)
TERMINAL_STATUSES = (CheckInStatus.OK, *FAILURE_STATUSES)


class CheckIn(models.Model):
    monitor = models.ForeignKey(Monitor, on_delete=models.CASCADE, related_name="checkins")
    monitor_environment = models.ForeignKey(MonitorEnvironment, on_delete=models.CASCADE, related_name="checkins")
    check_in_id = models.UUIDField(default=uuid.uuid4)
    status = models.CharField(max_length=12, choices=CheckInStatus.choices)
    duration = models.FloatField(null=True, blank=True, help_text="seconds")
    expected_time = models.DateTimeField(null=True, blank=True)
    trace_id = models.CharField(max_length=32, blank=True)
    release = models.CharField(max_length=250, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [
            models.Index(fields=["monitor_environment", "-created_at"]),
            models.Index(fields=["monitor", "-created_at"]),
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["check_in_id"]),
        ]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.monitor_environment} {self.status} @ {self.created_at:%Y-%m-%d %H:%M}"


class MonitorIncident(models.Model):
    monitor = models.ForeignKey(Monitor, on_delete=models.CASCADE, related_name="incidents")
    monitor_environment = models.ForeignKey(MonitorEnvironment, on_delete=models.CASCADE, related_name="incidents")
    started_at = models.DateTimeField()
    resolved_at = models.DateTimeField(null=True, blank=True)
    opening_checkin = models.ForeignKey(CheckIn, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    resolving_checkin = models.ForeignKey(CheckIn, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    failure_status = models.CharField(max_length=12, blank=True)

    class Meta:
        indexes = [models.Index(fields=["monitor_environment", "resolved_at"])]
        ordering = ["-started_at", "-id"]

    def __str__(self) -> str:
        return f"Incidente {self.monitor_environment} desde {self.started_at:%Y-%m-%d %H:%M}"


class PendingCheckIn(models.Model):
    """A check-in for a monitor that does not exist yet (e.g. `@sentry/node` sends the closing `error` of a fast
    job before the `in_progress` that carries `monitor_config`). Replayed when the monitor is created."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="pending_checkins")
    monitor_slug = models.SlugField(max_length=50)
    payload = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["project", "monitor_slug"]), models.Index(fields=["created_at"])]
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.project} · {self.monitor_slug} (pendiente)"


# --- uptime monitors -----------------------------------------------------------------------------

UPTIME_INTERVALS = (1, 5, 10, 30, 60)
UPTIME_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


class UptimeStatus(models.TextChoices):
    PENDING = "pending", "Pendiente"
    UP = "up", "Arriba"
    DOWN = "down", "Caído"


class UptimeMonitor(AlertTargets):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="uptime_monitors")
    name = models.CharField(max_length=128)
    url = models.URLField(max_length=2000)
    method = models.CharField(max_length=8, default="GET")
    headers = models.JSONField(default=dict, blank=True)
    body = models.TextField(blank=True)
    interval_minutes = models.PositiveSmallIntegerField(default=5)
    timeout_seconds = models.PositiveSmallIntegerField(default=10)
    # Comma list of codes, classes or ranges: "2xx", "200-299,301", "200,204".
    expected_status = models.CharField(max_length=100, default="2xx")
    response_contains = models.CharField(max_length=500, blank=True)
    follow_redirects = models.BooleanField(default=True)
    environment = models.CharField(max_length=64, blank=True)
    active = models.BooleanField(default=True)
    failure_threshold = models.PositiveSmallIntegerField(default=1)
    recovery_threshold = models.PositiveSmallIntegerField(default=1)
    ssl_warning_days = models.PositiveSmallIntegerField(default=14)

    status = models.CharField(max_length=8, choices=UptimeStatus.choices, default=UptimeStatus.PENDING)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    next_check_at = models.DateTimeField(default=timezone.now)
    ssl_expires_at = models.DateTimeField(null=True, blank=True)
    ssl_notified_for = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["active", "next_check_at"])]
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return f"{self.project} · {self.name}"


class UptimeCheck(models.Model):
    monitor = models.ForeignKey(UptimeMonitor, on_delete=models.CASCADE, related_name="checks")
    status = models.CharField(max_length=8, choices=[("up", "Arriba"), ("down", "Caído")])
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    response_time_ms = models.PositiveIntegerField(null=True, blank=True)
    error = models.CharField(max_length=500, blank=True)
    final_url = models.URLField(max_length=2000, blank=True)
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["monitor", "-checked_at"]), models.Index(fields=["checked_at"])]
        ordering = ["-checked_at", "-id"]

    def __str__(self) -> str:
        return f"{self.monitor} {self.status} @ {self.checked_at:%Y-%m-%d %H:%M}"


class UptimeIncident(models.Model):
    monitor = models.ForeignKey(UptimeMonitor, on_delete=models.CASCADE, related_name="incidents")
    started_at = models.DateTimeField()
    resolved_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=500, blank=True)
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["monitor", "resolved_at"])]
        ordering = ["-started_at", "-id"]

    def __str__(self) -> str:
        return f"Caída de {self.monitor} desde {self.started_at:%Y-%m-%d %H:%M}"

    @property
    def downtime_seconds(self) -> int:
        end = self.resolved_at or timezone.now()
        return max(0, int((end - self.started_at).total_seconds()))


# --- notification outbox -------------------------------------------------------------------------


class MonitorNotificationKind(models.TextChoices):
    CRON_FAILURE = "cron_failure", "Cron fallando"
    CRON_RECOVERY = "cron_recovery", "Cron recuperado"
    UPTIME_DOWN = "uptime_down", "Uptime caído"
    UPTIME_UP = "uptime_up", "Uptime recuperado"
    SSL_EXPIRY = "ssl_expiry", "Certificado por vencer"
    TEST = "test", "Prueba"


class DeliveryStatus(models.TextChoices):
    PENDING = "pending", "Pendiente"
    SENT = "sent", "Enviada"
    FAILED = "failed", "Fallida"


class MonitorNotification(models.Model):
    """Outbox row for monitor incidents, delivered by the `monitors.notifications` periodic job."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="monitor_notifications")
    monitor = models.ForeignKey(Monitor, null=True, blank=True, on_delete=models.CASCADE, related_name="notifications")
    uptime_monitor = models.ForeignKey(
        UptimeMonitor, null=True, blank=True, on_delete=models.CASCADE, related_name="notifications"
    )
    kind = models.CharField(max_length=16, choices=MonitorNotificationKind.choices)
    # Snapshot of what happened (headline, details, url), taken when the incident changed.
    message = models.JSONField(default=dict)
    status = models.CharField(max_length=8, choices=DeliveryStatus.choices, default=DeliveryStatus.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    delivered_channels = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "next_attempt_at"])]
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.kind} #{self.pk} ({self.status})"
