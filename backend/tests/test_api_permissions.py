import pytest

from access.models import PlatformRole
from ingest.processing import process_event
from orgs.models import Invitation, Membership, Organization, Project, Role

from .conftest import exception_event

ROLES = ["anonymous", "outsider", "viewer", "member", "admin", "owner", "supervisor", "pattern_admin"]
RANK = {"member": 1, "admin": 2, "owner": 3, "platform": 4, "pattern_admin": 4}
# Read-only roles: like a member for GET, 403 for every write.
READ_ONLY = {"viewer", "supervisor"}

# (method, path template, minimum role, payload)
ENDPOINTS = [
    ("get", "/api/orgs/{org}", "member", None),
    ("patch", "/api/orgs/{org}", "admin", {"name": "Renamed"}),
    ("delete", "/api/orgs/{org}", "platform", None),
    ("get", "/api/orgs/{org}/members", "member", None),
    ("post", "/api/orgs/{org}/invitations", "admin", {"email": "new@pattern.pe", "role": "member"}),
    ("delete", "/api/orgs/{org}/invitations/pending@pattern.pe", "admin", None),
    ("patch", "/api/orgs/{org}/members/{target}", "admin", {"role": "admin"}),
    ("delete", "/api/orgs/{org}/members/{target}", "admin", None),
    ("get", "/api/orgs/{org}/projects", "member", None),
    ("post", "/api/orgs/{org}/projects", "admin", {"name": "Web", "platform": "react"}),
    ("get", "/api/orgs/{org}/projects/{project}", "member", None),
    ("patch", "/api/orgs/{org}/projects/{project}", "admin", {"name": "Backend 2"}),
    ("delete", "/api/orgs/{org}/projects/{project}", "platform", None),
    ("get", "/api/orgs/{org}/projects/{project}/keys", "member", None),
    ("post", "/api/orgs/{org}/projects/{project}/keys", "admin", {"label": "CI"}),
    ("patch", "/api/orgs/{org}/projects/{project}/keys/{key}", "admin", {"active": False}),
    ("delete", "/api/orgs/{org}/projects/{project}/keys/{key}", "admin", None),
    ("get", "/api/orgs/{org}/projects/{project}/environments", "member", None),
    ("get", "/api/orgs/{org}/projects/{project}/releases", "member", None),
    ("get", "/api/orgs/{org}/projects/{project}/issues", "member", None),
    ("patch", "/api/orgs/{org}/projects/{project}/issues", "member", {"ids": ["{issue}"], "status": "resolved"}),
    ("get", "/api/orgs/{org}/projects/{project}/issues/{issue}", "member", None),
    ("patch", "/api/orgs/{org}/projects/{project}/issues/{issue}", "member", {"status": "ignored"}),
    ("delete", "/api/orgs/{org}/projects/{project}/issues/{issue}", "platform", None),
    ("get", "/api/orgs/{org}/projects/{project}/issues/{issue}/events", "member", None),
    ("get", "/api/orgs/{org}/projects/{project}/issues/{issue}/events/latest", "member", None),
]


@pytest.fixture
def world(org, owner, admin_user, member, outsider, project, make_user):
    target = make_user("target@pattern.pe")
    Membership.objects.create(organization=org, user=target, role=Role.MEMBER)
    Invitation.objects.create(organization=org, email="pending@pattern.pe", role=Role.MEMBER)
    viewer = make_user("viewer@pattern.pe")
    Membership.objects.create(organization=org, user=viewer, role=Role.VIEWER)
    supervisor = make_user("supervisor@pattern.pe")
    PlatformRole.objects.create(user=supervisor, role="supervisor")
    pattern_admin = make_user("platform@pattern.pe")
    PlatformRole.objects.create(user=pattern_admin, role="admin")
    issue_id = process_event(project, exception_event()).issue_id
    return {
        "users": {
            "outsider": outsider,
            "viewer": viewer,
            "member": member,
            "admin": admin_user,
            "owner": owner,
            "supervisor": supervisor,
            "pattern_admin": pattern_admin,
        },
        "ids": {
            "org": org.slug,
            "project": project.slug,
            "key": project.keys.first().pk,
            "issue": issue_id,
            "target": target.pk,
        },
    }


