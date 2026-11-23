"""API tokens: creation (shown once, hashed), revocation, last use, Bearer auth and scopes."""

import base64
import json
from datetime import timedelta

import pytest
from django.utils import timezone

from apitokens.models import OrgAuthToken, UserApiToken
from apitokens.tokens import expand_scopes, hash_token
from orgs.models import Organization

pytestmark = pytest.mark.usefixtures("warden_files")


# --- personal tokens (web API) ----------------------------------------------------------------


def test_create_personal_token_is_shown_once_and_stored_hashed(api, member):
    client = api(member)
    response = client.post(
        "/api/me/api-tokens", {"name": "Mi CLI", "scopes": ["project:releases", "org:read"]}, format="json"
    )
    assert response.status_code == 201
    body = response.json()
    raw = body["token"]
    assert raw.startswith("sntryu_") and len(raw) == 7 + 64
    assert body["scopes"] == ["org:read", "project:releases"]
    assert body["tokenLastChars"] == raw[-4:]
    token = UserApiToken.objects.get(user=member)
    assert token.token_hash == hash_token(raw) and raw not in token.token_hash
    listing = client.get("/api/me/api-tokens").json()
    assert "token" not in listing["tokens"][0]
    assert "project:releases" in listing["availableScopes"]


def test_personal_token_invalid_scope_and_expiry(api, member):
    client = api(member)
    assert client.post("/api/me/api-tokens", {"name": "x", "scopes": ["org:admin"]}, format="json").status_code == 400
    response = client.post("/api/me/api-tokens", {"name": "x", "expiresInDays": 30}, format="json")
    assert response.status_code == 201
    assert response.json()["expiresAt"] is not None


def test_revoke_personal_token_only_own(api, member, admin_user, make_token, bearer):
    raw = make_token(user=member)
    token = UserApiToken.objects.get(user=member)
    assert api(admin_user).delete(f"/api/me/api-tokens/{token.pk}").status_code == 404
    assert api(member).delete(f"/api/me/api-tokens/{token.pk}").status_code == 204
    assert bearer(raw).get("/api/0/").status_code == 401


def test_personal_tokens_require_login(api):
    assert api().get("/api/me/api-tokens").status_code == 401


# --- organization tokens (web API) ------------------------------------------------------------


def test_org_token_crud_requires_admin(api, org, admin_user, member):
    assert api(member).get(f"/api/orgs/{org.slug}/auth-tokens").status_code == 403
    assert api(member).post(f"/api/orgs/{org.slug}/auth-tokens", {"name": "CI"}, format="json").status_code == 403
    response = api(admin_user).post(f"/api/orgs/{org.slug}/auth-tokens", {"name": "CI"}, format="json")
    assert response.status_code == 201
    body = response.json()
    assert body["scopes"] == ["org:ci"] and body["createdBy"]["email"] == admin_user.email
    raw = body["token"]
    prefix, payload, secret = raw.split("_")
    assert prefix == "sntrys"
    decoded = json.loads(base64.b64decode(payload))
    assert decoded["org"] == org.slug and decoded["url"] == "https://warden.example.com"
    assert len(base64.b64decode(secret + "=" * (-len(secret) % 4))) == 32
    listing = api(admin_user).get(f"/api/orgs/{org.slug}/auth-tokens").json()
    assert [t["name"] for t in listing] == ["CI"] and "token" not in listing[0]
    token_id = listing[0]["id"]
    assert api(member).delete(f"/api/orgs/{org.slug}/auth-tokens/{token_id}").status_code == 403
    assert api(admin_user).delete(f"/api/orgs/{org.slug}/auth-tokens/{token_id}").status_code == 204
    assert not OrgAuthToken.objects.exists()


def test_token_create_and_revoke_are_audited_without_token_values(api, org, admin_user, member):
    from access.models import AuditLogEntry

    created = api(admin_user).post(f"/api/orgs/{org.slug}/auth-tokens", {"name": "CI"}, format="json").json()
    api(admin_user).delete(f"/api/orgs/{org.slug}/auth-tokens/{created['id']}")
    personal = api(member).post("/api/me/api-tokens", {"name": "Mi CLI"}, format="json").json()
    api(member).delete(f"/api/me/api-tokens/{personal['id']}")
    entries = list(AuditLogEntry.objects.filter(organization=org).order_by("id"))
    assert [(e.action, e.target_label) for e in entries] == [
        ("auth_token.create", "CI"),
        ("auth_token.revoke", "CI"),
        ("api_token.create", "Mi CLI"),
        ("api_token.revoke", "Mi CLI"),
    ]
    assert entries[0].actor == admin_user and entries[2].actor == member
    dumped = json.dumps([[e.target_id, e.target_label, e.data] for e in entries])
    assert created["token"] not in dumped and personal["token"] not in dumped


