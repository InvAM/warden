from django.contrib import admin

from .models import PerformanceIssue, PerformanceSettings, Transaction


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ("name", "project", "op", "status", "duration_ms", "timestamp")
    list_filter = ("status",)
    search_fields = ("name", "event_id", "trace_id")
    raw_id_fields = ("project",)


@admin.register(PerformanceIssue)
class PerformanceIssueAdmin(admin.ModelAdmin):
    list_display = ("title", "project", "transaction_name", "status", "times_seen", "last_seen")
    list_filter = ("status", "kind")
    raw_id_fields = ("project",)


@admin.register(PerformanceSettings)
class PerformanceSettingsAdmin(admin.ModelAdmin):
    list_display = ("project", "apdex_threshold_ms", "transaction_rate_limit_per_minute")
    raw_id_fields = ("project",)
