"""Debug files and event symbolication web API routes (session auth)."""

from django.urls import re_path

from . import views

SLUG = r"[-a-zA-Z0-9_]+"
PROJECT = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(rf"{PROJECT}/debug-files", views.DebugFileListView.as_view(), "project-debug-files"),
    route(rf"{PROJECT}/debug-files/(?P<file_id>[0-9]+)", views.DebugFileDetailView.as_view(), "project-debug-file"),
    route(
        rf"{PROJECT}/events/(?P<event_id>[-0-9a-fA-F]+)/symbolication",
        views.EventSymbolicationView.as_view(),
        "event-symbolication",
    ),
]
