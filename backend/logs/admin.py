from django.contrib import admin

from .models import LogDailyStat, LogSettings, LogStream


@admin.register(LogStream)
class LogStreamAdmin(admin.ModelAdmin):
    list_display = ("id", "project", "labels", "first_seen", "last_seen")
    list_filter = ("project",)


@admin.register(LogSettings)
class LogSettingsAdmin(admin.ModelAdmin):
    list_display = ("project", "retention_days", "daily_quota_mb", "rate_limit_per_minute", "max_streams")


@admin.register(LogDailyStat)
class LogDailyStatAdmin(admin.ModelAdmin):
    list_display = ("project", "date", "accepted_lines", "accepted_bytes", "dropped_quota", "dropped_cardinality")
    list_filter = ("project",)
