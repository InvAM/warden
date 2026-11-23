from django.contrib import admin

from .models import Replay, ReplaySettings


@admin.register(ReplaySettings)
class ReplaySettingsAdmin(admin.ModelAdmin):
    list_display = ("project", "enabled", "require_masking", "updated_at")
    raw_id_fields = ("project",)


@admin.register(Replay)
class ReplayAdmin(admin.ModelAdmin):
    list_display = ("project", "replay_id", "started_at", "error_count", "segment_count", "size_bytes")
    search_fields = ("replay_id", "url")
    raw_id_fields = ("project",)
    exclude = ("urls", "error_ids", "trace_ids")
