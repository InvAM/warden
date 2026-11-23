from django.contrib import admin

from .models import FilteredStat, InboundFilterConfig


@admin.register(InboundFilterConfig)
class InboundFilterConfigAdmin(admin.ModelAdmin):
    list_display = ("project", "browser_extensions", "localhost", "web_crawlers", "legacy_browsers", "updated_at")


@admin.register(FilteredStat)
class FilteredStatAdmin(admin.ModelAdmin):
    list_display = ("project", "date", "reason", "count")
    list_filter = ("reason",)