def _fill(value, ids):
    if isinstance(value, str):
        if value.startswith("{") and value.endswith("}") and value[1:-1] in ids:
            return ids[value[1:-1]]
        return value.format(**ids)
    if isinstance(value, list):
        return [_fill(v, ids) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, ids) for k, v in value.items()}
    return value


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(
    ("method", "path", "min_role", "payload"), ENDPOINTS, ids=[f"{e[0]} {e[1]}" for e in ENDPOINTS]
)
def test_permission_matrix(api, world, role, method, path, min_role, payload):
    ids = world["ids"]
    client = api(world["users"].get(role))
    url = _fill(path, ids)
    kwargs = {"format": "json"}
    if payload is not None:
        kwargs["data"] = _fill(payload, ids)
    response = getattr(client, method)(url, **kwargs)

    if role == "anonymous":
        expected = {401}
    elif role == "outsider":
        expected = {404}
    elif role in READ_ONLY:
        expected = {200} if method == "get" and min_role == "member" else {403}
    elif RANK[role] < RANK[min_role]:
        expected = {403}
    else:
        expected = {200, 201, 202, 204}
    assert response.status_code in expected, (role, method, url, response.status_code, response.content)
    if response.status_code >= 400:
        assert isinstance(response.json().get("detail"), str)


def test_create_org_makes_creator_owner(api, outsider, settings):
    settings.WARDEN_OPEN_ORG_CREATION = True
    response = api(outsider).post("/api/orgs", {"name": "Acme Labs"}, format="json")
    assert response.status_code == 201
    assert response.json() == {
        "slug": "acme-labs",
        "name": "Acme Labs",
        "role": "owner",
        "platform": None,
        "managedByPattern": True,
    }
    assert Membership.objects.get(user=outsider).role == Role.OWNER


def test_org_slug_is_unique_and_not_reserved(api, outsider, settings):
    settings.WARDEN_OPEN_ORG_CREATION = True
    client = api(outsider)
    assert client.post("/api/orgs", {"name": "Acme"}, format="json").json()["slug"] == "acme"
    assert client.post("/api/orgs", {"name": "Acme"}, format="json").json()["slug"] == "acme-2"
    assert client.post("/api/orgs", {"name": "Login"}, format="json").json()["slug"] == "login-2"


def test_only_owner_invites_owners(api, org, owner, admin_user):
    payload = {"email": "boss@pattern.pe", "role": "owner"}
    assert api(admin_user).post(f"/api/orgs/{org.slug}/invitations", payload, format="json").status_code == 403
    response = api(owner).post(f"/api/orgs/{org.slug}/invitations", payload, format="json")
    assert response.status_code == 201
    assert response.json() == {
        "invitation": {
            "email": "boss@pattern.pe",
            "role": "owner",
            "createdAt": response.json()["invitation"]["createdAt"],
            "isExternal": False,
            "provider": None,
            "expiresAt": None,
            "platformManaged": False,
        }
    }


def test_invite_existing_user_creates_membership(api, org, owner, outsider):
    response = api(owner).post(
        f"/api/orgs/{org.slug}/invitations", {"email": outsider.email, "role": "member"}, format="json"
    )
    assert response.status_code == 201
    member = response.json()["member"]
    assert member["userId"] == outsider.pk and member["role"] == "member" and member["email"] == outsider.email
    again = api(owner).post(
        f"/api/orgs/{org.slug}/invitations", {"email": outsider.email, "role": "member"}, format="json"
    )
    assert again.status_code == 409


def test_invitation_skips_the_domain_gate(api, org, owner):
    """An explicit invitation lets anyone in, whatever ALLOWED_EMAIL_DOMAINS says."""
    response = api(owner).post(
        f"/api/orgs/{org.slug}/invitations", {"email": "x@gmail.com", "role": "member"}, format="json"
    )
    assert response.status_code == 201
    assert Invitation.objects.filter(email="x@gmail.com").exists()


