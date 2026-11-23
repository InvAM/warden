from django.db import models
from django.utils import timezone

from orgs.models import Project

MAX_URLS = 100
MAX_IDS = 100


class ReplaySettings(models.Model):
    """Per-project session-replay opt-in. Projects without a row use the field defaults (replays off)."""

    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="replay_settings")
    # Off by default: nothing about replays is stored until an admin opts in.
    enabled = models.BooleanField(default=False)
    # Drop replays whose SDK disabled text/input masking or media blocking (read from the recording options).
    require_masking = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "configuración de grabaciones"
        verbose_name_plural = "configuración de grabaciones"

    def __str__(self) -> str:
        return f"Grabaciones de {self.project}"


class DropReason(models.TextChoices):
    DISABLED = "disabled", "Grabaciones desactivadas"
    UNMASKED = "unmasked", "Grabación sin enmascarar"
    SCRUB_FAILED = "scrub_failed", "Falló la limpieza de datos personales"
    INVALID = "invalid", "Segmento inválido"
    TOO_LARGE = "too_large", "Segmento demasiado grande"
    TOO_MANY_SEGMENTS = "too_many_segments", "Demasiados segmentos"
    ORPHAN = "orphan", "Segmento sin inicio de grabación"
    UNSUPPORTED = "unsupported", "Formato no soportado (video)"


class ReplayDropStat(models.Model):
    """Replay segments dropped at ingestion, per project, UTC day and reason (nothing else is kept)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="replay_drop_stats")
    date = models.DateField()
    reason = models.CharField(max_length=32)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "date", "reason"], name="uniq_replay_drop_stat"),
        ]
        indexes = [models.Index(fields=["date"])]

    def __str__(self) -> str:
        return f"{self.project} · {self.date} · {self.reason} · {self.count}"


class Replay(models.Model):
    """One browser session recording (metadata merged from every segment's `replay_event`)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="replays")
    replay_id = models.CharField(max_length=32)
    replay_type = models.CharField(max_length=16, blank=True)  # session | buffer
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField()
    environment = models.CharField(max_length=64, blank=True)
    release = models.CharField(max_length=250, blank=True)
    dist = models.CharField(max_length=64, blank=True)
    platform = models.CharField(max_length=32, blank=True)
    # First page of the session, and every distinct URL visited (capped, scrubbed).
    url = models.CharField(max_length=1000, blank=True)
    urls = models.JSONField(default=list, blank=True)
    error_ids = models.JSONField(default=list, blank=True)
    trace_ids = models.JSONField(default=list, blank=True)
    error_count = models.PositiveIntegerField(default=0)
    segment_count = models.PositiveIntegerField(default=0)
    # Bytes stored for the recording (compressed), and before compression.
    size_bytes = models.PositiveBigIntegerField(default=0)
    raw_size_bytes = models.PositiveBigIntegerField(default=0)
    browser_name = models.CharField(max_length=64, blank=True)
    browser_version = models.CharField(max_length=32, blank=True)
    os_name = models.CharField(max_length=64, blank=True)
    os_version = models.CharField(max_length=32, blank=True)
    sdk_name = models.CharField(max_length=64, blank=True)
    sdk_version = models.CharField(max_length=32, blank=True)
    # What is left of `user` after the privacy scrubber (by default only `id`).
    user = models.JSONField(default=dict, blank=True)
    tags = models.JSONField(default=list, blank=True)
    # SDK masking options read from the recording: {"maskAllText", "maskAllInputs", "blockAllMedia"}.
    masking = models.JSONField(default=dict, blank=True)
    # Heatmap extraction state carried between segments: {href, w, h, sy, doc} (see replays/heatmap.py).
    heat_state = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "replay_id"], name="uniq_replay_id")]
        indexes = [
            models.Index(fields=["project", "started_at"]),
            models.Index(fields=["project", "environment"]),
            models.Index(fields=["started_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.project} · {self.replay_id}"

    @property
    def duration_ms(self) -> int:
        return max(0, int((self.finished_at - self.started_at).total_seconds() * 1000))


class ReplaySegment(models.Model):
    """One rrweb recording segment, stored zlib-compressed (a JSON array of rrweb events)."""

    replay = models.ForeignKey(Replay, on_delete=models.CASCADE, related_name="segments")
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="replay_segments")
    segment_id = models.PositiveIntegerField()
    timestamp = models.DateTimeField()
    data = models.BinaryField()
    size_bytes = models.PositiveIntegerField(default=0)
    raw_size_bytes = models.PositiveIntegerField(default=0)
    # Breadcrumbs, console messages, navigations and requests extracted (scrubbed) at ingestion.
    timeline = models.JSONField(default=list, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["replay", "segment_id"], name="uniq_replay_segment")]
        indexes = [models.Index(fields=["project", "timestamp"]), models.Index(fields=["timestamp"])]

    def __str__(self) -> str:
        return f"{self.replay_id} · segmento {self.segment_id}"


class ReplayInteraction(models.Model):
    """A click (viewport x, page y) or the deepest scroll of a replay on one page: the points of the heatmaps.
    Coordinates only, never content. Deleted with its replay."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="+", db_index=False)
    replay = models.ForeignKey(Replay, on_delete=models.CASCADE, related_name="interactions")
    kind = models.CharField(max_length=8)  # click | scroll | move | rage
    path = models.CharField(max_length=300)
    x = models.PositiveIntegerField(default=0)
    y = models.PositiveIntegerField(default=0)
    vw = models.PositiveIntegerField(default=0)
    vh = models.PositiveIntegerField(default=0)
    # Clicks only: the CSS selector of the clicked element, as the SDK reports it (no text).
    target = models.CharField(max_length=200, blank=True, default="")
    timestamp = models.DateTimeField()

    class Meta:
        indexes = [
            models.Index(fields=["project", "path", "kind", "timestamp"], name="replay_heat_page"),
            models.Index(fields=["project", "kind", "timestamp"], name="replay_heat_project"),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.path} ({self.x}, {self.y})"
