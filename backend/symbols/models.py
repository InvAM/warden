"""Uploaded files: chunks, stored files, artifact bundles (source maps), release files and debug files."""

from django.conf import settings
from django.db import models

from .difs import DIF_KIND_CHOICES, DebugFileKind


class FileChunk(models.Model):
    """A chunk uploaded through `chunk-upload/` (sha1 addressed, kept until it is assembled or expires)."""

    organization = models.ForeignKey("orgs.Organization", on_delete=models.CASCADE, related_name="+")
    checksum = models.CharField(max_length=40)
    size = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "checksum"], name="uniq_file_chunk")]
        indexes = [models.Index(fields=["created_at"])]

    def __str__(self) -> str:
        return self.checksum


class StoredFile(models.Model):
    """An assembled/uploaded file in blob storage (content addressed per organization)."""

    organization = models.ForeignKey("orgs.Organization", on_delete=models.CASCADE, related_name="+")
    checksum = models.CharField(max_length=40)
    size = models.PositiveBigIntegerField()
    key = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "checksum"], name="uniq_stored_file")]

    def __str__(self) -> str:
        return f"{self.checksum} ({self.size} B)"


class ArtifactBundle(models.Model):
    """A source bundle uploaded by `sentry-cli sourcemaps upload` (zip with `manifest.json`).

    Each file of the zip is stored on its own (`ArtifactBundleEntry.file`) so processing reads only what it needs.
    """

    organization = models.ForeignKey("orgs.Organization", on_delete=models.CASCADE, related_name="+")
    projects = models.ManyToManyField("orgs.Project", related_name="+", blank=True)
    bundle_id = models.CharField(max_length=64, blank=True)
    checksum = models.CharField(max_length=40)  # sha1 of the uploaded zip
    size = models.PositiveBigIntegerField(default=0)
    release = models.CharField(max_length=250, blank=True)
    dist = models.CharField(max_length=64, blank=True)
    artifact_count = models.PositiveIntegerField(default=0)
    date_uploaded = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "checksum"], name="uniq_artifact_bundle")]
        indexes = [models.Index(fields=["organization", "release", "dist"])]
        ordering = ["-date_uploaded", "-id"]

    def __str__(self) -> str:
        return self.bundle_id or str(self.pk)


class ArtifactBundleEntry(models.Model):
    """Index of one file inside an artifact bundle (looked up by debug id or by URL)."""

    bundle = models.ForeignKey(ArtifactBundle, on_delete=models.CASCADE, related_name="entries")
    path = models.CharField(max_length=500)  # path inside the zip
    file = models.ForeignKey(StoredFile, on_delete=models.PROTECT, related_name="+")
    url = models.CharField(max_length=500, blank=True)
    debug_id = models.CharField(max_length=40, blank=True)
    file_type = models.CharField(max_length=32, blank=True)  # minified_source | source_map | source | ...
    headers = models.JSONField(default=dict, blank=True)

    class Meta:
        indexes = [models.Index(fields=["debug_id"]), models.Index(fields=["bundle", "url"])]

    def __str__(self) -> str:
        return self.url or self.path


class ReleaseFile(models.Model):
    """A release artifact uploaded the legacy way (single-file upload or release bundle assemble)."""

    organization = models.ForeignKey("orgs.Organization", on_delete=models.CASCADE, related_name="+")
    release = models.CharField(max_length=250)
    dist = models.CharField(max_length=64, blank=True)
    name = models.CharField(max_length=500)  # URL, e.g. `~/static/app.min.js`
    file = models.ForeignKey(StoredFile, on_delete=models.PROTECT, related_name="+")
    headers = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "release", "dist", "name"], name="uniq_release_file")
        ]
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return f"{self.release} · {self.name}"


class DebugFile(models.Model):
    """Debug information file of a project (native symbols, ProGuard mappings...), keyed by debug id."""

    project = models.ForeignKey("orgs.Project", on_delete=models.CASCADE, related_name="+")
    debug_id = models.CharField(max_length=64)
    code_id = models.CharField(max_length=64, blank=True)
    object_name = models.CharField(max_length=500)
    cpu_name = models.CharField(max_length=32, blank=True)
    kind = models.CharField(max_length=16, choices=DIF_KIND_CHOICES, default=DebugFileKind.UNKNOWN)
    features = models.JSONField(default=list, blank=True)
    file = models.ForeignKey(StoredFile, on_delete=models.PROTECT, related_name="+")
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "file", "debug_id"], name="uniq_debug_file")]
        indexes = [models.Index(fields=["project", "debug_id"])]
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.object_name} ({self.debug_id})"
