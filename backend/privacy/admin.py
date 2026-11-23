from django.contrib import admin

from .models import PrivacySettings, PurgeJob, ScrubStat


@admin.register(PrivacySettings)
class PrivacySettingsAdmin(admin.ModelAdmin):
    list_display = ("project", "scrub_emails", "scrub_cards", "scrub_phones", "scrub_ip_addresses", "retention_days")


@admin.register(ScrubStat)
class ScrubStatAdmin(admin.ModelAdmin):
    list_display = ("project", "date", "rule", "count")
    list_filter = ("rule",)


@admin.register(PurgeJob)
class PurgeJobAdmin(admin.ModelAdmin):
    list_display = ("id", "project", "status", "date_from", "date_to", "created_at", "finished_at")
    list_filter = ("status",)
    readonly_fields = ("counts", "error", "started_at", "finished_at")
