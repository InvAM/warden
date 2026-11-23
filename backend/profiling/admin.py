from django.contrib import admin

from .models import Profile


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("profile_id", "kind", "project", "transaction_name", "timestamp", "sample_count")
    list_filter = ("kind", "platform")
    search_fields = ("profile_id", "transaction_name", "trace_id", "profiler_id")
    raw_id_fields = ("project",)
