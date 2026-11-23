"""Access feature: teams, team membership, project access and `open_membership` visibility."""

import pytest

from alerts.models import Notification, NotificationKind
from alerts.senders import email_recipients
from ingest.processing import process_event
from orgs.models import Membership, Organization, Role, Team, TeamMembership, TeamRole
from orgs.services import create_project, members_with_project_access

from .conftest import exception_event, make_envelope
from .test_api_permissions import ENDPOINTS, RANK, _fill

PROJECT_ENDPOINTS = [e for e in ENDPOINTS if "{project}" in e[1]]


@pytest.fixture
def closed_world(org, owner, admin_user, member, make_user, project):
    """Closed org: `member` is in team "Backend" (access to `project`); `loner` is in no team."""
    org.open_membership = False
    org.save()
    loner = make_user("loner@pattern.pe", "Lola Loner")
    Membership.objects.create(organization=org, user=loner, role=Role.MEMBER)
    team = Team.objects.create(organization=org, name="Backend")
    team.projects.add(project)
    TeamMembership.objects.create(team=team, user=member)
    other = create_project(org, "Secret", "python")
    target = make_user("target@pattern.pe")
    Membership.objects.create(organization=org, user=target, role=Role.MEMBER)
    issue_id = process_event(project, exception_event()).issue_id
    return {
        "team": team,
        "other": other,
        "loner": loner,
        "ids": {
            "org": org.slug,
            "project": project.slug,
            "key": project.keys.first().pk,
            "issue": issue_id,
            "target": target.pk,
        },
    }


def _call(client, method, path, payload, ids):
    kwargs = {"format": "json"}
    if payload is not None:
        kwargs["data"] = _fill(payload, ids)
    return getattr(client, method)(_fill(path, ids), **kwargs)


# --- visibility matrix ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "min_role", "payload"), PROJECT_ENDPOINTS, ids=[f"{e[0]} {e[1]}" for e in PROJECT_ENDPOINTS]
)
def test_member_outside_teams_gets_404_everywhere(api, closed_world, method, path, min_role, payload):
    response = _call(api(closed_world["loner"]), method, path, payload, closed_world["ids"])
    assert response.status_code == 404, response.content
    assert isinstance(response.json()["detail"], str)


@pytest.mark.parametrize("role", ["member", "admin", "owner"])
@pytest.mark.parametrize(
    ("method", "path", "min_role", "payload"), PROJECT_ENDPOINTS, ids=[f"{e[0]} {e[1]}" for e in PROJECT_ENDPOINTS]
)
def test_team_member_and_admins_keep_normal_permissions(
    api, closed_world, member, admin_user, owner, role, method, path, min_role, payload
):
    user = {"member": member, "admin": admin_user, "owner": owner}[role]
    response = _call(api(user), method, path, payload, closed_world["ids"])
    expected = {403} if RANK[role] < RANK[min_role] else {200, 201, 202, 204}
    assert response.status_code in expected, (role, method, path, response.status_code, response.content)


def test_project_list_is_filtered(api, org, closed_world, member, admin_user, project):
    other = closed_world["other"]
    slugs = lambda user: {p["slug"] for p in api(user).get(f"/api/orgs/{org.slug}/projects").json()}  # noqa: E731
    assert slugs(member) == {project.slug}
    assert slugs(closed_world["loner"]) == set()
    assert slugs(admin_user) == {project.slug, other.slug}
    assert api(member).get(f"/api/orgs/{org.slug}/projects/{other.slug}").status_code == 404
    assert api(admin_user).get(f"/api/orgs/{org.slug}/projects/{other.slug}").status_code == 200


def test_open_membership_shows_everything(api, org, closed_world, project):
    org.open_membership = True
    org.save()
    loner = closed_world["loner"]
    slugs = {p["slug"] for p in api(loner).get(f"/api/orgs/{org.slug}/projects").json()}
    assert slugs == {project.slug, closed_world["other"].slug}
    assert api(loner).get(f"/api/orgs/{org.slug}/projects/{project.slug}/issues").status_code == 200


def test_access_follows_team_changes(api, org, closed_world, project):
    loner, team = closed_world["loner"], closed_world["team"]
    url = f"/api/orgs/{org.slug}/projects/{project.slug}"
    assert api(loner).get(url).status_code == 404
    TeamMembership.objects.create(team=team, user=loner)
    assert api(loner).get(url).status_code == 200
    team.projects.remove(project)
    assert api(loner).get(url).status_code == 404


