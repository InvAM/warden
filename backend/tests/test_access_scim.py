"""Access feature: SCIM 2.0 provisioning (token management + every endpoint)."""

import json

import pytest
from django.test import Client

from access.models import AuditLogEntry, SamlConfig, ScimConfig, ScimIdentity
from accounts.models import User
from orgs.models import Invitation, Membership, Organization, Role, Team, TeamMembership

SCIM_JSON = "application/scim+json"
USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Group"
PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"


@pytest.fixture
def scim_token(api, org, owner):
    response = api(owner).post(f"/api/orgs/{org.slug}/scim/token", format="json")
    assert response.status_code == 201
    return response.json()["token"]


class Scim:
    def __init__(self, org_slug: str, token: str | None):
        self.client = Client()
        self.base = f"/scim/v2/{org_slug}"
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def _send(self, method, path, body=None, **params):
        kwargs = {"headers": self.headers}
        if body is not None:
            kwargs.update(data=json.dumps(body), content_type=SCIM_JSON)
        elif params:
            kwargs["data"] = params
        return getattr(self.client, method)(f"{self.base}{path}", **kwargs)

    def get(self, path, **params):
        return self._send("get", path, **params)

    def post(self, path, body):
        return self._send("post", path, body)

    def put(self, path, body):
        return self._send("put", path, body)

    def patch(self, path, operations):
        return self._send("patch", path, {"schemas": [PATCH_SCHEMA], "Operations": operations})

    def delete(self, path):
        return self._send("delete", path)


@pytest.fixture
def scim(org, scim_token):
    return Scim(org.slug, scim_token)


def assert_error(response, status, scim_type=None):
    assert response.status_code == status, response.content
    assert response["Content-Type"] == SCIM_JSON
    body = response.json()
    assert body["schemas"] == [ERROR_SCHEMA] and body["status"] == str(status) and body["detail"]
    if scim_type:
        assert body["scimType"] == scim_type


# --- token management -------------------------------------------------------------------------


def test_token_is_shown_once_and_stored_hashed(api, org, owner, admin_user):
    url = f"/api/orgs/{org.slug}/scim/token"
    assert api(admin_user).post(url, format="json").status_code == 403
    response = api(owner).post(url, format="json")
    token = response.json()["token"]
    assert token.startswith("wscim_") and len(token) > 40
    config = ScimConfig.objects.get()
    assert token not in config.token_hash and len(config.token_hash) == 64
    assert response.json()["tokenHint"] == f"wscim_…{token[-4:]}"
    assert response.json()["baseUrl"] == "https://warden.example.com/scim/v2/pattern"
    security = api(owner).get(f"/api/orgs/{org.slug}/security").json()
    assert security["scim"]["enabled"] and "token" not in security["scim"]
    assert token not in json.dumps(security)
    entry = AuditLogEntry.objects.get(action="scim.token_rotate")
    assert token not in json.dumps(entry.data)


def test_rotation_invalidates_old_token(api, org, owner, scim_token):
    assert Scim(org.slug, scim_token).get("/Users").status_code == 200
    new_token = api(owner).post(f"/api/orgs/{org.slug}/scim/token", format="json").json()["token"]
    assert_error(Scim(org.slug, scim_token).get("/Users"), 401)
    assert Scim(org.slug, new_token).get("/Users").status_code == 200
    assert api(owner).delete(f"/api/orgs/{org.slug}/scim/token").status_code == 204
    assert_error(Scim(org.slug, new_token).get("/Users"), 401)
    assert AuditLogEntry.objects.filter(action="scim.token_revoke").count() == 1


# --- authentication ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/Users", "/Users/1", "/Groups", "/Groups/1", "/ServiceProviderConfig", "/Schemas", "/ResourceTypes"]
)
def test_auth_failures(org, owner, scim_token, path):
    assert_error(Scim(org.slug, None).get(path), 401)
    response = Scim(org.slug, "wscim_wrong").get(path)
    assert_error(response, 401)
    assert response["WWW-Authenticate"].startswith("Bearer")
    basic = Client().get(f"/scim/v2/{org.slug}{path}", headers={"Authorization": f"Basic {scim_token}"})
    assert_error(basic, 401)


