"""`/api/` routes of the access feature (included from `warden/api_urls.py`)."""

from django.urls import re_path

from . import admin_views, magic, platform_views, policy_views, saml, views

SLUG = r"[-a-zA-Z0-9_]+"
ORG = rf"orgs/(?P<org>{SLUG})"
TEAM = rf"{ORG}/teams/(?P<team>{SLUG})"
PROJECT = rf"{ORG}/projects/(?P<project>{SLUG})"
SAML = rf"auth/saml/(?P<org>{SLUG})"
PORG = rf"platform/organizations/(?P<org>{SLUG})"
PPROJECT = rf"{PORG}/projects/(?P<project>{SLUG})"


def route(pattern: str, view, name: str):
    return re_path(rf"^{pattern}/?$", view, name=name)


urlpatterns = [
    # SAML SSO (plain Django views: the ACS receives a cross-site POST from the IdP).
    route(rf"{SAML}/metadata", saml.metadata_view, "saml-metadata"),
    route(rf"{SAML}/login", saml.login_view, "saml-login"),
    route(rf"{SAML}/acs", saml.acs_view, "saml-acs"),
    route(rf"{SAML}/complete", saml.complete_view, "saml-complete"),
    # Teams and project access.
    route(rf"{ORG}/teams", views.TeamListView.as_view(), "team-list"),
    route(TEAM, views.TeamDetailView.as_view(), "team-detail"),
    route(rf"{TEAM}/members", views.TeamMembersView.as_view(), "team-members"),
    route(rf"{TEAM}/members/(?P<user_id>[0-9]+)", views.TeamMemberDetailView.as_view(), "team-member-detail"),
    route(rf"{TEAM}/projects", views.TeamProjectsView.as_view(), "team-projects"),
    route(rf"{TEAM}/projects/(?P<project>{SLUG})", views.TeamProjectDetailView.as_view(), "team-project-detail"),
    route(rf"{PROJECT}/teams", views.ProjectTeamsView.as_view(), "project-teams"),
    # Security settings and audit log.
    route(rf"{ORG}/security", views.SecurityView.as_view(), "org-security"),
    route(rf"{ORG}/sso", views.SsoView.as_view(), "org-sso"),
    route(rf"{ORG}/scim/token", views.ScimTokenView.as_view(), "org-scim-token"),
    route(rf"{ORG}/audit-log", views.AuditLogView.as_view(), "org-audit-log"),
    # Platform access (Pattern): organization access policy, platform audit log, sign-in links.
    route(rf"{ORG}/access-policy", policy_views.AccessPolicyView.as_view(), "org-access-policy"),
    route(r"platform/audit-log", policy_views.PlatformAuditLogView.as_view(), "platform-audit-log"),
    # Platform administration panel (Pattern admins and data-blind platform managers; supervisors read).
    route(r"platform/organizations", admin_views.OrganizationsView.as_view(), "platform-organizations"),
    route(rf"{PORG}", admin_views.OrganizationDetailView.as_view(), "platform-organization"),
    route(rf"{PORG}/members", admin_views.MembersView.as_view(), "platform-members"),
    route(rf"{PORG}/members/(?P<user_id>[0-9]+)", admin_views.MemberDetailView.as_view(), "platform-member"),
    route(rf"{PORG}/invitations", admin_views.InvitationsView.as_view(), "platform-invitations"),
    route(rf"{PORG}/invitations/(?P<email>[^/]+)", admin_views.InvitationDetailView.as_view(), "platform-invitation"),
    route(rf"{PORG}/projects", admin_views.ProjectsView.as_view(), "platform-projects"),
    route(rf"{PPROJECT}/transfer/preview", admin_views.TransferPreviewView.as_view(), "platform-transfer-preview"),
    route(rf"{PPROJECT}/transfer", admin_views.TransferView.as_view(), "platform-transfer"),
    route(rf"{PORG}/policy", admin_views.PolicyView.as_view(), "platform-policy"),
    route(r"platform/people", admin_views.PeopleView.as_view(), "platform-people"),
    route(r"platform/audit", admin_views.AdminAuditView.as_view(), "platform-admin-audit"),
    route(rf"{PROJECT}/transfer/preview", platform_views.TransferPreviewView.as_view(), "project-transfer-preview"),
    route(rf"{PROJECT}/transfer", platform_views.TransferView.as_view(), "project-transfer"),
    route(r"auth/magic-link", magic.MagicLinkRequestView.as_view(), "auth-magic-link"),
    route(r"auth/magic-link/verify", magic.MagicLinkVerifyView.as_view(), "auth-magic-link-verify"),
]
