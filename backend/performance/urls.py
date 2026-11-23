"""Routes of the performance app, included from `warden/api_urls.py` (before the API catch-all)."""

from django.urls import re_path

from . import ai_views, explore, views
from .scores import score_ingest_view

SLUG = r"[-a-zA-Z0-9_]+"
ORG = rf"orgs/(?P<org>{SLUG})"
PERF = rf"{ORG}/projects/(?P<project>{SLUG})/performance"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(rf"{PERF}/transactions", views.TransactionListView.as_view(), "perf-transactions"),
    route(rf"{PERF}/series", views.SeriesView.as_view(), "perf-series"),
    route(rf"{PERF}/summary", views.SummaryView.as_view(), "perf-summary"),
    route(rf"{PERF}/events", views.SamplesView.as_view(), "perf-events"),
    route(rf"{PERF}/events/(?P<event_id>[-0-9a-fA-F]{{32,36}})", views.TransactionEventView.as_view(), "perf-event"),
    route(rf"{PERF}/filters", views.FiltersView.as_view(), "perf-filters"),
    route(rf"{PERF}/vitals", views.VitalsView.as_view(), "perf-vitals"),
    route(rf"{PERF}/queries", views.QueriesView.as_view(), "perf-queries"),
    route(rf"{PERF}/queries/(?P<group_hash>[0-9a-f]{{16}})", views.QueryDetailView.as_view(), "perf-query"),
    route(rf"{PERF}/issues", views.PerfIssueListView.as_view(), "perf-issues"),
    route(rf"{PERF}/issues/(?P<issue_id>[0-9]+)", views.PerfIssueDetailView.as_view(), "perf-issue"),
    route(rf"{PERF}/settings", views.SettingsView.as_view(), "perf-settings"),
    route(rf"{PERF}/tags", views.TagsView.as_view(), "perf-tags"),
    route(rf"{PERF}/activity", explore.ActivityView.as_view(), "perf-activity"),
    route(
        rf"{PERF}/activity/operations/(?P<event_id>[-0-9a-fA-F]{{32,36}})",
        explore.OperationScenarioView.as_view(),
        "perf-activity-operation",
    ),
    route(
        rf"{PERF}/activity/errors/(?P<event_id>[-0-9a-fA-F]{{32,36}})",
        explore.ErrorScenarioView.as_view(),
        "perf-activity-error",
    ),
    route(rf"{PERF}/ai/content", explore.AiContentView.as_view(), "perf-ai-content"),
    route(rf"{PERF}/ai/overview", ai_views.AiOverviewView.as_view(), "perf-ai-overview"),
    route(rf"{PERF}/ai/series", ai_views.AiSeriesView.as_view(), "perf-ai-series"),
    route(rf"{PERF}/ai/runs", ai_views.AiRunListView.as_view(), "perf-ai-runs"),
    route(rf"{PERF}/ai/runs/(?P<run_id>[0-9]+)", ai_views.AiRunDetailView.as_view(), "perf-ai-run"),
    route(rf"{PERF}/ai/runs/(?P<run_id>[0-9]+)/scores", ai_views.AiRunScoreView.as_view(), "perf-ai-run-scores"),
    route(
        rf"{PERF}/ai/runs/(?P<run_id>[0-9]+)/scores/(?P<score_id>[0-9]+)",
        ai_views.AiRunScoreDetailView.as_view(),
        "perf-ai-run-score",
    ),
    # Opinions about AI runs sent by apps with the DSN public key (see performance/scores.py).
    route(r"(?P<project_id>[0-9]+)/ai/score", score_ingest_view, "ai-score-ingest"),
    route(rf"{ORG}/traces/(?P<trace_id>[^/]+)/meta", views.TraceMetaView.as_view(), "trace-meta"),
    route(rf"{ORG}/traces/(?P<trace_id>[^/]+)", views.TraceView.as_view(), "trace-detail"),
]
