"""Releases web API routes (session auth), included from `warden/api_urls.py`."""

from django.urls import re_path

from . import views

SLUG = r"[-a-zA-Z0-9_]+"
ORG = rf"orgs/(?P<org>{SLUG})"
PROJECT = rf"{ORG}/projects/(?P<project>{SLUG})"
RELEASE = rf"{ORG}/releases/(?P<version>[^/]+)"
ISSUE = rf"{PROJECT}/issues/(?P<issue_id>[0-9]+)"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(rf"{ORG}/releases", views.ReleaseListView.as_view(), "release-list"),
    route(RELEASE, views.ReleaseDetailView.as_view(), "release-detail"),
    route(rf"{RELEASE}/commits", views.ReleaseCommitsView.as_view(), "release-commits"),
    route(rf"{RELEASE}/deploys", views.ReleaseDeploysView.as_view(), "release-deploys"),
    route(rf"{RELEASE}/artifacts", views.ReleaseArtifactsView.as_view(), "release-artifacts"),
    route(rf"{RELEASE}/issues", views.ReleaseIssuesView.as_view(), "release-issues"),
    route(rf"{ISSUE}/suspect-commits", views.SuspectCommitsView.as_view(), "issue-suspect-commits"),
    route(rf"{ISSUE}/resolve-in-next-release", views.ResolveInNextReleaseView.as_view(), "issue-resolve-next-release"),
    route(rf"{PROJECT}/artifact-bundles", views.ProjectArtifactBundlesView.as_view(), "project-artifact-bundles"),
    route(
        rf"{PROJECT}/artifact-bundles/(?P<bundle_id>[0-9]+)",
        views.ProjectArtifactBundleDetailView.as_view(),
        "project-artifact-bundle",
    ),
]