def test_ingestion_ignores_visibility(org, closed_world, client):
    other = closed_world["other"]
    key = other.keys.first().public_key
    response = client.post(
        f"/api/{other.pk}/envelope/",
        data=make_envelope([exception_event()]),
        content_type="application/x-sentry-envelope",
        HTTP_X_SENTRY_AUTH=f"Sentry sentry_key={key}, sentry_version=7",
    )
    assert response.status_code == 200


def test_alert_all_members_only_reaches_people_with_access(org, closed_world, member, admin_user, owner, project):
    notification = Notification.objects.create(project=closed_world["other"], kind=NotificationKind.TEST)
    recipients = email_recipients(notification, {"type": "email", "target": "all_members"})
    assert member.email not in recipients and closed_world["loner"].email not in recipients
    assert {admin_user.email, owner.email} <= set(recipients)
    emails = set(members_with_project_access(project).values_list("user__email", flat=True))
    assert member.email in emails and closed_world["loner"].email not in emails


# --- teams API --------------------------------------------------------------------------------


def test_team_crud_by_admin(api, org, admin_user, member):
    client = api(admin_user)
    response = client.post(f"/api/orgs/{org.slug}/teams", {"name": "Plataforma Web"}, format="json")
    assert response.status_code == 201
    data = response.json()
    assert data["slug"] == "plataforma-web" and data["members"] == [] and data["projects"] == []
    assert set(data) >= {"id", "slug", "name", "memberCount", "projectCount", "createdAt", "myRole", "externalId"}
    assert client.post(f"/api/orgs/{org.slug}/teams", {"name": "plataforma web"}, format="json").status_code == 409

    listing = api(member).get(f"/api/orgs/{org.slug}/teams").json()
    assert [t["slug"] for t in listing] == ["plataforma-web"]
    assert listing[0]["memberCount"] == 0 and listing[0]["myRole"] is None

    renamed = client.patch(f"/api/orgs/{org.slug}/teams/plataforma-web", {"name": "Web"}, format="json")
    assert renamed.status_code == 200 and renamed.json()["name"] == "Web" and renamed.json()["slug"] == "plataforma-web"
    assert client.delete(f"/api/orgs/{org.slug}/teams/plataforma-web").status_code == 204
    assert not Team.objects.exists()
    assert client.get(f"/api/orgs/{org.slug}/teams/plataforma-web").status_code == 404


@pytest.mark.parametrize(
    ("method", "suffix", "payload"),
    [
        ("post", "", {"name": "Nuevo"}),
        ("patch", "/core", {"name": "Core 2"}),
        ("delete", "/core", None),
        ("post", "/core/projects", {"project": "backend"}),
        ("delete", "/core/projects/backend", None),
    ],
)
def test_team_admin_only_endpoints(api, org, owner, admin_user, member, outsider, project, method, suffix, payload):
    def fresh():
        Team.objects.filter(organization=org).delete()
        team = Team.objects.create(organization=org, name="Core")
        team.projects.add(project)
        TeamMembership.objects.create(team=team, user=member, role=TeamRole.ADMIN)

    url = f"/api/orgs/{org.slug}/teams{suffix}"
    for user, expected in [(None, 401), (outsider, 404), (member, 403), (admin_user, None), (owner, None)]:
        fresh()
        if suffix.endswith("/projects"):
            Team.objects.get(slug="core").projects.clear()
        response = getattr(api(user), method)(url, payload, format="json")
        if expected is None:
            assert response.status_code in {200, 201, 204}, (user, response.content)
        else:
            assert response.status_code == expected, (user, response.content)


