from django.conf import settings
from django.db import models
from django.utils import timezone

from orgs.models import Organization, Project

LEVELS = ["fatal", "error", "warning", "info", "debug"]


def base36(number: int) -> str:
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if number <= 0:
        return "0"
    out = ""
    while number:
        number, rem = divmod(number, 36)
        out = alphabet[rem] + out
    return out


class IssueStatus(models.TextChoices):
    UNRESOLVED = "unresolved", "Sin resolver"
    RESOLVED = "resolved", "Resuelto"
    IGNORED = "ignored", "Ignorado"


class Issue(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="issues")
    short_id = models.PositiveIntegerField()
    fingerprint = models.CharField(max_length=40)
    title = models.CharField(max_length=200)
    culprit = models.CharField(max_length=200, blank=True)
    level = models.CharField(max_length=10, default="error")
    platform = models.CharField(max_length=32, default="other")
    status = models.CharField(max_length=12, choices=IssueStatus.choices, default=IssueStatus.UNRESOLVED)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    times_seen = models.PositiveBigIntegerField(default=1)
    first_release = models.CharField(max_length=250, blank=True)
    last_release = models.CharField(max_length=250, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    # Issue workflow (docs/features/issues-workflow.md).
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_issues"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "fingerprint"], name="uniq_issue_fingerprint"),
            models.UniqueConstraint(fields=["project", "short_id"], name="uniq_issue_short_id"),
        ]
        indexes = [
            models.Index(fields=["project", "status", "last_seen"]),
            models.Index(fields=["project", "last_seen"]),
            models.Index(fields=["project", "first_seen"]),
        ]

    def __str__(self) -> str:
        return f"{self.short_id_display}: {self.title}"

    @property
    def short_id_display(self) -> str:
        return f"{self.project.short_prefix}-{base36(self.short_id)}"


class Event(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="events")
    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="events")
    event_id = models.CharField(max_length=32)
    timestamp = models.DateTimeField()
    received_at = models.DateTimeField(auto_now_add=True)
    level = models.CharField(max_length=10, default="error")
    platform = models.CharField(max_length=32, default="other")
    environment = models.CharField(max_length=64, blank=True)
    release = models.CharField(max_length=250, blank=True)
    title = models.CharField(max_length=200)
    message = models.TextField(blank=True)
    user_key = models.CharField(max_length=200, blank=True)
    tags = models.JSONField(default=list, blank=True)
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "event_id"], name="uniq_event_id")]
        indexes = [
            models.Index(fields=["issue", "timestamp"]),
            models.Index(fields=["project", "timestamp"]),
            models.Index(fields=["project", "environment"]),
            models.Index(fields=["project", "release"]),
        ]

    def __str__(self) -> str:
        return self.event_id


# --- Issue workflow ---------------------------------------------------------------------------


class GroupHash(models.Model):
    """Extra grouping hashes of an issue (fingerprints of issues merged into it).

    An issue's own `fingerprint` is its primary hash; every other hash whose events belong to the issue has a row
    here, so ingestion routes future events with that hash to the issue.
    """

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="group_hashes")
    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="hashes")
    hash = models.CharField(max_length=40)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "hash"], name="uniq_group_hash")]

    def __str__(self) -> str:
        return f"{self.hash} -> {self.issue_id}"


class ActivityKind(models.TextChoices):
    FIRST_SEEN = "first_seen", "Primer evento"
    REGRESSION = "regression", "Regresión"
    SET_RESOLVED = "set_resolved", "Resuelto"
    SET_UNRESOLVED = "set_unresolved", "Reabierto"
    SET_IGNORED = "set_ignored", "Ignorado"
    ASSIGNED = "assigned", "Asignado"
    UNASSIGNED = "unassigned", "Desasignado"
    NOTE = "note", "Comentario"
    MERGE = "merge", "Fusión"
    UNMERGE = "unmerge", "Separación"
    UNMERGE_FROM = "unmerge_from", "Creado por separación"


class Activity(models.Model):
    """Timeline entry of an issue. Comments are activities of kind `note` (`data["text"]`)."""

    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="activities")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    kind = models.CharField(max_length=20, choices=ActivityKind.choices)
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name_plural = "activities"
        indexes = [models.Index(fields=["issue", "created_at"])]

    def __str__(self) -> str:
        return f"{self.kind} @ {self.issue_id}"


class IssueBookmark(models.Model):
    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="bookmarks")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="issue_bookmarks")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["issue", "user"], name="uniq_issue_bookmark")]

    def __str__(self) -> str:
        return f"{self.user_id} ★ {self.issue_id}"


class SubscriptionReason(models.TextChoices):
    MANUAL = "manual", "Manual"
    ASSIGNED = "assigned", "Asignado"
    COMMENTED = "commented", "Comentó"


class IssueSubscription(models.Model):
    """Who gets workflow emails about an issue. `active=False` remembers an explicit unsubscribe."""

    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="subscriptions")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="issue_subscriptions")
    active = models.BooleanField(default=True)
    reason = models.CharField(max_length=12, choices=SubscriptionReason.choices, default=SubscriptionReason.MANUAL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["issue", "user"], name="uniq_issue_subscription")]

    def __str__(self) -> str:
        return f"{self.user_id} -> {self.issue_id} ({'on' if self.active else 'off'})"


class SearchVisibility(models.TextChoices):
    OWNER = "owner", "Privada"
    ORGANIZATION = "organization", "Organización"


class SavedSearch(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="saved_searches")
    # None = available in every project of the organization.
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.CASCADE, related_name="saved_searches")
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="saved_searches"
    )
    visibility = models.CharField(max_length=12, choices=SearchVisibility.choices, default=SearchVisibility.OWNER)
    name = models.CharField(max_length=100)
    query = models.CharField(max_length=1000, blank=True)
    sort = models.CharField(max_length=20, default="lastSeen")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name


class PinnedSearch(models.Model):
    """A user's default issue search for a project (applied when the list opens without a query)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="pinned_searches")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="pinned_searches")
    query = models.CharField(max_length=1000, blank=True)
    sort = models.CharField(max_length=20, default="lastSeen")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "project"], name="uniq_pinned_search")]

    def __str__(self) -> str:
        return self.query


class RecentSearch(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="recent_searches")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="recent_searches")
    query = models.CharField(max_length=1000)
    last_used = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "project", "query"], name="uniq_recent_search")]
        indexes = [models.Index(fields=["user", "project", "last_used"])]

    def __str__(self) -> str:
        return self.query


class MailStatus(models.TextChoices):
    PENDING = "pending", "Pendiente"
    SENT = "sent", "Enviado"
    FAILED = "failed", "Fallido"


class IssueMail(models.Model):
    """Outbox of workflow emails (assignment, comments, regressions of subscribed issues).

    Web actions try to deliver right after commit; whatever is still pending is retried by the worker.
    """

    issue = models.ForeignKey(Issue, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=20)
    to = models.JSONField(default=list)
    subject = models.CharField(max_length=250)
    text = models.TextField()
    html = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=MailStatus.choices, default=MailStatus.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "created_at"])]

    def __str__(self) -> str:
        return f"{self.kind} -> {', '.join(self.to)} ({self.status})"
