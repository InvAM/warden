from django.contrib import admin

from .models import Host, HostProject, ServerAlertRule, ServerIncident, ServerNotification, ServerSettings


@admin.register(Host)
class HostAdmin(admin.ModelAdmin):
    list_display = ("id", "organization", "name", "hostname", "agent_version", "last_seen")
    list_filter = ("organization",)
    readonly_fields = ("current",)


@admin.register(HostProject)
class HostProjectAdmin(admin.ModelAdmin):
    list_display = ("id", "host", "project", "last_seen")


@admin.register(ServerAlertRule)
class ServerAlertRuleAdmin(admin.ModelAdmin):
    list_display = ("organization", "kind", "enabled", "threshold", "warning_threshold", "minutes")
    list_filter = ("organization", "kind")


@admin.register(ServerIncident)
class ServerIncidentAdmin(admin.ModelAdmin):
    list_display = ("id", "host", "rule", "target", "severity", "started_at", "resolved_at")
    list_filter = ("severity",)


@admin.register(ServerNotification)
class ServerNotificationAdmin(admin.ModelAdmin):
    list_display = ("id", "organization", "kind", "status", "attempts", "created_at", "sent_at")
    list_filter = ("status", "kind")


@admin.register(ServerSettings)
class ServerSettingsAdmin(admin.ModelAdmin):
    list_display = ("organization", "minute_retention_days", "hour_retention_days")
