"""Server metrics sent by warden-agent: hosts (per organization), the projects each one runs, metric series and
their per-minute / hourly points, plus alert rules, incidents and the notification outbox.

Series are narrow on purpose (one row per metric + target and minute): the same tables hold host metrics (CPU,
memory, each mount, disk and network interface) and project metrics (each systemd unit, vhost, folder, database).
A point keeps `n` samples merged into the minute (or hour): `sum`, `min`, `max` and `last`; the average of a gauge
is `sum / n`, the total of a counter (requests per minute) is `sum` (see `catalog.py`).
"""

from django.db import models
from django.db.models import Q
from django.utils import timezone

from orgs.models import Organization, Project


class Host(models.Model):
    """A server running warden-agent, identified by its name within the organization."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="server_hosts")
    name = models.CharField(max_length=100)
    hostname = models.CharField(max_length=200, blank=True)
    os = models.CharField(max_length=200, blank=True)
    kernel = models.CharField(max_length=200, blank=True)
    agent_version = models.CharField(max_length=32, blank=True)
    cpu_count = models.PositiveSmallIntegerField(null=True, blank=True)
    mem_total = models.BigIntegerField(null=True, blank=True)
    boot_time = models.DateTimeField(null=True, blank=True)
    labels = models.JSONField(default=dict, blank=True)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    # Latest host sample (CPU, memory, mounts, disks, network...), for lists and cards without querying points.
    current = models.JSONField(default=dict, blank=True)
    current_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "name"], name="uniq_server_host_name")]
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.organization_id} {self.name}"


class HostProject(models.Model):
    """A project that sends metrics from a host; `current` holds its latest units, folders, databases and vhosts."""

    host = models.ForeignKey(Host, on_delete=models.CASCADE, related_name="projects")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="server_hosts")
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    current = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["host", "project"], name="uniq_server_host_project")]

    def __str__(self) -> str:
        return f"{self.host_id} {self.project_id}"


class Series(models.Model):
    """One metric of a host (project null) or of a project on a host; `target` = mount, device, unit, vhost..."""

    host = models.ForeignKey(Host, on_delete=models.CASCADE, related_name="series")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, null=True, blank=True, related_name="server_series")
    metric = models.CharField(max_length=48)
    target = models.CharField(max_length=200, blank=True, default="")
    last_seen = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["host", "metric", "target"], condition=Q(project__isnull=True), name="uniq_server_host_series"
            ),
            models.UniqueConstraint(
                fields=["host", "project", "metric", "target"],
                condition=Q(project__isnull=False),
                name="uniq_server_project_series",
            ),
        ]
        indexes = [models.Index(fields=["project", "metric"], name="servers_series_project")]

    def __str__(self) -> str:
        return f"{self.host_id} {self.project_id or '-'} {self.metric} {self.target}"


class MinutePoint(models.Model):
    series = models.ForeignKey(Series, on_delete=models.CASCADE, related_name="minutes", db_index=False)
    ts = models.DateTimeField()
    n = models.PositiveIntegerField(default=0)
    sum = models.FloatField(default=0)
    min = models.FloatField(default=0)
    max = models.FloatField(default=0)
    last = models.FloatField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["series", "ts"], name="uniq_server_minute")]
        indexes = [models.Index(fields=["ts"], name="servers_minute_ts")]

    def __str__(self) -> str:
        return f"{self.series_id} {self.ts:%Y-%m-%d %H:%M}"


class HourPoint(models.Model):
    series = models.ForeignKey(Series, on_delete=models.CASCADE, related_name="hours", db_index=False)
    ts = models.DateTimeField()
    n = models.PositiveIntegerField(default=0)
    sum = models.FloatField(default=0)
    min = models.FloatField(default=0)
    max = models.FloatField(default=0)
    last = models.FloatField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["series", "ts"], name="uniq_server_hour")]
        indexes = [models.Index(fields=["ts"], name="servers_hour_ts")]

    def __str__(self) -> str:
        return f"{self.series_id} {self.ts:%Y-%m-%d %H:00}"


class DirtyHour(models.Model):
    """Hours that received late minute points (an agent spool replayed after an outage): rolled up again."""

    ts = models.DateTimeField(unique=True)

    def __str__(self) -> str:
        return f"{self.ts:%Y-%m-%d %H:00}"


class ServerSettings(models.Model):
    """Per-organization overrides of `servers.conf` (null = default)."""

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="server_settings")
    minute_retention_days = models.PositiveIntegerField(null=True, blank=True)
    hour_retention_days = models.PositiveIntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "configuración de servidores"
        verbose_name_plural = "configuración de servidores"

    def __str__(self) -> str:
        return f"Servidores de {self.organization_id}"


class MetricRateWindow(models.Model):
    """Metrics requests of a project in the current minute (rate limit)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+")
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "window_start"], name="uniq_server_rate_window")]

    def __str__(self) -> str:
        return f"{self.project_id} {self.window_start:%H:%M} {self.count}"