def test_token_of_another_org_is_rejected(api, org, scim_token, make_user):
    other = Organization.objects.create(name="Other")
    assert_error(Scim(other.slug, scim_token).get("/Users"), 401)
    assert_error(Scim("does-not-exist", scim_token).get("/Users"), 401)


def test_session_does_not_authenticate_scim(api, org, owner, scim_token):
    client = Client()
    client.force_login(owner)
    assert_error(client.get(f"/scim/v2/{org.slug}/Users"), 401)


def test_last_used_is_recorded(org, scim):
    assert ScimConfig.objects.get().last_used_at is None
    scim.get("/Users")
    assert ScimConfig.objects.get().last_used_at is not None


# --- discovery --------------------------------------------------------------------------------


def test_discovery_endpoints(scim):
    spc = scim.get("/ServiceProviderConfig")
    assert spc.status_code == 200 and spc["Content-Type"] == SCIM_JSON
    data = spc.json()
    assert data["patch"]["supported"] is True and data["bulk"]["supported"] is False
    assert data["authenticationSchemes"][0]["type"] == "oauthbearertoken"

    schemas = scim.get("/Schemas").json()
    assert schemas["totalResults"] == 2 and {s["id"] for s in schemas["Resources"]} == {USER_SCHEMA, GROUP_SCHEMA}
    assert scim.get(f"/Schemas/{USER_SCHEMA}").json()["name"] == "User"
    assert_error(scim.get("/Schemas/urn:nope"), 404)

    types = scim.get("/ResourceTypes").json()
    assert {t["endpoint"] for t in types["Resources"]} == {"/Users", "/Groups"}
    assert scim.get("/ResourceTypes/Group").json()["schema"] == GROUP_SCHEMA
    assert_error(scim.get("/ResourceTypes/Nope"), 404)
    assert_error(scim.get("/Nope"), 404)
    assert_error(scim._send("post", "/ServiceProviderConfig", {}), 405)


# --- users ------------------------------------------------------------------------------------


def test_list_users_and_filter(org, owner, member, admin_user, scim):
    data = scim.get("/Users").json()
    assert data["schemas"] == ["urn:ietf:params:scim:api:messages:2.0:ListResponse"]
    assert data["totalResults"] == 3 and data["startIndex"] == 1 and data["itemsPerPage"] == 3
    user = next(u for u in data["Resources"] if u["userName"] == member.email)
    assert user == {
        "schemas": [USER_SCHEMA],
        "id": str(member.pk),
        "userName": member.email,
        "name": {"formatted": "Max Member", "givenName": "Max", "familyName": "Member"},
        "displayName": "Max Member",
        "emails": [{"value": member.email, "type": "work", "primary": True}],
        "active": True,
        "groups": [],
        "meta": {
            "resourceType": "User",
            "created": user["meta"]["created"],
            "lastModified": user["meta"]["lastModified"],
            "location": f"https://warden.example.com/scim/v2/pattern/Users/{member.pk}",
        },
    }
    filtered = scim.get("/Users", filter='userName eq "MEMBER@pattern.pe"').json()
    assert [u["id"] for u in filtered["Resources"]] == [str(member.pk)]
    assert scim.get("/Users", filter='userName eq "nobody@pattern.pe"').json()["totalResults"] == 0
    by_email = scim.get("/Users", filter='emails[type eq "work"].value eq "member@pattern.pe"').json()
    assert by_email["totalResults"] == 1
    assert_error(scim.get("/Users", filter='title co "x"'), 400, "invalidFilter")
    assert_error(scim.get("/Users", filter='title eq "x"'), 400, "invalidFilter")


def test_users_pagination(org, owner, make_user, scim):
    for i in range(5):
        Membership.objects.create(organization=org, user=make_user(f"u{i}@pattern.pe"), role=Role.MEMBER)
    page = scim.get("/Users", startIndex=2, count=2).json()
    assert page["totalResults"] == 6 and page["startIndex"] == 2 and page["itemsPerPage"] == 2
    all_ids = [u["id"] for u in scim.get("/Users").json()["Resources"]]
    assert [u["id"] for u in page["Resources"]] == all_ids[1:3]
    assert scim.get("/Users", count=0).json()["Resources"] == []
    assert_error(scim.get("/Users", startIndex="x"), 400, "invalidValue")


