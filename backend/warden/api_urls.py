"""`/api/` routes. Every route accepts an optional trailing slash (APPEND_SLASH is off)."""

from django.http import JsonResponse
from django.urls import include, path, re_path

from accounts import views as auth_views
from ingest import views as ingest_views
from issues import views as issue_views
from orgs import views as org_views

SLUG = r"[-a-zA-Z0-9_]+"
ORG = rf"orgs/(?P<org>{SLUG})"
PROJECT = rf"{ORG}/projects/(?P<project>{SLUG})"
ISSUE = rf"{PROJECT}/issues/(?P<issue_id>[0-9]+)"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


def api_not_found(request, *args, **kwargs):
    return JsonResponse({"detail": "No encontrado."}, status=404)


urlpatterns = [
    # Ingestion (Sentry protocol).
    route(r"(?P<project_id>[0-9]+)/envelope", ingest_views.envelope_view, "ingest-envelope"),
    route(r"(?P<project_id>[0-9]+)/store", ingest_views.store_view, "ingest-store"),
    # Auth.
    route(r"auth/config", auth_views.AuthConfigView.as_view(), "auth-config"),
    route(r"auth/google", auth_views.GoogleLoginView.as_view(), "auth-google"),
    route(r"auth/dev-login", auth_views.DevLoginView.as_view(), "auth-dev-login"),
    route(r"auth/logout", auth_views.LogoutView.as_view(), "auth-logout"),
    route(r"me", auth_views.MeView.as_view(), "me"),
    # Organizations.
    route(r"orgs", org_views.OrgListView.as_view(), "org-list"),
    route(ORG, org_views.OrgDetailView.as_view(), "org-detail"),
    route(rf"{ORG}/members", org_views.MembersView.as_view(), "org-members"),
    route(rf"{ORG}/members/(?P<user_id>[0-9]+)", org_views.MemberDetailView.as_view(), "org-member-detail"),
    route(rf"{ORG}/invitations", org_views.InvitationsView.as_view(), "org-invitations"),
    route(rf"{ORG}/transfer-ownership", org_views.TransferOwnershipView.as_view(), "org-transfer-ownership"),
    route(rf"{ORG}/invitations/(?P<email>[^/]+)", org_views.InvitationDetailView.as_view(), "org-invitation-detail"),
    # Projects.
    route(rf"{ORG}/projects", org_views.ProjectListView.as_view(), "project-list"),
    route(PROJECT, org_views.ProjectDetailView.as_view(), "project-detail"),
    route(rf"{PROJECT}/keys", org_views.KeyListView.as_view(), "project-keys"),
    route(rf"{PROJECT}/keys/(?P<key_id>[0-9]+)", org_views.KeyDetailView.as_view(), "project-key-detail"),
    route(rf"{PROJECT}/environments", org_views.EnvironmentsView.as_view(), "project-environments"),
    route(rf"{PROJECT}/releases", org_views.ReleasesView.as_view(), "project-releases"),
    # Issues and events.
    route(rf"{PROJECT}/issues", issue_views.IssueListView.as_view(), "issue-list"),
    route(ISSUE, issue_views.IssueDetailView.as_view(), "issue-detail"),
    route(rf"{ISSUE}/events", issue_views.IssueEventsView.as_view(), "issue-events"),
    route(rf"{ISSUE}/events/(?P<event_id>[-0-9a-zA-Z]+)", issue_views.EventDetailView.as_view(), "event-detail"),
    path("", include("feedback.urls")),
    path("", include("integrations.urls")),
    re_path(r"", include("alerts.urls")),
    re_path(r"", include("filters.urls")),
    re_path(r"", include("issues.workflow_urls")),  # issues-workflow
    # Feature apps.
    re_path(r"", include("access.urls")),
    path("", include("monitors.urls")),
    re_path(r"", include("privacy.urls")),
    # Releases, API tokens, artifacts / debug files and the Sentry-compatible `/api/0/` namespace.
    re_path(r"", include("apitokens.urls")),
    re_path(r"", include("releases.urls")),
    re_path(r"", include("symbols.urls")),
    re_path(r"", include("sentryapi.urls")),
    re_path(r"", include("replays.urls")),
    path("", include("profiling.urls")),
    re_path(r"", include("performance.urls")),
    re_path(r"", include("logs.urls")),
    re_path(r"", include("servers.urls")),
    re_path(r"", api_not_found),
]
