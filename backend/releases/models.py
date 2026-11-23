"""Releases, deploys, commits and the "resolve in next release" queue."""

from django.conf import settings
from django.db import models
from django.utils import timezone

# Like Sentry: no slashes, line breaks or tabs; not reserved words.
BAD_VERSION_CHARS = set("\r\n\f\t/\\")
RESERVED_VERSIONS = {".", "..", "latest"}


def is_valid_version(version: str) -> bool:
    return (
        bool(version)
        and version.strip() == version
        and version not in RESERVED_VERSIONS
        and not (set(version) & BAD_VERSION_CHARS)
        and len(version) <= 250
    )


class ReleaseStatus(models.TextChoices):
    OPEN = "open", "Abierto"
    ARCHIVED = "archived", "Archivado"


class Release(models.Model):
    organization = models.ForeignKey("orgs.Organization", on_delete=models.CASCADE, related_name="releases")
    version = models.CharField(max_length=250)
    projects = models.ManyToManyField("orgs.Project", through="ReleaseProject", related_name="releases_set")
    ref = models.CharField(max_length=250, blank=True)
    url = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=10, choices=ReleaseStatus.choices, default=ReleaseStatus.OPEN)
    date_created = models.DateTimeField(default=timezone.now)
    date_started = models.DateTimeField(null=True, blank=True)
    date_released = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "version"], name="uniq_release_version")]
        indexes = [models.Index(fields=["organization", "date_created"])]
        ordering = ["-date_created", "-id"]

    def __str__(self) -> str:
        return self.version


class ReleaseProject(models.Model):
    release = models.ForeignKey(Release, on_delete=models.CASCADE, related_name="release_projects")
    project = models.ForeignKey("orgs.Project", on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["release", "project"], name="uniq_release_project")]
        indexes = [models.Index(fields=["project", "created_at"])]

    def __str__(self) -> str:
        return f"{self.release} · {self.project}"


class Deploy(models.Model):
    release = models.ForeignKey(Release, on_delete=models.CASCADE, related_name="deploys")
    environment = models.CharField(max_length=64)
    name = models.CharField(max_length=200, blank=True)
    url = models.CharField(max_length=500, blank=True)
    date_started = models.DateTimeField(null=True, blank=True)
    date_finished = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["release", "environment", "date_finished"])]
        ordering = ["-date_finished", "-id"]

    def __str__(self) -> str:
        return f"{self.release} → {self.environment}"


class Repository(models.Model):
    """A source repository, created from the commits sent by `sentry-cli releases set-commits`."""

    organization = models.ForeignKey("orgs.Organization", on_delete=models.CASCADE, related_name="+")
    name = models.CharField(max_length=200)
    url = models.CharField(max_length=500, blank=True)
    provider = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "name"], name="uniq_repository_name")]
        verbose_name_plural = "repositories"

    def __str__(self) -> str:
        return self.name


class Commit(models.Model):
    organization = models.ForeignKey("orgs.Organization", on_delete=models.CASCADE, related_name="+")
    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="commits")
    key = models.CharField(max_length=64)  # sha
    message = models.TextField(blank=True)
    author_name = models.CharField(max_length=200, blank=True)
    author_email = models.CharField(max_length=200, blank=True)
    date_added = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["repository", "key"], name="uniq_commit_key")]

    def __str__(self) -> str:
        return self.key[:12]


class CommitFileChange(models.Model):
    TYPES = [("A", "Added"), ("M", "Modified"), ("D", "Deleted")]

    commit = models.ForeignKey(Commit, on_delete=models.CASCADE, related_name="file_changes")
    filename = models.CharField(max_length=500)
    type = models.CharField(max_length=1, choices=TYPES, default="M")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["commit", "filename"], name="uniq_commit_file")]

    def __str__(self) -> str:
        return f"{self.type} {self.filename}"


class ReleaseCommit(models.Model):
    release = models.ForeignKey(Release, on_delete=models.CASCADE, related_name="release_commits")
    commit = models.ForeignKey(Commit, on_delete=models.CASCADE, related_name="+")
    order = models.PositiveIntegerField(default=0)  # 0 = newest

    class Meta:
        constraints = [models.UniqueConstraint(fields=["release", "commit"], name="uniq_release_commit")]
        ordering = ["order"]

    def __str__(self) -> str:
        return f"{self.release_id} · {self.commit_id}"


class ReleaseHeadCommit(models.Model):
    """`refs` sent with a release (repository + head sha [+ previous sha]) without the commit list."""

    release = models.ForeignKey(Release, on_delete=models.CASCADE, related_name="head_commits")
    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="+")
    commit = models.ForeignKey(Commit, on_delete=models.CASCADE, related_name="+")
    previous_commit = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["release", "repository"], name="uniq_release_head")]

    def __str__(self) -> str:
        return f"{self.release_id} · {self.repository_id} @ {self.commit_id}"


class ResolveInNextRelease(models.Model):
    """An issue that must be resolved once a release newer than `current_release` appears in its project."""

    issue = models.OneToOneField("issues.Issue", on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey("orgs.Project", on_delete=models.CASCADE, related_name="+")
    current_release = models.CharField(max_length=250, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(default=timezone.now)
    resolved_in = models.ForeignKey(Release, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["project", "resolved_at"])]

    def __str__(self) -> str:
        return f"issue {self.issue_id} after {self.current_release or '—'}"


class ReleaseRegression(models.Model):
    """An issue that came back (resolved -> unresolved) with an event of `release`. Written by the ingest hook."""

    project = models.ForeignKey("orgs.Project", on_delete=models.CASCADE, related_name="+")
    issue = models.ForeignKey("issues.Issue", on_delete=models.CASCADE, related_name="+")
    release = models.CharField(max_length=250)
    event_id = models.CharField(max_length=32, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["project", "release"]), models.Index(fields=["created_at"])]

    def __str__(self) -> str:
        return f"issue {self.issue_id} regressed in {self.release}"