def test_users_of_other_orgs_are_invisible(org, owner, scim, make_user):
    other = Organization.objects.create(name="Other")
    stranger = make_user("stranger@pattern.pe")
    Membership.objects.create(organization=other, user=stranger, role=Role.MEMBER)
    assert scim.get("/Users", filter='userName eq "stranger@pattern.pe"').json()["totalResults"] == 0
    assert_error(scim.get(f"/Users/{stranger.pk}"), 404)
    assert_error(scim.patch(f"/Users/{stranger.pk}", [{"op": "replace", "path": "active", "value": False}]), 404)
    assert_error(scim.delete(f"/Users/{stranger.pk}"), 404)
    assert_error(scim.get("/Users/abc"), 404)


def test_create_user(org, owner, scim):
    body = {
        "schemas": [USER_SCHEMA],
        "userName": "Nuevo@Pattern.pe",
        "externalId": "00u1abc",
        "name": {"givenName": "Nuevo", "familyName": "Usuario"},
        "emails": [{"value": "nuevo@pattern.pe", "primary": True}],
        "active": True,
    }
    response = scim.post("/Users", body)
    assert response.status_code == 201, response.content
    data = response.json()
    user = User.objects.get(email="nuevo@pattern.pe")
    assert data["id"] == str(user.pk) and data["externalId"] == "00u1abc" and data["active"] is True
    assert response["Location"] == data["meta"]["location"]
    assert user.name == "Nuevo Usuario"
    assert Membership.objects.get(organization=org, user=user).role == Role.MEMBER
    entry = AuditLogEntry.objects.get(action="member.add")
    assert entry.actor is None and entry.data == {"role": "member", "via": "scim"}
    assert scim.get("/Users", filter='externalId eq "00u1abc"').json()["totalResults"] == 1

    assert_error(scim.post("/Users", body), 409, "uniqueness")
    assert_error(scim.post("/Users", {"userName": "bad"}), 400, "invalidValue")
    assert_error(scim.post("/Users", {"userName": "x@gmail.com"}), 400, "invalidValue")
    bad_json = scim.client.post(f"{scim.base}/Users", data="{", content_type=SCIM_JSON, headers=scim.headers)
    assert_error(bad_json, 400, "invalidSyntax")


def test_create_user_uses_sso_default_role_and_invitation(org, owner, scim):
    SamlConfig.objects.create(organization=org, default_role=Role.ADMIN)
    scim.post("/Users", {"userName": "a@pattern.pe"})
    assert Membership.objects.get(user__email="a@pattern.pe").role == Role.ADMIN
    Invitation.objects.create(organization=org, email="b@pattern.pe", role=Role.MEMBER)
    scim.post("/Users", {"userName": "b@pattern.pe"})
    assert Membership.objects.get(user__email="b@pattern.pe").role == Role.MEMBER
    assert not Invitation.objects.exists()


def test_create_inactive_user_and_existing_account(org, owner, make_user, scim):
    response = scim.post("/Users", {"userName": "later@pattern.pe", "active": False})
    assert response.status_code == 201 and response.json()["active"] is False
    assert not Membership.objects.filter(user__email="later@pattern.pe").exists()
    # A Warden account that is not in the organization yet is linked, not duplicated.
    existing = make_user("existing@pattern.pe", "Existing Person")
    response = scim.post("/Users", {"userName": "existing@pattern.pe", "displayName": "Other Name"})
    assert response.status_code == 201 and response.json()["id"] == str(existing.pk)
    existing.refresh_from_db()
    assert existing.name == "Other Name"


def test_get_user(org, member, scim):
    assert scim.get(f"/Users/{member.pk}").json()["userName"] == member.email