def test_org_tokens_are_404_for_outsiders(api, org, outsider):
    assert api(outsider).get(f"/api/orgs/{org.slug}/auth-tokens").status_code == 404


# --- bearer authentication --------------------------------------------------------------------


def test_bearer_auth_info_for_user_and_org_tokens(org, member, make_token, bearer):
    user_raw = make_token(user=member, scopes=["org:read"])
    body = bearer(user_raw).get("/api/0/").json()
    assert body["user"]["email"] == member.email and body["auth"]["scopes"] == ["org:read"]
    org_raw = make_token(org=org)
    body = bearer(org_raw).get("/api/0/").json()
    assert body["user"] is None and body["auth"]["scopes"] == ["org:ci"]


def test_bearer_rejects_unknown_expired_and_missing_tokens(api, member, make_token, bearer):
    assert bearer("sntryu_" + "0" * 64).get("/api/0/").status_code == 401
    raw = make_token(user=member, expires_at=timezone.now() - timedelta(days=1))
    assert bearer(raw).get("/api/0/").status_code == 401
    response = api().get("/api/0/")
    assert response.status_code in (401, 403)
    assert "detail" in response.json()
    # Session cookies are not accepted by the token API.
    assert api(member).get("/api/0/").status_code in (401, 403)


def test_last_used_is_recorded(org, member, make_token, bearer):
    raw = make_token(user=member)
    assert UserApiToken.objects.get().last_used_at is None
    bearer(raw).get("/api/0/")
    assert UserApiToken.objects.get().last_used_at is not None
    org_raw = make_token(org=org)
    bearer(org_raw).get("/api/0/organizations/")
    assert OrgAuthToken.objects.get().last_used_at is not None


def test_scopes_are_enforced(org, member, project, make_token, bearer):
    read_only = bearer(make_token(user=member, scopes=["org:read", "project:read"]))
    assert read_only.get(f"/api/0/organizations/{org.slug}/projects/").status_code == 200
    response = read_only.post(
        f"/api/0/organizations/{org.slug}/releases/", {"version": "1.0", "projects": [project.slug]}, format="json"
    )
    assert response.status_code == 403
    assert "project:releases" in response.json()["detail"]
    writer = bearer(make_token(user=member, scopes=["project:write"]))  # implies project:releases
    response = writer.post(
        f"/api/0/organizations/{org.slug}/releases/", {"version": "1.0", "projects": [project.slug]}, format="json"
    )
    assert response.status_code == 201


def test_org_token_is_limited_to_its_org_and_ci_scopes(org, project, make_token, bearer):
    other = Organization.objects.create(name="Other")
    client = bearer(make_token(org=org))
    assert client.get(f"/api/0/organizations/{other.slug}/").status_code == 404
    assert client.get(f"/api/0/organizations/{org.slug}/").status_code == 200
    assert [o["slug"] for o in client.get("/api/0/organizations/").json()] == [org.slug]
    # org:ci does not grant event access.
    assert client.get(f"/api/0/projects/{org.slug}/{project.slug}/issues/").status_code == 403


def test_user_token_needs_membership(org, outsider, make_token, bearer):
    client = bearer(make_token(user=outsider, scopes=["org:read"]))
    assert client.get(f"/api/0/organizations/{org.slug}/").status_code == 404
    assert client.get("/api/0/organizations/").json() == []


def test_scope_implications():
    assert {"project:read", "project:releases"} <= expand_scopes(["org:ci"])
    assert "project:releases" in expand_scopes(["project:admin"])
    assert "event:write" not in expand_scopes(["event:read"])


def test_management_command_creates_tokens(org, member, capsys):
    from django.core.management import call_command

    call_command("warden_token", org=org.slug, name="ci")
    raw = capsys.readouterr().out.strip()
    assert raw.startswith("sntrys_") and OrgAuthToken.objects.filter(token_hash=hash_token(raw)).exists()
    call_command("warden_token", user=member.email, scopes="org:read")
    raw = capsys.readouterr().out.strip()
    assert UserApiToken.objects.get(token_hash=hash_token(raw)).scopes == ["org:read"]
