from django.conf import settings
from django.db import models
from django.utils import timezone

from orgs.models import Project

# Keys whose values are replaced whole wherever they appear (LLM prompts and completions by default).
DEFAULT_DENYLIST = [
    "prompt",
    "prompts",
    "messages",
    "completion",
    "gen_ai.request.messages",
    "gen_ai.response.text",
    "gen_ai.prompt",
    "gen_ai.completion",
    "input",
    "output",
]


def default_denylist() -> list[str]:
    return list(DEFAULT_DENYLIST)


class PrivacySettings(models.Model):
    """Per-project server-side scrubbing and retention. Projects without a row use the field defaults."""

    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="privacy_settings")
    scrub_emails = models.BooleanField(default=True)
    scrub_cards = models.BooleanField(default=True)
    scrub_phones = models.BooleanField(default=True)
    scrub_ruc = models.BooleanField(default=True)
    # 8-digit numbers: off by default (order ids, dates like 20261019...).
    scrub_dni = models.BooleanField(default=False)
    scrub_ip_addresses = models.BooleanField(default=True)
    # user.email / username / name / geo (user.id is kept).
    scrub_user_fields = models.BooleanField(default=True)
    scrub_denylist = models.BooleanField(default=True)
    denylist = models.JSONField(default=default_denylist, blank=True)
    # [{"id", "name", "pattern", "replacement", "enabled"}], validated by privacy.rules.validate_custom_rules.
    custom_rules = models.JSONField(default=list, blank=True)
    # None = the global EVENT_RETENTION_DAYS; never longer than it.
    retention_days = models.PositiveSmallIntegerField(null=True, blank=True)
    # Bumped on every save: the compiled-rules cache of every worker is keyed by it.
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "configuración de privacidad"
        verbose_name_plural = "configuración de privacidad"

    def __str__(self) -> str:
        return f"Privacidad de {self.project}"


class ScrubStat(models.Model):
    """Values replaced by each rule, per project and UTC day (`rule` = built-in id or `custom:<id>`)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="scrub_stats")
    date = models.DateField()
    rule = models.CharField(max_length=40)
    count = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "date", "rule"], name="uniq_scrub_stat")]
        indexes = [models.Index(fields=["date"])]

    def __str__(self) -> str:
        return f"{self.project} · {self.date} · {self.rule}: {self.count}"


class PurgeStatus(models.TextChoices):
    PENDING = "pending", "Pendiente"
    RUNNING = "running", "En curso"
    DONE = "done", "Completada"
    FAILED = "failed", "Fallida"


class PurgeJob(models.Model):
    """Deletion of a project's data in a date range, processed by the worker in batches."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="purge_jobs")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    date_from = models.DateTimeField()
    date_to = models.DateTimeField()
    environment = models.CharField(max_length=64, blank=True)
    # Registered data kinds (warden.retention); empty = all of them.
    kinds = models.JSONField(default=list, blank=True)
    # "Erase a user": only events whose user.id is this value. Masked once the job finishes.
    user_id = models.CharField(max_length=200, blank=True)
    erase_user = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=PurgeStatus.choices, default=PurgeStatus.PENDING)
    # {kind: rows deleted}, plus "issues" (issues left without events).
    counts = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "created_at"]), models.Index(fields=["project", "created_at"])]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Purga {self.pk} de {self.project} ({self.status})"