def test_deactivate_and_reactivate_with_patch(org, owner, member, scim):
    team = Team.objects.create(organization=org, name="Core")
    TeamMembership.objects.create(team=team, user=member)
    response = scim.patch(f"/Users/{member.pk}", [{"op": "replace", "path": "active", "value": False}])
    assert response.status_code == 200 and response.json()["active"] is False
    assert not Membership.objects.filter(organization=org, user=member).exists()
    assert not TeamMembership.objects.exists()
    # Still visible to the IdP while deactivated.
    assert scim.get(f"/Users/{member.pk}").json()["active"] is False
    assert scim.get("/Users", filter=f'userName eq "{member.email}"').json()["totalResults"] == 1
    # Azure AD style: no path, string booleans.
    response = scim.patch(f"/Users/{member.pk}", [{"op": "Replace", "value": {"active": "True"}}])
    assert response.json()["active"] is True
    assert Membership.objects.get(organization=org, user=member).role == Role.MEMBER
    logged = AuditLogEntry.objects.filter(action__startswith="member.").order_by("id").values_list("action", flat=True)
    assert list(logged) == ["member.remove", "member.add"]


def test_patch_user_attributes(org, member, scim):
    response = scim.patch(
        f"/Users/{member.pk}",
        [
            {"op": "replace", "path": "name.givenName", "value": "Maximo"},
            {"op": "add", "path": "externalId", "value": "ext-9"},
            {"op": "replace", "path": 'emails[type eq "work"].value', "value": member.email},
        ],
    )
    assert response.status_code == 200
    assert response.json()["name"]["formatted"] == "Maximo Member" and response.json()["externalId"] == "ext-9"
    response = scim.patch(f"/Users/{member.pk}", [{"op": "remove", "path": "externalId"}])
    assert "externalId" not in response.json()
    assert_error(
        scim.patch(f"/Users/{member.pk}", [{"op": "replace", "path": "userName", "value": "x@pattern.pe"}]),
        400,
        "mutability",
    )
    assert_error(scim.patch(f"/Users/{member.pk}", [{"op": "move", "path": "active"}]), 400, "invalidSyntax")
    assert_error(scim._send("patch", f"/Users/{member.pk}", {"Operations": []}), 400, "invalidSyntax")
    assert_error(scim.patch(f"/Users/{member.pk}", [{"op": "replace", "path": "active", "value": "maybe"}]), 400)


def test_name_of_shared_accounts_is_not_changed(org, member, scim):
    other = Organization.objects.create(name="Other")
    Membership.objects.create(organization=other, user=member, role=Role.MEMBER)
    scim.patch(f"/Users/{member.pk}", [{"op": "replace", "path": "displayName", "value": "Hijacked"}])
    member.refresh_from_db()
    assert member.name == "Max Member"


def test_put_user(org, member, scim):
    body = {"userName": member.email, "externalId": "e1", "name": {"formatted": "Max M."}, "active": False}
    response = scim.put(f"/Users/{member.pk}", body)
    assert response.status_code == 200
    assert response.json()["externalId"] == "e1" and response.json()["active"] is False
    member.refresh_from_db()
    assert member.name == "Max M."
    assert_error(scim.put(f"/Users/{member.pk}", {"userName": "other@pattern.pe"}), 400, "mutability")


def test_owners_cannot_be_deactivated(org, owner, scim):
    assert_error(scim.patch(f"/Users/{owner.pk}", [{"op": "replace", "path": "active", "value": False}]), 400)
    assert_error(scim.delete(f"/Users/{owner.pk}"), 400, "mutability")
    assert Membership.objects.filter(user=owner, role=Role.OWNER).exists()


def test_delete_user(org, member, scim):
    scim.patch(f"/Users/{member.pk}", [{"op": "replace", "path": "externalId", "value": "x"}])
    assert ScimIdentity.objects.filter(user=member).exists()
    response = scim.delete(f"/Users/{member.pk}")
    assert response.status_code == 204
    assert not Membership.objects.filter(organization=org, user=member).exists()
    assert not ScimIdentity.objects.exists()
    assert User.objects.filter(pk=member.pk).exists()  # the account itself is kept
    assert_error(scim.get(f"/Users/{member.pk}"), 404)


# --- groups -----------------------------------------------------------------------------------