class RuleKind(models.TextChoices):
    CPU = "cpu", "CPU alta"
    MEMORY = "memory", "Memoria alta"
    DISK = "disk", "Disco casi lleno"
    UNIT_DOWN = "unit_down", "Servicio caído"
    UNIT_RESTART = "unit_restart", "Servicio reiniciado"
    SILENT = "silent", "Servidor sin datos"
    HTTP_5XX = "http_5xx", "Errores 5xx"


class Severity(models.TextChoices):
    WARNING = "warning", "Advertencia"
    CRITICAL = "critical", "Crítico"


class ServerAlertRule(models.Model):
    """One alert of the organization's servers (one row per kind, created with defaults on first use).

    `threshold` / `warning_threshold`: percent (cpu, memory, disk, 5xx rate) or minutes (silent).
    `minutes`: how long the condition must hold (cpu, memory), the window of the 5xx rate, or the minimum time between
    two restart notices of the same service. `actions`: like alert rules (`alerts.schema`), plus email to `admins`."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="server_alert_rules")
    kind = models.CharField(max_length=16, choices=RuleKind.choices)
    enabled = models.BooleanField(default=True)
    threshold = models.FloatField(default=0)
    warning_threshold = models.FloatField(null=True, blank=True)
    minutes = models.PositiveSmallIntegerField(default=5)
    min_requests = models.PositiveIntegerField(default=0)
    actions = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "kind"], name="uniq_server_rule_kind")]

    def __str__(self) -> str:
        return f"{self.organization_id} {self.kind}"


class ServerIncident(models.Model):
    """A rule firing for a host (and project / target: unit, mount, vhost) until it is resolved."""

    rule = models.ForeignKey(ServerAlertRule, on_delete=models.CASCADE, related_name="incidents")
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="server_incidents")
    host = models.ForeignKey(Host, on_delete=models.CASCADE, related_name="incidents")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    target = models.CharField(max_length=200, blank=True, default="")
    severity = models.CharField(max_length=8, choices=Severity.choices)
    started_at = models.DateTimeField()
    resolved_at = models.DateTimeField(null=True, blank=True)
    threshold = models.FloatField(null=True, blank=True)
    last_value = models.FloatField(null=True, blank=True)
    peak_value = models.FloatField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["organization", "resolved_at"], name="servers_incident_open")]
        ordering = ["-started_at", "-id"]

    def __str__(self) -> str:
        return f"{self.rule_id} {self.host_id} {self.target} {self.severity}"


class DeliveryStatus(models.TextChoices):
    PENDING = "pending", "Pendiente"
    SENT = "sent", "Enviada"
    FAILED = "failed", "Fallida"


class ServerNotification(models.Model):
    """Outbox of server alerts, delivered by the `warden_worker` with the alert senders (email, Slack, ...)."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="server_notifications")
    rule = models.ForeignKey(ServerAlertRule, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    incident = models.ForeignKey(ServerIncident, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=12)  # opened | escalated | resolved | restart | test
    # Restart notices of the same service are throttled by this key.
    dedupe_key = models.CharField(max_length=300, blank=True, default="")
    message = models.JSONField(default=dict, blank=True)
    actions = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=8, choices=DeliveryStatus.choices, default=DeliveryStatus.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    delivered_channels = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="servers_notif_due"),
            models.Index(fields=["dedupe_key", "created_at"], name="servers_notif_dedupe"),
        ]
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.kind} #{self.pk} ({self.status})"
