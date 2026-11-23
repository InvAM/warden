from django.contrib import admin

from .models import CheckIn, Monitor, MonitorIncident, MonitorNotification, UptimeCheck, UptimeIncident, UptimeMonitor


@admin.register(Monitor)
class MonitorAdmin(admin.ModelAdmin):
    list_display = ("slug", "name", "project", "schedule_type", "crontab", "status", "muted")
    list_filter = ("status", "schedule_type")
    search_fields = ("slug", "name", "project__name")


@admin.register(CheckIn)
class CheckInAdmin(admin.ModelAdmin):
    list_display = ("monitor", "status", "created_at", "duration")
    list_filter = ("status",)
    raw_id_fields = ("monitor", "monitor_environment")


@admin.register(MonitorIncident)
class MonitorIncidentAdmin(admin.ModelAdmin):
    list_display = ("monitor", "started_at", "resolved_at", "failure_status")
    raw_id_fields = ("monitor", "monitor_environment", "opening_checkin", "resolving_checkin")


@admin.register(UptimeMonitor)
class UptimeMonitorAdmin(admin.ModelAdmin):
    list_display = ("name", "url", "project", "interval_minutes", "status", "active")
    list_filter = ("status", "active")
    search_fields = ("name", "url")


@admin.register(UptimeCheck)
class UptimeCheckAdmin(admin.ModelAdmin):
    list_display = ("monitor", "status", "status_code", "response_time_ms", "checked_at")
    list_filter = ("status",)
    raw_id_fields = ("monitor",)


@admin.register(UptimeIncident)
class UptimeIncidentAdmin(admin.ModelAdmin):
    list_display = ("monitor", "started_at", "resolved_at")
    raw_id_fields = ("monitor",)


@admin.register(MonitorNotification)
class MonitorNotificationAdmin(admin.ModelAdmin):
    list_display = ("kind", "project", "status", "attempts", "created_at", "sent_at")
    list_filter = ("kind", "status")