def test_group_lifecycle(org, owner, member, admin_user, scim):
    response = scim.post(
        "/Groups",
        {
            "schemas": [GROUP_SCHEMA],
            "displayName": "Ingeniería",
            "externalId": "g-1",
            "members": [{"value": str(member.pk)}],
        },
    )
    assert response.status_code == 201, response.content
    group = response.json()
    team = Team.objects.get()
    assert group["id"] == str(team.pk) and team.name == "Ingeniería" and team.external_id == "g-1"
    assert group["members"] == [
        {
            "value": str(member.pk),
            "display": member.email,
            "$ref": f"https://warden.example.com/scim/v2/pattern/Users/{member.pk}",
        }
    ]
    assert response["Location"].endswith(f"/Groups/{team.pk}")
    assert_error(scim.post("/Groups", {"displayName": "ingeniería"}), 409, "uniqueness")
    assert_error(scim.post("/Groups", {"displayName": ""}), 400)

    listing = scim.get("/Groups", filter='displayName eq "Ingeniería"').json()
    assert listing["totalResults"] == 1
    assert "members" not in scim.get("/Groups", excludedAttributes="members").json()["Resources"][0]
    assert scim.get(f"/Groups/{team.pk}").json()["displayName"] == "Ingeniería"
    assert scim.get(f"/Users/{member.pk}").json()["groups"][0]["value"] == str(team.pk)

    # Okta style add / remove.
    scim.patch(f"/Groups/{team.pk}", [{"op": "add", "path": "members", "value": [{"value": str(admin_user.pk)}]}])
    assert set(team.memberships.values_list("user_id", flat=True)) == {member.pk, admin_user.pk}
    scim.patch(f"/Groups/{team.pk}", [{"op": "remove", "path": f'members[value eq "{member.pk}"]'}])
    assert set(team.memberships.values_list("user_id", flat=True)) == {admin_user.pk}
    # Azure style remove with value list, rename without path.
    scim.patch(f"/Groups/{team.pk}", [{"op": "remove", "path": "members", "value": [{"value": str(admin_user.pk)}]}])
    response = scim.patch(f"/Groups/{team.pk}", [{"op": "replace", "value": {"displayName": "Plataforma"}}])
    assert response.json()["displayName"] == "Plataforma" and response.json()["members"] == []
    # Replace members.
    response = scim.patch(
        f"/Groups/{team.pk}", [{"op": "replace", "path": "members", "value": [{"value": str(owner.pk)}]}]
    )
    assert [m["value"] for m in response.json()["members"]] == [str(owner.pk)]

    assert_error(scim.patch(f"/Groups/{team.pk}", [{"op": "add", "path": "members", "value": [{"value": "999"}]}]), 400)
    assert_error(scim.patch(f"/Groups/{team.pk}", [{"op": "add", "path": "foo", "value": 1}]), 400, "invalidPath")
    assert scim.delete(f"/Groups/{team.pk}").status_code == 204
    assert not Team.objects.exists()
    assert_error(scim.get(f"/Groups/{team.pk}"), 404)
    logged = set(AuditLogEntry.objects.values_list("action", flat=True))
    assert {"team.create", "team.member_add", "team.member_remove", "team.rename", "team.delete"} <= logged


def test_put_group(org, member, owner, scim):
    team = Team.objects.create(organization=org, name="Core")
    TeamMembership.objects.create(team=team, user=member)
    response = scim.put(
        f"/Groups/{team.pk}", {"displayName": "Core 2", "externalId": "x", "members": [{"value": str(owner.pk)}]}
    )
    assert response.status_code == 200
    assert response.json()["displayName"] == "Core 2" and [m["value"] for m in response.json()["members"]] == [
        str(owner.pk)
    ]


def test_inactive_users_are_not_added_to_groups(org, member, scim):
    scim.patch(f"/Users/{member.pk}", [{"op": "replace", "path": "active", "value": False}])
    team = Team.objects.create(organization=org, name="Core")
    response = scim.patch(
        f"/Groups/{team.pk}", [{"op": "add", "path": "members", "value": [{"value": str(member.pk)}]}]
    )
    assert response.status_code == 200 and response.json()["members"] == []


def test_groups_pagination_and_other_orgs(org, scim):
    other = Organization.objects.create(name="Other")
    hidden = Team.objects.create(organization=other, name="Hidden")
    for name in ("A", "B", "C"):
        Team.objects.create(organization=org, name=name)
    page = scim.get("/Groups", startIndex=3, count=5).json()
    assert page["totalResults"] == 3 and [g["displayName"] for g in page["Resources"]] == ["C"]
    assert_error(scim.get(f"/Groups/{hidden.pk}"), 404)
    assert_error(scim.delete(f"/Groups/{hidden.pk}"), 404)
