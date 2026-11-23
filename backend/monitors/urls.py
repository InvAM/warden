"""Routes of the monitors app, included from `warden/api_urls.py` (before the API catch-all)."""

from django.urls import re_path

from . import views
from .ingestion import cron_checkin_view

SLUG = r"[-a-zA-Z0-9_]+"
PROJECT = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})"
MONITOR = rf"{PROJECT}/monitors/(?P<slug>{SLUG})"
UPTIME = rf"{PROJECT}/uptime/(?P<monitor_id>[0-9]+)"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    # Sentry HTTP check-ins (DSN key in the path, or in X-Sentry-Auth / ?sentry_key=).
    route(
        r"(?P<project_id>[0-9]+)/cron/(?P<monitor_slug>[^/]+)/(?P<public_key>[0-9a-fA-F]{32})",
        cron_checkin_view,
        "cron-checkin-key",
    ),
    route(r"(?P<project_id>[0-9]+)/cron/(?P<monitor_slug>[^/]+)", cron_checkin_view, "cron-checkin"),
    # Cron monitors.
    route(rf"{PROJECT}/monitors", views.MonitorListView.as_view(), "monitor-list"),
    route(rf"{PROJECT}/monitors/schedule-preview", views.SchedulePreviewView.as_view(), "monitor-schedule-preview"),
    route(MONITOR, views.MonitorDetailView.as_view(), "monitor-detail"),
    route(rf"{MONITOR}/checkins", views.MonitorCheckInsView.as_view(), "monitor-checkins"),
    route(rf"{MONITOR}/incidents", views.MonitorIncidentsView.as_view(), "monitor-incidents"),
    route(rf"{MONITOR}/test-notification", views.MonitorTestNotificationView.as_view(), "monitor-test-notification"),
    # Uptime monitors.
    route(rf"{PROJECT}/uptime", views.UptimeListView.as_view(), "uptime-list"),
    route(rf"{PROJECT}/uptime/test", views.UptimeTestView.as_view(), "uptime-test"),
    route(UPTIME, views.UptimeDetailView.as_view(), "uptime-detail"),
    route(rf"{UPTIME}/checks", views.UptimeChecksView.as_view(), "uptime-checks"),
    route(rf"{UPTIME}/incidents", views.UptimeIncidentsView.as_view(), "uptime-incidents"),
    route(rf"{UPTIME}/series", views.UptimeSeriesView.as_view(), "uptime-series"),
    route(rf"{UPTIME}/check", views.UptimeCheckNowView.as_view(), "uptime-check-now"),
    route(rf"{UPTIME}/test-notification", views.UptimeTestNotificationView.as_view(), "uptime-test-notification"),
]
