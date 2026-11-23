"""Alert rule / metric alert routes (included from `warden/api_urls.py`)."""

from django.urls import re_path

from . import views

SLUG = r"[-a-zA-Z0-9_]+"
PROJECT = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})"
RULE = rf"{PROJECT}/alert-rules/(?P<rule_id>[0-9]+)"
METRIC = rf"{PROJECT}/metric-alerts/(?P<alert_id>[0-9]+)"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(rf"{PROJECT}/alert-rules", views.RuleListView.as_view(), "alert-rule-list"),
    route(RULE, views.RuleDetailView.as_view(), "alert-rule-detail"),
    route(rf"{RULE}/test", views.RuleTestView.as_view(), "alert-rule-test"),
    route(rf"{PROJECT}/alert-history", views.HistoryView.as_view(), "alert-history"),
    route(rf"{PROJECT}/metric-alerts", views.MetricListView.as_view(), "metric-alert-list"),
    route(METRIC, views.MetricDetailView.as_view(), "metric-alert-detail"),
    route(rf"{METRIC}/test", views.MetricTestView.as_view(), "metric-alert-test"),
]
