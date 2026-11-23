"""Inbound filter routes (included from `warden/api_urls.py`)."""

from django.urls import re_path

from . import views

SLUG = r"[-a-zA-Z0-9_]+"
PROJECT = rf"orgs/(?P<org>{SLUG})/projects/(?P<project>{SLUG})"

urlpatterns = [
    re_path(rf"^{PROJECT}/inbound-filters/?$", views.InboundFiltersView.as_view(), name="inbound-filters"),
    re_path(
        rf"^{PROJECT}/inbound-filters/stats/?$", views.InboundFilterStatsView.as_view(), name="inbound-filter-stats"
    ),
]
