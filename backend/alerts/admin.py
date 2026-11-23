from django.contrib import admin

from .models import AlertRule, MetricAlert, MetricIncident, Notification, RuleFireHistory


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("id", "project", "kind", "status", "attempts", "created_at", "sent_at")
    list_filter = ("kind", "status")
    raw_id_fields = ("issue", "rule", "metric_alert", "incident")
    readonly_fields = ("created_at", "sent_at", "last_error", "delivered_channels")


@admin.register(AlertRule)
class AlertRuleAdmin(admin.ModelAdmin):
    list_display = ("id", "project", "name", "enabled", "match", "frequency", "last_fired_at")
    list_filter = ("enabled",)
    search_fields = ("name",)


@admin.register(RuleFireHistory)
class RuleFireHistoryAdmin(admin.ModelAdmin):
    list_display = ("id", "rule", "issue", "fired_at")
    raw_id_fields = ("rule", "issue", "notification")


@admin.register(MetricAlert)
class MetricAlertAdmin(admin.ModelAdmin):
    list_display = ("id", "project", "name", "enabled", "aggregate", "time_window", "status", "last_value")
    list_filter = ("enabled", "status")


@admin.register(MetricIncident)
class MetricIncidentAdmin(admin.ModelAdmin):
    list_display = ("id", "alert", "severity", "started_at", "resolved_at", "peak_value")
