"""Feedback routes, included from `warden/api_urls.py` (paths relative to `/api/`)."""

from django.urls import re_path

from . import public_views, views

SLUG = r"[-a-zA-Z0-9_]+"
PROJECT = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    # Public, DSN-authenticated (Sentry SDK compatible).
    route(r"embed/error-page", public_views.error_page_view, "feedback-error-page"),
    route(
        rf"0/projects/(?P<org>{SLUG})/(?P<project>{SLUG})/user-feedback",
        public_views.user_feedback_api_view,
        "feedback-user-feedback-api",
    ),
    # Web API (session).
    route(rf"{PROJECT}/feedback", views.FeedbackListView.as_view(), "feedback-list"),
    route(rf"{PROJECT}/feedback/counts", views.FeedbackCountsView.as_view(), "feedback-counts"),
    route(rf"{PROJECT}/feedback/(?P<feedback_id>[0-9]+)", views.FeedbackDetailView.as_view(), "feedback-detail"),
]
