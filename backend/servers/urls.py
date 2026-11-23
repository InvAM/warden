"""Routes of the servers app, included from `warden/api_urls.py` (before the API catch-all)."""

from django.urls import re_path

from . import views

SLUG = r"[-a-zA-Z0-9_]+"
SERVERS = rf"orgs/(?P<org>{SLUG})/servers"
HOST = rf"{SERVERS}/(?P<host_id>[0-9]+)"
PROJECT = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})/servers"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(SERVERS, views.ServerListView.as_view(), "servers-list"),
    route(rf"{SERVERS}/alerts", views.ServerAlertsView.as_view(), "servers-alerts"),
    route(rf"{SERVERS}/alerts/test", views.ServerAlertTestView.as_view(), "servers-alerts-test"),
    route(rf"{SERVERS}/incidents", views.ServerIncidentsView.as_view(), "servers-incidents"),
    route(rf"{SERVERS}/settings", views.ServerSettingsView.as_view(), "servers-settings"),
    route(HOST, views.ServerDetailView.as_view(), "servers-detail"),
    route(rf"{HOST}/series", views.ServerSeriesView.as_view(), "servers-series"),
    route(PROJECT, views.ProjectServersView.as_view(), "project-servers"),
    route(rf"{PROJECT}/series", views.ProjectServerSeriesView.as_view(), "project-servers-series"),
]
