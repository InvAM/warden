"""Replay routes, included from `warden/api_urls.py` (paths relative to `/api/`)."""

from django.urls import re_path

from . import heatmap, views

SLUG = r"[-a-zA-Z0-9_]+"
PROJECT = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})"
REPLAY = rf"{PROJECT}/replays/(?P<replay_id>[-0-9a-fA-F]{{32,36}})"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(rf"{PROJECT}/replays/settings", views.ReplaySettingsView.as_view(), "replay-settings"),
    route(rf"{PROJECT}/replays/heatmap/pages", heatmap.HeatmapPagesView.as_view(), "replay-heatmap-pages"),
    route(rf"{PROJECT}/replays/heatmap", heatmap.HeatmapView.as_view(), "replay-heatmap"),
    route(rf"{PROJECT}/replays", views.ReplayListView.as_view(), "replay-list"),
    route(REPLAY, views.ReplayDetailView.as_view(), "replay-detail"),
    route(rf"{REPLAY}/recording", views.ReplayRecordingView.as_view(), "replay-recording"),
]
