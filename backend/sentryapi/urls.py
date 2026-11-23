"""`/api/0/` routes (Sentry API v0 subset), included from `warden/api_urls.py`."""

from django.urls import re_path

from . import ai, views

SLUG = r"[-a-zA-Z0-9_]+"
ORG = rf"0/organizations/(?P<org>{SLUG})"
PROJ = rf"0/projects/(?P<org>{SLUG})/(?P<project>{SLUG})"
VERSION = r"(?P<version>[^/]+)"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    route(r"0", views.IndexView.as_view(), "v0-index"),
    route(r"0/organizations", views.OrganizationListView.as_view(), "v0-organizations"),
    route(ORG, views.OrganizationDetailView.as_view(), "v0-organization"),
    route(rf"{ORG}/projects", views.OrganizationProjectsView.as_view(), "v0-org-projects"),
    route(rf"{ORG}/repos", views.OrganizationReposView.as_view(), "v0-org-repos"),
    route(rf"{ORG}/chunk-upload", views.ChunkUploadView.as_view(), "v0-chunk-upload"),
    route(rf"{ORG}/artifactbundle/assemble", views.ArtifactBundleAssembleView.as_view(), "v0-artifactbundle-assemble"),
    route(rf"{ORG}/releases", views.OrganizationReleasesView.as_view(), "v0-org-releases"),
    route(rf"{ORG}/releases/{VERSION}", views.ReleaseDetailView.as_view(), "v0-org-release"),
    route(rf"{ORG}/releases/{VERSION}/commits", views.ReleaseCommitsView.as_view(), "v0-release-commits"),
    route(
        rf"{ORG}/releases/{VERSION}/previous-with-commits",
        views.PreviousReleaseWithCommitsView.as_view(),
        "v0-release-previous-with-commits",
    ),
    route(rf"{ORG}/releases/{VERSION}/deploys", views.ReleaseDeploysView.as_view(), "v0-release-deploys"),
    route(rf"{ORG}/releases/{VERSION}/assemble", views.ReleaseAssembleView.as_view(), "v0-release-assemble"),
    route(rf"{ORG}/releases/{VERSION}/files", views.ReleaseFilesView.as_view(), "v0-org-release-files"),
    route(
        rf"{ORG}/releases/{VERSION}/files/(?P<file_id>[0-9]+)",
        views.ReleaseFileDetailView.as_view(),
        "v0-org-release-file",
    ),
    route(PROJ, views.ProjectDetailView.as_view(), "v0-project"),
    route(rf"{PROJ}/releases", views.ProjectReleasesView.as_view(), "v0-project-releases"),
    route(rf"{PROJ}/releases/{VERSION}", views.ReleaseDetailView.as_view(), "v0-project-release"),
    route(rf"{PROJ}/releases/{VERSION}/files", views.ReleaseFilesView.as_view(), "v0-project-release-files"),
    route(
        rf"{PROJ}/releases/{VERSION}/files/(?P<file_id>[0-9]+)",
        views.ReleaseFileDetailView.as_view(),
        "v0-project-release-file",
    ),
    route(rf"{PROJ}/files/difs/assemble", views.DifAssembleView.as_view(), "v0-difs-assemble"),
    route(rf"{PROJ}/files/dsyms", views.DsymsView.as_view(), "v0-dsyms"),
    route(rf"{PROJ}/files/dsyms/unknown", views.DsymsUnknownView.as_view(), "v0-dsyms-unknown"),
    route(
        rf"{PROJ}/files/proguard-artifact-releases",
        views.ProguardArtifactReleasesView.as_view(),
        "v0-proguard-artifact-releases",
    ),
    route(rf"{PROJ}/issues", views.ProjectIssuesView.as_view(), "v0-project-issues"),
    route(rf"{PROJ}/events", views.ProjectEventsView.as_view(), "v0-project-events"),
    route(rf"{PROJ}/ai/usage", ai.AiUsageTokenView.as_view(), "v0-ai-usage"),
    route(rf"{PROJ}/ai/overview", ai.AiOverviewTokenView.as_view(), "v0-ai-overview"),
    route(rf"{PROJ}/ai/runs", ai.AiRunListTokenView.as_view(), "v0-ai-runs"),
    route(rf"{PROJ}/ai/runs/(?P<run_id>[0-9]+)", ai.AiRunDetailTokenView.as_view(), "v0-ai-run"),
    re_path(r"^0/(?P<path>.*)$", views.not_supported),
]
