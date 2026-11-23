"""Integration routes, included from `warden/api_urls.py` (paths relative to `/api/`)."""

from django.urls import re_path

from . import views, webhooks

SLUG = r"[-a-zA-Z0-9_]+"
ORG = rf"orgs/(?P<org>{SLUG})"
PROJECT = rf"{ORG}/projects/(?P<project>{SLUG})"
ISSUE = rf"{PROJECT}/issues/(?P<issue_id>[0-9]+)"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    # GitHub webhook (public, HMAC-verified).
    route(
        r"integrations/github/webhook/(?P<webhook_id>[0-9a-fA-F-]{32,36})",
        webhooks.github_webhook_view,
        "integrations-github-webhook",
    ),
    # Organization.
    route(rf"{ORG}/integrations", views.IntegrationListView.as_view(), "integration-list"),
    route(rf"{ORG}/integrations/github", views.GitHubConnectView.as_view(), "integration-github"),
    route(rf"{ORG}/integrations/github/repos", views.GitHubRemoteReposView.as_view(), "integration-github-repos"),
    route(rf"{ORG}/integrations/jira", views.JiraConnectView.as_view(), "integration-jira"),
    route(rf"{ORG}/integrations/jira/projects", views.JiraProjectsView.as_view(), "integration-jira-projects"),
    route(
        rf"{ORG}/integrations/jira/projects/(?P<project_key>[A-Za-z0-9_]+)/issue-types",
        views.JiraIssueTypesView.as_view(),
        "integration-jira-issue-types",
    ),
    route(rf"{ORG}/integrations/(?P<integration_id>[0-9]+)", views.IntegrationDetailView.as_view(), "integration"),
    route(
        rf"{ORG}/integrations/(?P<integration_id>[0-9]+)/webhook-secret",
        views.WebhookSecretView.as_view(),
        "integration-webhook-secret",
    ),
    route(rf"{ORG}/repositories", views.RepositoryListView.as_view(), "repository-list"),
    route(rf"{ORG}/repositories/(?P<repo_id>[0-9]+)", views.RepositoryDetailView.as_view(), "repository-detail"),
    route(rf"{ORG}/repositories/(?P<repo_id>[0-9]+)/meta", views.RepositoryMetaView.as_view(), "repository-meta"),
    # Project.
    route(rf"{PROJECT}/repositories", views.ProjectRepositoriesView.as_view(), "project-repositories"),
    route(
        rf"{PROJECT}/repositories/(?P<repo_id>[0-9]+)",
        views.ProjectRepositoryDetailView.as_view(),
        "project-repository-detail",
    ),
    route(rf"{PROJECT}/code-quality", views.CodeQualityView.as_view(), "code-quality"),
    route(rf"{PROJECT}/code-mappings", views.CodeMappingListView.as_view(), "code-mapping-list"),
    route(rf"{PROJECT}/code-mappings/resolve", views.CodeMappingResolveView.as_view(), "code-mapping-resolve"),
    route(rf"{PROJECT}/code-mappings/(?P<mapping_id>[0-9]+)", views.CodeMappingDetailView.as_view(), "code-mapping"),
    # Issue.
    route(rf"{ISSUE}/external-issues", views.ExternalIssueListView.as_view(), "external-issue-list"),
    route(rf"{ISSUE}/external-issues/prefill", views.ExternalIssuePrefillView.as_view(), "external-issue-prefill"),
    route(rf"{ISSUE}/external-issues/(?P<link_id>[0-9]+)", views.ExternalIssueDetailView.as_view(), "external-issue"),
]
