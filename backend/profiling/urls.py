"""Routes of the profiling app, included from `warden/api_urls.py` (before the API catch-all)."""

from django.urls import re_path

from . import views

SLUG = r"[-a-zA-Z0-9_]+"
BASE = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})/profiling"
PROFILE = rf"{BASE}/profiles/(?P<profile_id>[-0-9a-fA-F]+)"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(rf"{BASE}/transactions", views.TransactionsView.as_view(), "profiling-transactions"),
    route(rf"{BASE}/functions", views.FunctionsView.as_view(), "profiling-functions"),
    route(rf"{BASE}/flamegraph", views.AggregatedFlamegraphView.as_view(), "profiling-flamegraph"),
    route(rf"{BASE}/filters", views.FiltersView.as_view(), "profiling-filters"),
    route(rf"{BASE}/settings", views.SettingsView.as_view(), "profiling-settings"),
    route(rf"{BASE}/profiles", views.ProfileListView.as_view(), "profiling-profiles"),
    route(PROFILE, views.ProfileDetailView.as_view(), "profiling-profile-detail"),
    route(rf"{PROFILE}/raw", views.ProfileRawView.as_view(), "profiling-profile-raw"),
]
