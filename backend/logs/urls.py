"""Routes of the logs app, included from `warden/api_urls.py` (before the API catch-all)."""

from django.urls import re_path

from . import push, views

SLUG = r"[-a-zA-Z0-9_]+"
LOGS = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})/logs"
LABEL = r"[a-zA-Z_][a-zA-Z0-9_]*"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(LOGS, views.LogSearchView.as_view(), "logs-search"),
    route(rf"{LOGS}/histogram", views.LogHistogramView.as_view(), "logs-histogram"),
    route(rf"{LOGS}/labels", views.LogLabelsView.as_view(), "logs-labels"),
    route(rf"{LOGS}/labels/(?P<name>{LABEL})/values", views.LogLabelValuesView.as_view(), "logs-label-values"),
    route(rf"{LOGS}/tail", views.LogTailView.as_view(), "logs-tail"),
    route(rf"{LOGS}/settings", views.LogSettingsView.as_view(), "logs-settings"),
    route(rf"{LOGS}/usage", views.LogUsageView.as_view(), "logs-usage"),
    route(rf"{LOGS}/(?P<entry_id>[0-9]+)", views.LogEntryView.as_view(), "logs-entry"),
    route(rf"{LOGS}/(?P<entry_id>[0-9]+)/context", views.LogContextView.as_view(), "logs-context"),
    # Sentry-style OTLP endpoint (`/api/<project_id>/integration/otlp/v1/logs`, `x-sentry-auth` or Bearer key).
    route(r"(?P<project_id>[0-9]+)/integration/otlp/v1/logs", push.otlp_logs_view, "logs-otlp-sentry"),
]
