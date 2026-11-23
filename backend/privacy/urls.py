"""Privacy routes (included from `warden/api_urls.py`)."""

from django.urls import re_path

from . import views

SLUG = r"[-a-zA-Z0-9_]+"
PROJECT = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})/privacy"

urlpatterns = [
    re_path(rf"^{PROJECT}/?$", views.PrivacySettingsView.as_view(), name="privacy-settings"),
    re_path(rf"^{PROJECT}/test/?$", views.PrivacyTestView.as_view(), name="privacy-test"),
    re_path(rf"^{PROJECT}/stats/?$", views.PrivacyStatsView.as_view(), name="privacy-stats"),
    re_path(rf"^{PROJECT}/purges/?$", views.PurgeListView.as_view(), name="privacy-purges"),
    re_path(rf"^{PROJECT}/purges/(?P<job_id>[0-9]+)/?$", views.PurgeDetailView.as_view(), name="privacy-purge-detail"),
]