def test_team_membership_management(api, org, owner, admin_user, member, make_user):
    team = Team.objects.create(organization=org, name="Core")
    other = make_user("other@pattern.pe")
    Membership.objects.create(organization=org, user=other, role=Role.MEMBER)
    base = f"/api/orgs/{org.slug}/teams/core/members"

    # Plain members cannot manage the team.
    assert api(member).post(base, {"userId": other.pk}, format="json").status_code == 403
    # Org admins can.
    response = api(admin_user).post(base, {"userId": member.pk, "role": "admin"}, format="json")
    assert response.status_code == 201
    assert response.json()["members"][0] == {
        "userId": member.pk,
        "email": member.email,
        "name": "Max Member",
        "picture": None,
        "role": "admin",
        "orgRole": "member",
        "joinedAt": response.json()["members"][0]["joinedAt"],
    }
    assert api(admin_user).post(base, {"userId": member.pk}, format="json").status_code == 409
    # A team admin manages the team's members.
    assert api(member).post(base, {"userId": other.pk}, format="json").status_code == 201
    assert api(member).patch(f"{base}/{other.pk}", {"role": "admin"}, format="json").json()["members"][1]["role"] == (
        "admin"
    )
    assert api(member).delete(f"{base}/{other.pk}").status_code == 204
    # Only organization members can join.
    outsider = make_user("x@pattern.pe")
    assert api(owner).post(base, {"userId": outsider.pk}, format="json").status_code == 400
    assert api(owner).delete(f"{base}/{outsider.pk}").status_code == 404
    # Team members (not admins) may leave but not remove others.
    TeamMembership.objects.create(team=team, user=other)
    assert api(other).delete(f"{base}/{member.pk}").status_code == 403
    assert api(other).patch(f"{base}/{other.pk}", {"role": "admin"}, format="json").status_code == 403
    assert api(other).delete(f"{base}/{other.pk}").status_code == 204
    assert api(member).get(f"/api/orgs/{org.slug}/teams/core").json()["myRole"] == "admin"


def test_team_projects(api, org, admin_user, member, project):
    Team.objects.create(organization=org, name="Core")
    base = f"/api/orgs/{org.slug}/teams/core/projects"
    response = api(admin_user).post(base, {"project": project.slug}, format="json")
    assert response.status_code == 201
    assert response.json()["projects"] == [
        {"id": project.pk, "slug": "backend", "name": "Backend", "platform": "django"}
    ]
    assert api(admin_user).post(base, {"project": project.slug}, format="json").status_code == 409
    assert api(admin_user).post(base, {"project": "nope"}, format="json").status_code == 404

    teams = api(member).get(f"/api/orgs/{org.slug}/projects/{project.slug}/teams").json()
    assert teams["openMembership"] is True
    assert [t["slug"] for t in teams["teams"]] == ["core"] and teams["teams"][0]["projectCount"] == 1

    assert api(admin_user).delete(f"{base}/{project.slug}").status_code == 204
    assert api(admin_user).delete(f"{base}/{project.slug}").status_code == 404


def test_team_detail_hides_invisible_projects(api, org, closed_world, member, project):
    team = closed_world["team"]
    team.projects.add(closed_world["other"])
    loner_view = api(closed_world["loner"]).get(f"/api/orgs/{org.slug}/teams/{team.slug}").json()
    assert loner_view["projects"] == []
    member_view = api(member).get(f"/api/orgs/{org.slug}/teams/{team.slug}").json()
    assert {p["slug"] for p in member_view["projects"]} == {project.slug, closed_world["other"].slug}


def test_leaving_org_removes_team_memberships(api, org, member):
    team = Team.objects.create(organization=org, name="Core")
    TeamMembership.objects.create(team=team, user=member)
    other_org = Organization.objects.create(name="Other")
    Membership.objects.create(organization=other_org, user=member, role=Role.MEMBER)
    other_team = Team.objects.create(organization=other_org, name="Core")
    TeamMembership.objects.create(team=other_team, user=member)
    assert api(member).delete(f"/api/orgs/{org.slug}/members/{member.pk}").status_code == 204
    assert list(TeamMembership.objects.values_list("team_id", flat=True)) == [other_team.pk]


def test_teams_of_other_orgs_are_invisible(api, org, owner, make_user):
    other_org = Organization.objects.create(name="Other")
    Team.objects.create(organization=other_org, name="Hidden")
    assert api(owner).get(f"/api/orgs/{org.slug}/teams/hidden").status_code == 404
    assert api(owner).get(f"/api/orgs/{other_org.slug}/teams").status_code == 404


def test_security_open_membership_toggle(api, org, owner, admin_user, member):
    url = f"/api/orgs/{org.slug}/security"
    assert api(member).get(url).status_code == 403
    assert api(member).patch(url, {"openMembership": False}, format="json").status_code == 403
    response = api(admin_user).patch(url, {"openMembership": False}, format="json")
    assert response.status_code == 200 and response.json()["openMembership"] is False
    org.refresh_from_db()
    assert org.open_membership is False
    assert response.json()["canManageIdentity"] is False
    assert api(owner).get(url).json()["canManageIdentity"] is True