def test_duplicate_invitation_conflict(api, org, owner):
    client = api(owner)
    payload = {"email": "new@pattern.pe", "role": "member"}
    assert client.post(f"/api/orgs/{org.slug}/invitations", payload, format="json").status_code == 201
    assert client.post(f"/api/orgs/{org.slug}/invitations", payload, format="json").status_code == 409


def test_members_listing_shape(api, org, owner, member):
    Invitation.objects.create(organization=org, email="p@pattern.pe", role=Role.MEMBER)
    data = api(member).get(f"/api/orgs/{org.slug}/members").json()
    assert {m["email"] for m in data["members"]} == {owner.email, member.email}
    first = data["members"][0]
    access = {"isExternal", "provider", "expiresAt", "platformManaged"}
    assert set(first) == {"userId", "email", "name", "picture", "role", "joinedAt", "expired", *access}
    assert data["invitations"][0]["email"] == "p@pattern.pe"
    assert set(data["invitations"][0]) == {"email", "role", "createdAt", *access}
    assert data["managedByPattern"] is True and data["platform"] == []


def test_admin_cannot_touch_owners(api, org, owner, admin_user):
    client = api(admin_user)
    assert (
        client.patch(f"/api/orgs/{org.slug}/members/{owner.pk}", {"role": "member"}, format="json").status_code == 403
    )
    assert (
        client.patch(f"/api/orgs/{org.slug}/members/{admin_user.pk}", {"role": "owner"}, format="json").status_code
        == 403
    )
    assert client.delete(f"/api/orgs/{org.slug}/members/{owner.pk}").status_code == 403


def test_last_owner_cannot_leave_or_be_demoted(api, org, owner, make_user):
    client = api(owner)
    assert client.patch(f"/api/orgs/{org.slug}/members/{owner.pk}", {"role": "admin"}, format="json").status_code == 400
    assert client.delete(f"/api/orgs/{org.slug}/members/{owner.pk}").status_code == 400
    second = make_user("second@pattern.pe")
    Membership.objects.create(organization=org, user=second, role=Role.OWNER)
    assert client.patch(f"/api/orgs/{org.slug}/members/{owner.pk}", {"role": "admin"}, format="json").status_code == 200
    assert Membership.objects.get(user=owner).role == Role.ADMIN


def test_member_can_leave(api, org, member):
    assert api(member).delete(f"/api/orgs/{org.slug}/members/{member.pk}").status_code == 204
    assert not Membership.objects.filter(user=member).exists()


def test_member_cannot_remove_others(api, org, member, admin_user):
    assert api(member).delete(f"/api/orgs/{org.slug}/members/{admin_user.pk}").status_code == 403


def test_only_pattern_deletes_org(api, org, owner, pattern_admin):
    assert api(owner).delete(f"/api/orgs/{org.slug}").status_code == 403
    assert api(pattern_admin).delete(f"/api/orgs/{org.slug}").status_code == 204
    assert not Organization.objects.exists()


def test_project_lifecycle(api, org, admin_user):
    client = api(admin_user)
    response = client.post(f"/api/orgs/{org.slug}/projects", {"name": "Web App", "platform": "react"}, format="json")
    assert response.status_code == 201
    data = response.json()
    assert data["slug"] == "web-app" and data["platform"] == "react"
    assert data["dsn"].startswith("https://") and data["dsn"].endswith(f"@warden.example.com/{data['id']}")
    assert data["series24h"] == [0] * 24 and data["unresolvedCount"] == 0 and data["events24h"] == 0
    project = Project.objects.get(pk=data["id"])
    assert project.keys.get().label == "Default"
    assert project.alert_rules.get().conditions == [{"type": "first_seen"}, {"type": "regression"}]

    bad = client.post(f"/api/orgs/{org.slug}/projects", {"name": "X", "platform": "cobol"}, format="json")
    assert bad.status_code == 400

    keys = client.get(f"/api/orgs/{org.slug}/projects/web-app/keys").json()
    assert set(keys[0]) == {"id", "label", "publicKey", "dsn", "active", "createdAt"}
    client.patch(f"/api/orgs/{org.slug}/projects/web-app/keys/{keys[0]['id']}", {"active": False}, format="json")
    assert client.get(f"/api/orgs/{org.slug}/projects/web-app").json()["dsn"] is None
