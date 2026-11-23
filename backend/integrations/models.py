import secrets
import uuid

from django.conf import settings
from django.db import models

from issues.models import Issue
from orgs.models import Organization, Project

from . import crypto


class Provider(models.TextChoices):
    GITHUB = "github", "GitHub"
    JIRA = "jira", "Jira"


class Integration(models.Model):
    """A connection of an organization to an external service. One per provider and organization.

    `config` holds non-secret settings (GitHub: login, auth type; Jira: site URL, email). Secrets are kept
    encrypted in `secret_encrypted` / `webhook_secret_encrypted` and never leave the server."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="integrations")
    provider = models.CharField(max_length=16, choices=Provider.choices)
    name = models.CharField(max_length=200)
    config = models.JSONField(default=dict, blank=True)
    secret_encrypted = models.TextField(blank=True)
    # Public id used in the webhook URL (the numeric pk is not exposed to GitHub).
    webhook_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    webhook_secret_encrypted = models.TextField(blank=True)
    status = models.CharField(max_length=16, default="active")  # active | error
    last_error = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "provider"], name="uniq_integration_provider")]

    def __str__(self) -> str:
        return f"{self.organization.slug} · {self.provider} · {self.name}"

    @property
    def secret(self) -> str:
        return crypto.decrypt(self.secret_encrypted)

    @secret.setter
    def secret(self, value: str) -> None:
        self.secret_encrypted = crypto.encrypt(value)

    @property
    def webhook_secret(self) -> str:
        return crypto.decrypt(self.webhook_secret_encrypted)

    @webhook_secret.setter
    def webhook_secret(self, value: str) -> None:
        self.webhook_secret_encrypted = crypto.encrypt(value)

    def new_webhook_secret(self) -> str:
        value = secrets.token_hex(24)
        self.webhook_secret = value
        return value


class Repository(models.Model):
    """A repository of a connected provider, added to the organization."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="repositories")
    integration = models.ForeignKey(Integration, on_delete=models.CASCADE, related_name="repositories")
    provider = models.CharField(max_length=16, choices=Provider.choices, default=Provider.GITHUB)
    full_name = models.CharField(max_length=200)  # owner/name
    external_id = models.CharField(max_length=64, blank=True)
    url = models.CharField(max_length=500)
    default_branch = models.CharField(max_length=200, default="main")
    private = models.BooleanField(default=False)
    projects = models.ManyToManyField(Project, blank=True, related_name="repositories")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "repositories"
        ordering = ["full_name"]
        constraints = [models.UniqueConstraint(fields=["integration", "full_name"], name="uniq_repository")]

    def __str__(self) -> str:
        return self.full_name


class CodeMapping(models.Model):
    """Maps the start of stack-frame paths (`stack_root`) to a folder (`source_root`) of a repo branch."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="code_mappings")
    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="code_mappings")
    stack_root = models.CharField(max_length=300, blank=True)
    source_root = models.CharField(max_length=300, blank=True)
    branch = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["project", "repository", "stack_root"], name="uniq_code_mapping")
        ]

    def __str__(self) -> str:
        return f"{self.project} · {self.stack_root or '∅'} -> {self.repository}/{self.source_root}"


class ExternalIssue(models.Model):
    """A GitHub / Jira issue linked to a Warden issue (created from Warden or linked by hand)."""

    issue = models.ForeignKey(Issue, on_delete=models.CASCADE, related_name="external_issues")
    integration = models.ForeignKey(
        Integration, null=True, blank=True, on_delete=models.SET_NULL, related_name="external_issues"
    )
    provider = models.CharField(max_length=16, choices=Provider.choices)
    key = models.CharField(max_length=200)  # "owner/repo#12" or "PROJ-123"
    external_id = models.CharField(max_length=64, blank=True)
    repo = models.CharField(max_length=200, blank=True)  # GitHub: owner/name
    title = models.CharField(max_length=500, blank=True)
    url = models.CharField(max_length=500)
    status = models.CharField(max_length=100, blank=True)  # GitHub: open/closed; Jira: status name
    closed = models.BooleanField(default=False)
    status_checked_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["issue", "provider", "key"], name="uniq_external_issue")]
        indexes = [models.Index(fields=["provider", "repo", "external_id"])]

    def __str__(self) -> str:
        return f"{self.key} -> {self.issue_id}"
