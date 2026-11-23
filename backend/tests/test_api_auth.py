from unittest import mock

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from accounts.models import User
from orgs.models import Invitation, Membership, Role

VERIFY = "accounts.views.verify_google_credential"


def claims(email="ana@pattern.pe", verified=True, **extra):
    return {"email": email, "email_verified": verified, "name": "Ana Torres", "picture": "https://x/p.png", **extra}


def test_config_sets_csrf_cookie(api, settings):
    response = api().get("/api/auth/config")
    assert response.status_code == 200
    assert response.json() == {
        "googleClientId": settings.GOOGLE_CLIENT_ID,
        "allowedDomains": ["pattern.pe"],
        "devLogin": False,
        "magicLink": False,
        "openOrgCreation": False,
    }
    assert "csrftoken" in response.cookies


@pytest.mark.django_db
def test_google_login_creates_user_and_session(api):
    client = api()
    with mock.patch(VERIFY, return_value=claims()) as verify:
        response = client.post("/api/auth/google", {"credential": "tok"}, format="json")
    assert response.status_code == 200, response.content
    verify.assert_called_once_with("tok")
    user = response.json()["user"]
    assert user["email"] == "ana@pattern.pe"
    assert user["name"] == "Ana Torres"
    assert user["picture"] == "https://x/p.png"
    me = client.get("/api/me")
    assert me.status_code == 200
    assert me.json()["user"]["id"] == user["id"]


@pytest.mark.django_db
def test_google_login_updates_existing_user(api, make_user):
    make_user("ana@pattern.pe", "Old Name")
    with mock.patch(VERIFY, return_value=claims(email="ANA@pattern.pe")):
        api().post("/api/auth/google", {"credential": "tok"}, format="json")
    assert User.objects.get().name == "Ana Torres"


@pytest.mark.django_db
def test_google_login_rejects_other_domains(api):
    with mock.patch(VERIFY, return_value=claims(email="eve@gmail.com")):
        response = api().post("/api/auth/google", {"credential": "tok"}, format="json")
    assert response.status_code == 403
    assert "pattern.pe" in response.json()["detail"]
    assert not User.objects.exists()


@pytest.mark.django_db
def test_google_login_requires_verified_email(api):
    with mock.patch(VERIFY, return_value=claims(verified=False)):
        response = api().post("/api/auth/google", {"credential": "tok"}, format="json")
    assert response.status_code == 403


@pytest.mark.django_db
def test_google_login_invalid_token(api):
    with mock.patch(VERIFY, side_effect=ValueError("Token expired")):
        response = api().post("/api/auth/google", {"credential": "tok"}, format="json")
    assert response.status_code == 401
    assert response.json()["detail"]


@pytest.mark.django_db
def test_google_login_missing_credential(api):
    response = api().post("/api/auth/google", {}, format="json")
    assert response.status_code == 400
    assert response.json()["detail"]


@pytest.mark.django_db
def test_google_login_unreachable_google_is_503(api):
    # Exercises the real google-auth verifier with the network transport stubbed out.
    from google.auth.exceptions import TransportError

    with mock.patch("google.auth.transport.requests.Request.__call__", side_effect=TransportError("offline")):
        response = api().post("/api/auth/google", {"credential": "not-a-jwt"}, format="json")
    assert response.status_code == 503
    assert response.json()["detail"]


@override_settings(ALLOWED_EMAIL_DOMAINS=[])
@pytest.mark.django_db
def test_any_domain_when_allowlist_empty(api):
    with mock.patch(VERIFY, return_value=claims(email="eve@gmail.com")):
        assert api().post("/api/auth/google", {"credential": "tok"}, format="json").status_code == 200


@pytest.mark.django_db
def test_invitations_auto_accepted_on_login(api, org, owner):
    Invitation.objects.create(organization=org, email="ana@pattern.pe", role=Role.ADMIN, invited_by=owner)
    client = api()
    with mock.patch(VERIFY, return_value=claims()):
        client.post("/api/auth/google", {"credential": "tok"}, format="json")
    user = User.objects.get(email="ana@pattern.pe")
    assert Membership.objects.get(organization=org, user=user).role == Role.ADMIN
    assert not Invitation.objects.exists()
    orgs = client.get("/api/me").json()["organizations"]
    assert orgs == [{"slug": org.slug, "name": org.name, "role": "admin", "platform": None}]


@pytest.mark.django_db
def test_login_requires_csrf_token():
    client = APIClient(enforce_csrf_checks=True)
    with mock.patch(VERIFY, return_value=claims()):
        response = client.post("/api/auth/google", {"credential": "tok"}, format="json")
        assert response.status_code == 403
        client.get("/api/auth/config")
        token = client.cookies["csrftoken"].value
        response = client.post("/api/auth/google", {"credential": "tok"}, format="json", HTTP_X_CSRFTOKEN=token)
        assert response.status_code == 200


@pytest.mark.django_db
def test_authenticated_unsafe_requests_require_csrf(owner, org):
    client = APIClient(enforce_csrf_checks=True)
    client.force_login(owner)
    assert client.patch(f"/api/orgs/{org.slug}", {"name": "X"}, format="json").status_code == 403
    client.get("/api/auth/config")
    token = client.cookies["csrftoken"].value
    response = client.patch(f"/api/orgs/{org.slug}", {"name": "X"}, format="json", HTTP_X_CSRFTOKEN=token)
    assert response.status_code == 200


@pytest.mark.django_db
def test_dev_login_disabled_by_default(api):
    response = api().post("/api/auth/dev-login", {"email": "dev@pattern.pe"}, format="json")
    assert response.status_code == 404


@pytest.mark.django_db
@override_settings(WARDEN_DEV_LOGIN=True, DEBUG=False)
def test_dev_login_requires_debug(api):
    response = api().post("/api/auth/dev-login", {"email": "dev@pattern.pe"}, format="json")
    assert response.status_code == 404


@pytest.mark.django_db
@override_settings(WARDEN_DEV_LOGIN=True, DEBUG=True)
def test_dev_login_enabled(api):
    client = api()
    response = client.post("/api/auth/dev-login", {"email": "Dev@pattern.pe", "name": "Dev"}, format="json")
    assert response.status_code == 200
    assert response.json()["user"]["email"] == "dev@pattern.pe"
    assert client.get("/api/me").status_code == 200
    bad = client.post("/api/auth/dev-login", {"email": "x@evil.com"}, format="json")
    assert bad.status_code == 403


@pytest.mark.django_db
def test_logout(api, owner):
    client = api(owner)
    assert client.get("/api/me").status_code == 200
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/me").status_code == 401


@pytest.mark.django_db
def test_anonymous_gets_401_json(api):
    response = api().get("/api/me")
    assert response.status_code == 401
    assert response.json()["detail"]


@pytest.mark.django_db
def test_unknown_api_route_is_json_404(api, owner):
    response = api(owner).get("/api/does-not-exist")
    assert response.status_code == 404
    assert response.json() == {"detail": "No encontrado."}
