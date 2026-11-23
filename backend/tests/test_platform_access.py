"""Platform access model: Pattern runs Warden (platform roles), clients own their organizations.

See docs/ACCESS.md. Covers read-only roles on every endpoint, Pattern admin/supervisor, protected Pattern seats,
reserved actions, the retention minimum, expiry, invitations and organization domains, sign-in links, the
append-only audit log and ownership transfer.
"""

from datetime import timedelta
from unittest import mock

import pytest
from django.core import mail
from django.core.management import call_command
from django.urls import NoReverseMatch, get_resolver, reverse
from django.urls.resolvers import URLResolver
from django.utils import timezone

from access.jobs import expire_memberships
from access.magic import hash_token
from access.models import AuditLogEntry, MagicLink, PlatformRole
from accounts.models import User
from ingest.processing import process_event
from orgs.models import Invitation, Membership, Organization, Role, Team
from warden.api import READ_ONLY_WRITES

from .conftest import exception_event

pytestmark = pytest.mark.django_db

VERIFY = "accounts.views.verify_google_credential"
UNSAFE = ("post", "put", "patch", "delete")


def google_claims(email: str) -> dict:
    return {"email": email, "email_verified": True, "name": "Persona Cliente", "picture": ""}


@pytest.fixture
def viewer(org, make_user):
    user = make_user("viewer@pattern.pe", "Vera Viewer")
    Membership.objects.create(organization=org, user=user, role=Role.VIEWER)
    return user


@pytest.fixture
def client_org(make_user):
    """PepitoStore: a client organization with its own owner (not Pattern)."""
    organization = Organization.objects.create(name="PepitoStore")
    owner = make_user("juan@pepitostore.com", "Juan Pepito")
    Membership.objects.create(organization=organization, user=owner, role=Role.OWNER)
    organization.client_owner = owner
    return organization


@pytest.fixture
def pattern_seat(client_org, make_user):
    """A Pattern developer inside the client organization: a protected (platform-managed) seat."""
    user = make_user("dev@pattern.pe", "Dana Dev")
    Membership.objects.create(
        organization=client_org,
        user=user,
        role=Role.MEMBER,
        is_external=True,
        provider="Pattern",
        platform_managed=True,
    )
    return user


# --- read-only roles on every endpoint ---------------------------------------------------------


def _walk(patterns, prefix=""):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _walk(pattern.url_patterns, prefix)
        else:
            yield pattern


def _org_routes():
    """(url name, view class, regex groups) of every web-API route under an organization."""
    for pattern in _walk(get_resolver().url_patterns):
        groups = set(pattern.pattern.regex.groupindex)
        name = pattern.name or ""
        view = getattr(pattern.callback, "view_class", None) or getattr(pattern.callback, "cls", None)
        if "org" not in groups or view is None or name.startswith(("v0-", "scim-", "saml-", "platform-")):
            continue
        yield name, view, groups


def _url(name: str, groups: set[str], ids: dict) -> str:
    for filler in ("1", "x", "0" * 32):
        try:
            return reverse(name, kwargs={group: ids.get(group, filler) for group in groups})
        except NoReverseMatch:
            continue
    raise AssertionError(f"cannot build a URL for {name}")


@pytest.fixture
def sweep_ids(org, project):
    team = Team.objects.create(organization=org, name="Core")
    return {"org": org.slug, "project": project.slug, "team": team.slug}


@pytest.mark.parametrize("who", ["viewer", "pattern_supervisor"])
def test_read_only_roles_get_403_on_every_write(request, api, sweep_ids, who):
    user = request.getfixturevalue(who)
    client = api(user)
    checked = 0
    unexpected = []
    for name, view, groups in _org_routes():
        for method in UNSAFE:
            if not hasattr(view, method) or method.upper() in READ_ONLY_WRITES.get(name, set()):
                continue
            url = _url(name, groups, sweep_ids)
            response = getattr(client, method)(url, {}, format="json")
            checked += 1
            if response.status_code != 403:
                unexpected.append((name, method, url, response.status_code))
    assert checked > 90
    assert unexpected == []


def test_viewer_reads_like_a_member(api, org, project, viewer):
    client = api(viewer)
    assert client.get(f"/api/orgs/{org.slug}/projects").status_code == 200
    assert client.get(f"/api/orgs/{org.slug}/projects/{project.slug}/issues").status_code == 200
    assert client.get(f"/api/orgs/{org.slug}/audit-log").status_code == 403  # admins only
    assert client.patch(f"/api/orgs/{org.slug}/projects/{project.slug}", {"name": "x"}, format="json").json() == {
        "detail": "Tu rol es de solo lectura."
    }


def test_viewer_may_leave_and_keep_own_preferences(api, org, project, viewer, owner):
    client = api(viewer)
    assert client.delete(f"/api/orgs/{org.slug}/members/{owner.pk}").status_code == 403
    assert client.delete(f"/api/orgs/{org.slug}/members/{viewer.pk}").status_code == 204


def test_viewer_personal_token_only_reads(org, viewer, make_token, bearer):
    raw = make_token(user=viewer, scopes=["org:read", "project:read", "project:releases", "project:write"])
    client = bearer(raw)
    assert client.get(f"/api/0/organizations/{org.slug}/releases/").status_code == 200
    response = client.post(f"/api/0/organizations/{org.slug}/releases/", {"version": "1.0"}, format="json")
    assert response.status_code == 403


# --- Pattern platform roles --------------------------------------------------------------------


def test_supervisor_reads_every_org_including_admin_pages(api, client_org, pattern_supervisor):
    client = api(pattern_supervisor)
    slugs = {o["slug"]: o for o in client.get("/api/orgs").json()}
    assert slugs[client_org.slug]["role"] == "viewer" and slugs[client_org.slug]["platform"] == "supervisor"
    assert client.get(f"/api/orgs/{client_org.slug}/audit-log").status_code == 200
    assert client.get(f"/api/orgs/{client_org.slug}/security").status_code == 200
    assert client.patch(f"/api/orgs/{client_org.slug}", {"name": "X"}, format="json").status_code == 403
    client.get(f"/api/orgs/{client_org.slug}/members")
    # Audited once per session and organization.
    seen = AuditLogEntry.objects.filter(organization=client_org, action="platform.supervisor_access")
    assert seen.count() == 1 and seen.get().actor_platform == "supervisor"


def test_pattern_admin_acts_as_owner_and_is_audited(api, client_org, project, pattern_admin):
    project.organization = client_org
    project.save(update_fields=["organization"])
    client = api(pattern_admin)
    me = client.get("/api/me").json()
    assert me["user"]["platformRole"] == "admin"
    assert {o["slug"]: o["role"] for o in me["organizations"]}[client_org.slug] == "owner"
    response = client.patch(f"/api/orgs/{client_org.slug}", {"name": "Pepito Store"}, format="json")
    assert response.status_code == 200 and response.json()["platform"] == "admin"
    entry = AuditLogEntry.objects.get(organization=client_org, action="org.rename")
    assert entry.actor_platform == "admin"
    # Endpoints without their own audit entry still leave one for Pattern.
    issue_id = process_event(project, exception_event()).issue_id
    url = f"/api/orgs/{client_org.slug}/projects/{project.slug}/issues/{issue_id}"
    assert client.patch(url, {"status": "resolved"}, format="json").status_code == 200
    generic = AuditLogEntry.objects.get(organization=client_org, action="platform.action")
    assert generic.data == {"method": "PATCH", "path": url, "status": 200} and generic.actor_platform == "admin"
    # The client's own actions do not get the generic entry.
    api(client_org.client_owner).patch(url, {"status": "unresolved"}, format="json")
    assert AuditLogEntry.objects.filter(action="platform.action").count() == 1
    assert not Membership.objects.filter(user=pattern_admin).exists()


def test_members_list_shows_pattern_read_only(api, client_org, pattern_admin, pattern_supervisor):
    data = api(client_org.client_owner).get(f"/api/orgs/{client_org.slug}/members").json()
    assert {p["email"]: p["platformRole"] for p in data["platform"]} == {
        pattern_admin.email: "admin",
        pattern_supervisor.email: "supervisor",
    }
    client_org.managed_by_pattern = False
    client_org.save()
    assert api(client_org.client_owner).get(f"/api/orgs/{client_org.slug}/members").json()["platform"] == []


def test_platform_role_command_and_audit(api, make_user, pattern_admin):
    make_user("nuevo@pattern.pe")
    call_command("warden_platform_role", "grant", "nuevo@pattern.pe", "supervisor")
    assert PlatformRole.objects.get(user__email="nuevo@pattern.pe").role == "supervisor"
    call_command("warden_platform_role", "revoke", "nuevo@pattern.pe")
    assert not PlatformRole.objects.filter(user__email="nuevo@pattern.pe").exists()
    actions = [e["action"] for e in api(pattern_admin).get("/api/platform/audit-log").json()["results"]]
    assert actions == ["platform.role_revoke", "platform.role_grant"]
    assert api(make_user("otro@pattern.pe")).get("/api/platform/audit-log").status_code == 404


# --- organizations: creation, protected seats, owners ------------------------------------------


def test_only_pattern_admin_creates_orgs(api, outsider, pattern_admin):
    assert api(outsider).post("/api/orgs", {"name": "Acme"}, format="json").status_code == 403
    response = api(pattern_admin).post(
        "/api/orgs", {"name": "PepitoStore", "ownerEmail": "juan@pepitostore.com"}, format="json"
    )
    assert response.status_code == 201
    organization = Organization.objects.get(slug="pepitostore")
    assert not organization.memberships.exists()
    invitation = Invitation.objects.get(organization=organization)
    assert invitation.email == "juan@pepitostore.com" and invitation.role == Role.OWNER
    assert AuditLogEntry.objects.filter(organization=organization, action="org.create").exists()


def test_client_owner_cannot_touch_pattern_seats(api, client_org, pattern_seat, pattern_admin):
    owner = api(client_org.client_owner)
    url = f"/api/orgs/{client_org.slug}/members/{pattern_seat.pk}"
    assert owner.patch(url, {"role": "viewer"}, format="json").status_code == 403
    assert owner.patch(url, {"expiresAt": None}, format="json").status_code == 403
    assert owner.delete(url).status_code == 403
    payload = {"email": "otro@pattern.pe", "role": "member", "platformManaged": True}
    assert owner.post(f"/api/orgs/{client_org.slug}/invitations", payload, format="json").status_code == 403
    # A Pattern admin manages them.
    assert api(pattern_admin).patch(url, {"role": "viewer"}, format="json").status_code == 200
    entry = AuditLogEntry.objects.get(organization=client_org, action="member.role")
    assert entry.actor_platform == "admin"
    assert api(pattern_admin).delete(url).status_code == 204


def test_owner_marks_external_people_with_expiry(api, client_org, make_user):
    vendor = make_user("ana@agencia.pe")
    Membership.objects.create(organization=client_org, user=vendor, role=Role.MEMBER)
    expires = (timezone.now() + timedelta(days=30)).isoformat()
    url = f"/api/orgs/{client_org.slug}/members/{vendor.pk}"
    body = {"isExternal": True, "provider": "Agencia", "expiresAt": expires}
    response = api(client_org.client_owner).patch(url, body, format="json")
    assert response.status_code == 200
    data = response.json()
    assert data["isExternal"] is True and data["provider"] == "Agencia" and data["expiresAt"]
    assert AuditLogEntry.objects.filter(organization=client_org, action="member.access").exists()
    past = (timezone.now() - timedelta(days=1)).isoformat()
    assert api(client_org.client_owner).patch(url, {"expiresAt": past}, format="json").status_code == 400


def test_last_client_owner_stays_even_with_pattern_owner(api, client_org, make_user, pattern_admin):
    pattern_owner = make_user("lead@pattern.pe")
    Membership.objects.create(
        organization=client_org, user=pattern_owner, role=Role.OWNER, is_external=True, platform_managed=True
    )
    owner = client_org.client_owner
    url = f"/api/orgs/{client_org.slug}/members/{owner.pk}"
    assert api(owner).patch(url, {"role": "admin"}, format="json").status_code == 400
    assert api(owner).delete(url).status_code == 400
    assert api(pattern_admin).delete(url).status_code == 400


def test_admin_cannot_change_an_owners_access(api, client_org, make_user):
    admin = make_user("admin@pepitostore.com")
    Membership.objects.create(organization=client_org, user=admin, role=Role.ADMIN)
    second_owner = make_user("socia@pepitostore.com")
    Membership.objects.create(organization=client_org, user=second_owner, role=Role.OWNER)
    url = f"/api/orgs/{client_org.slug}/members/{second_owner.pk}"
    expires = (timezone.now() + timedelta(days=1)).isoformat()
    for body in ({"expiresAt": expires}, {"isExternal": True}):
        assert api(admin).patch(url, body, format="json").status_code == 403
    membership = Membership.objects.get(organization=client_org, user=second_owner)
    assert membership.expires_at is None and membership.is_external is False


def test_last_client_owner_cannot_get_an_expiry(api, client_org):
    owner = client_org.client_owner
    url = f"/api/orgs/{client_org.slug}/members/{owner.pk}"
    expires = (timezone.now() + timedelta(days=30)).isoformat()
    assert api(owner).patch(url, {"expiresAt": expires}, format="json").status_code == 400
    assert Membership.objects.get(organization=client_org, user=owner).expires_at is None


def test_transfer_ownership(api, client_org, make_user, pattern_seat):
    owner = client_org.client_owner
    heir = make_user("maria@pepitostore.com")
    Membership.objects.create(organization=client_org, user=heir, role=Role.MEMBER)
    url = f"/api/orgs/{client_org.slug}/transfer-ownership"
    assert api(owner).post(url, {"userId": pattern_seat.pk}, format="json").status_code == 400
    assert api(heir).post(url, {"userId": heir.pk}, format="json").status_code == 403
    response = api(owner).post(url, {"userId": heir.pk}, format="json")
    assert response.status_code == 200 and response.json()["role"] == "owner"
    assert Membership.objects.get(organization=client_org, user=owner).role == Role.ADMIN
    assert Membership.objects.get(organization=client_org, user=pattern_seat).role == Role.MEMBER
    assert AuditLogEntry.objects.filter(organization=client_org, action="org.transfer_ownership").exists()


# --- reserved actions and the retention minimum ------------------------------------------------


def test_client_owner_cannot_delete_or_purge(api, org, owner, project):
    client = api(owner)
    assert client.delete(f"/api/orgs/{org.slug}").json()["code"] == "reserved_to_platform"
    assert client.delete(f"/api/orgs/{org.slug}/projects/{project.slug}").status_code == 403
    body = {"from": "2026-01-01T00:00:00Z", "to": "2026-01-02T00:00:00Z", "confirm": project.slug, "kinds": []}
    assert (
        client.post(f"/api/orgs/{org.slug}/projects/{project.slug}/privacy/purges", body, format="json").status_code
        == 403
    )


def test_retention_minimum(api, org, owner, project, pattern_admin):
    url = f"/api/orgs/{org.slug}/projects/{project.slug}/logs/settings"
    assert api(owner).put(url, {"retentionDays": 7}, format="json").status_code == 400
    assert api(owner).put(url, {"retentionDays": 30}, format="json").status_code == 200
    assert api(pattern_admin).put(url, {"retentionDays": 7}, format="json").status_code == 200
    policy = f"/api/orgs/{org.slug}/access-policy"
    assert api(owner).put(policy, {"minRetentionDays": 3}, format="json").status_code == 403
    assert api(pattern_admin).put(policy, {"minRetentionDays": 3}, format="json").status_code == 200
    assert api(owner).put(url, {"retentionDays": 3}, format="json").status_code == 200
    entry = AuditLogEntry.objects.get(organization=org, action="org.min_retention")
    assert entry.data == {"from": None, "to": 3} and entry.actor_platform == "admin"


def test_managed_by_pattern_only_by_pattern(api, org, owner, pattern_admin):
    policy = f"/api/orgs/{org.slug}/access-policy"
    assert api(owner).get(policy).json()["managedByPattern"] is True
    assert api(owner).put(policy, {"managedByPattern": False}, format="json").status_code == 403
    assert (
        api(pattern_admin).put(policy, {"managedByPattern": False}, format="json").json()["managedByPattern"] is False
    )


def test_audit_log_is_append_only(api, org, owner, pattern_admin):
    url = f"/api/orgs/{org.slug}/audit-log"
    for client in (api(owner), api(pattern_admin)):
        assert client.delete(url).status_code == 405
        assert client.put(url, {}, format="json").status_code == 405
        assert client.patch(url, {}, format="json").status_code == 405
    from access.admin import AuditLogEntryAdmin

    assert AuditLogEntryAdmin.has_delete_permission(None, None) is False


# --- expiry ------------------------------------------------------------------------------------


def test_expired_membership_stops_access_and_is_removed(api, client_org, make_user):
    temp = make_user("temporal@agencia.pe")
    membership = Membership.objects.create(
        organization=client_org, user=temp, role=Role.MEMBER, expires_at=timezone.now() + timedelta(hours=1)
    )
    url = f"/api/orgs/{client_org.slug}/projects"
    assert api(temp).get(url).status_code == 200
    Membership.objects.filter(pk=membership.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
    assert api(temp).get(url).status_code == 404
    assert client_org.slug not in [o["slug"] for o in api(temp).get("/api/orgs").json()]
    assert expire_memberships() == 1
    assert not Membership.objects.filter(pk=membership.pk).exists()
    assert AuditLogEntry.objects.filter(organization=client_org, action="member.expired").exists()


# --- sign-in: invitations and organization domains ---------------------------------------------


def test_invitation_skips_the_global_domain_gate(api, client_org):
    payload = {"email": "maria@gmail.com", "role": "viewer"}
    assert (
        api(client_org.client_owner)
        .post(f"/api/orgs/{client_org.slug}/invitations", payload, format="json")
        .status_code
        == 201
    )
    with mock.patch(VERIFY, return_value=google_claims("maria@gmail.com")):
        response = api().post("/api/auth/google", {"credential": "tok"}, format="json")
    assert response.status_code == 200
    user = User.objects.get(email="maria@gmail.com")
    assert Membership.objects.get(user=user).role == Role.VIEWER
    # Already a member: next sign-ins keep working.
    with mock.patch(VERIFY, return_value=google_claims("maria@gmail.com")):
        assert api().post("/api/auth/google", {"credential": "tok"}, format="json").status_code == 200


def test_unknown_email_is_refused_in_plain_spanish(api):
    with mock.patch(VERIFY, return_value=google_claims("nadie@desconocido.com")):
        response = api().post("/api/auth/google", {"credential": "tok"}, format="json")
    assert response.status_code == 403
    assert "invite" in response.json()["detail"]
    assert not User.objects.filter(email="nadie@desconocido.com").exists()


def test_org_domains_join_on_login(api, client_org):
    owner = api(client_org.client_owner)
    policy = f"/api/orgs/{client_org.slug}/access-policy"
    assert owner.put(policy, {"allowedDomains": ["gmail.com"]}, format="json").status_code == 400
    response = owner.put(policy, {"allowedDomains": ["@PepitoStore.com"], "domainDefaultRole": "member"}, format="json")
    assert response.status_code == 200 and response.json()["allowedDomains"] == ["pepitostore.com"]
    with mock.patch(VERIFY, return_value=google_claims("luis@pepitostore.com")):
        assert api().post("/api/auth/google", {"credential": "tok"}, format="json").status_code == 200
    luis = User.objects.get(email="luis@pepitostore.com")
    assert Membership.objects.get(organization=client_org, user=luis).role == Role.MEMBER
    assert AuditLogEntry.objects.filter(organization=client_org, action="member.domain_join").exists()
    # Removed people are not added back by domain.
    assert owner.delete(f"/api/orgs/{client_org.slug}/members/{luis.pk}").status_code == 204
    with mock.patch(VERIFY, return_value=google_claims("luis@pepitostore.com")):
        api().post("/api/auth/google", {"credential": "tok"}, format="json")
    assert not Membership.objects.filter(organization=client_org, user=luis).exists()


def test_viewer_cannot_change_domains(api, org, viewer):
    response = api(viewer).put(f"/api/orgs/{org.slug}/access-policy", {"allowedDomains": ["x.com"]}, format="json")
    assert response.status_code == 403


# --- sign-in links -----------------------------------------------------------------------------


@pytest.fixture
def magic(settings):
    settings.WARDEN_MAGIC_LINK = True
    settings.WARDEN_MAGIC_LINK_SYNC = True
    return settings


def _token_from_mail() -> str:
    body = mail.outbox[-1].body
    return body.split("token=", 1)[1].split()[0]


def test_magic_link_disabled_by_default(api):
    assert api().post("/api/auth/magic-link", {"email": "a@pattern.pe"}, format="json").status_code == 404


def test_magic_link_does_not_reveal_accounts(api, magic, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        known = api().post("/api/auth/magic-link", {"email": "ana@pattern.pe"}, format="json")
        unknown = api().post("/api/auth/magic-link", {"email": "eve@desconocido.com"}, format="json")
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["ana@pattern.pe"]
    assert MagicLink.objects.get(email="eve@desconocido.com").token_hash is None


def test_magic_link_signs_in_once(api, magic, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        api().post("/api/auth/magic-link", {"email": "ana@pattern.pe"}, format="json")
    token = _token_from_mail()
    assert MagicLink.objects.get(email="ana@pattern.pe").token_hash == hash_token(token)
    client = api()
    response = client.post("/api/auth/magic-link/verify", {"token": token}, format="json")
    assert response.status_code == 200 and response.json()["user"]["email"] == "ana@pattern.pe"
    assert client.get("/api/me").status_code == 200
    assert api().post("/api/auth/magic-link/verify", {"token": token}, format="json").status_code == 401


def test_magic_link_expires(api, magic, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        api().post("/api/auth/magic-link", {"email": "ana@pattern.pe"}, format="json")
    token = _token_from_mail()
    MagicLink.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert api().post("/api/auth/magic-link/verify", {"token": token}, format="json").status_code == 401
    assert api().post("/api/auth/magic-link/verify", {"token": "inventado"}, format="json").status_code == 401


def test_magic_link_rate_limits(api, magic, django_capture_on_commit_callbacks):
    magic.WARDEN_MAGIC_LINK_PER_EMAIL_HOUR = 2
    magic.WARDEN_MAGIC_LINK_PER_IP_HOUR = 2
    with django_capture_on_commit_callbacks(execute=True):
        codes = [
            api().post("/api/auth/magic-link", {"email": "ana@pattern.pe"}, format="json").status_code for _ in range(3)
        ]
        assert codes == [200, 200, 429]
        other = api().post("/api/auth/magic-link", {"email": "beto@pattern.pe"}, format="json").status_code
        assert other == 429  # a new email, but the IP already used its 2 requests


def test_magic_link_respects_access_removed_after_sending(api, magic, client_org, django_capture_on_commit_callbacks):
    Invitation.objects.create(organization=client_org, email="temporal@gmail.com", role=Role.VIEWER)
    with django_capture_on_commit_callbacks(execute=True):
        api().post("/api/auth/magic-link", {"email": "temporal@gmail.com"}, format="json")
    token = _token_from_mail()
    Invitation.objects.all().delete()
    assert api().post("/api/auth/magic-link/verify", {"token": token}, format="json").status_code == 401
    assert not User.objects.filter(email="temporal@gmail.com").exists()


def test_viewer_token_cannot_write_any_v0_endpoint(org, project, viewer, make_token, bearer):
    scopes = ["org:read", "org:write", "org:admin", "project:read", "project:write", "project:admin"]
    scopes += ["project:releases", "event:read", "event:write", "event:admin", "member:read"]
    client = bearer(make_token(user=viewer, scopes=scopes))
    ids = {"org": org.slug, "project": project.slug}
    unexpected = []
    for pattern in _walk(get_resolver().url_patterns):
        name = pattern.name or ""
        view = getattr(pattern.callback, "view_class", None) or getattr(pattern.callback, "cls", None)
        if not name.startswith("v0-") or view is None:
            continue
        groups = set(pattern.pattern.regex.groupindex)
        for method in UNSAFE:
            if not hasattr(view, method):
                continue
            response = getattr(client, method)(_url(name, groups, ids), {}, format="json")
            if response.status_code != 403:
                unexpected.append((name, method, response.status_code))
    assert unexpected == []


# --- Pattern people as assignees and recipients ------------------------------------------------


def _issue_url(org, project):
    issue_id = process_event(project, exception_event()).issue_id
    return issue_id, f"/api/orgs/{org.slug}/projects/{project.slug}/issues/{issue_id}"


def test_issue_can_be_assigned_to_a_pattern_admin(
    api, org, project, owner, pattern_admin, pattern_supervisor, django_capture_on_commit_callbacks
):
    issue_id, url = _issue_url(org, project)
    client = api(owner)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.patch(url, {"assignedTo": pattern_admin.pk}, format="json")
    assert response.status_code == 200, response.content
    assert response.json()["assignedTo"]["email"] == pattern_admin.email
    assert [m.to for m in mail.outbox] == [[pattern_admin.email]]
    # Supervisors are read-only: never assignees. Non-members neither.
    assert client.patch(url, {"assignedTo": pattern_supervisor.pk}, format="json").status_code == 400
    # "asignado a mí" works for the Pattern admin, who is not a member.
    listing = api(pattern_admin).get(f"/api/orgs/{org.slug}/projects/{project.slug}/issues", {"query": "assigned:me"})
    assert listing.status_code == 200
    assert [i["id"] for i in listing.json()["results"]] == [issue_id]


def test_pattern_people_as_alert_and_monitor_recipients(
    api, org, project, admin_user, pattern_admin, pattern_supervisor, outsider
):
    rules = f"/api/orgs/{org.slug}/projects/{project.slug}/alert-rules"
    body = {
        "name": "Avisar a Pattern",
        "conditions": [{"type": "first_seen"}],
        "actions": [{"type": "email", "target": "members", "userIds": [pattern_admin.pk, pattern_supervisor.pk]}],
    }
    response = api(admin_user).post(rules, body, format="json")
    assert response.status_code == 201, response.content
    body["actions"][0]["userIds"] = [outsider.pk]
    assert api(admin_user).post(rules, body, format="json").status_code == 400

    from alerts.senders import email_recipients

    rule_action = {
        "type": "email",
        "target": "members",
        "userIds": [pattern_admin.pk, pattern_supervisor.pk, outsider.pk],
    }
    notification = mock.Mock(project=project)
    assert email_recipients(notification, rule_action) == sorted([pattern_admin.email, pattern_supervisor.email])

    monitors = f"/api/orgs/{org.slug}/projects/{project.slug}/monitors"
    monitor = {
        "name": "Respaldo",
        "schedule": "0 3 * * *",
        "notifyUserIds": [pattern_supervisor.pk],
        "ownerId": pattern_admin.pk,
    }
    created = api(admin_user).post(monitors, monitor, format="json")
    assert created.status_code == 201, created.content
    monitor["ownerId"] = pattern_supervisor.pk
    monitor["name"] = "Otro"
    assert api(admin_user).post(monitors, monitor, format="json").status_code == 400


def test_teams_stay_member_only(api, org, owner, pattern_admin):
    team = api(owner).post(f"/api/orgs/{org.slug}/teams", {"name": "Core"}, format="json").json()
    response = api(owner).post(
        f"/api/orgs/{org.slug}/teams/{team['slug']}/members", {"userId": pattern_admin.pk}, format="json"
    )
    assert response.status_code in (400, 404)


# --- Pattern through personal tokens (/api/0) ---------------------------------------------------

ALL_SCOPES = ["org:read", "org:write", "project:read", "project:write", "project:releases", "event:read", "event:write"]


def test_pattern_admin_token_reads_and_writes_any_org(client_org, pattern_admin, make_token, bearer):
    from orgs.services import create_project

    store = create_project(client_org, "Tienda", "django")
    client = bearer(make_token(user=pattern_admin, scopes=ALL_SCOPES))
    base = f"/api/0/organizations/{client_org.slug}/releases/"
    assert client.get(base).status_code == 200
    created = client.post(base, {"version": "pepito@1.0.0", "projects": [store.slug]}, format="json")
    assert created.status_code in (200, 201), created.content
    entries = AuditLogEntry.objects.filter(organization=client_org, actor=pattern_admin)
    assert entries.exists() and all(e.actor_platform == "admin" for e in entries)
    slugs = [o["slug"] for o in client.get("/api/0/organizations/").json()]
    assert client_org.slug in slugs


def test_pattern_supervisor_token_only_reads(client_org, pattern_supervisor, make_token, bearer):
    client = bearer(make_token(user=pattern_supervisor, scopes=ALL_SCOPES))
    base = f"/api/0/organizations/{client_org.slug}/releases/"
    assert client.get(base).status_code == 200
    assert client.get(base).status_code == 200
    assert client.post(base, {"version": "x@1"}, format="json").status_code == 403
    seen = AuditLogEntry.objects.filter(organization=client_org, action="platform.supervisor_access")
    assert seen.count() == 1 and seen.get().data["via"] == "token"


def test_revoking_the_platform_role_cuts_token_access(client_org, pattern_admin, make_token, bearer):
    client = bearer(make_token(user=pattern_admin, scopes=ALL_SCOPES))
    base = f"/api/0/organizations/{client_org.slug}/releases/"
    assert client.get(base).status_code == 200
    PlatformRole.objects.filter(user=pattern_admin).delete()
    assert client.get(base).status_code == 404


def test_org_tokens_are_unchanged(client_org, org, make_token, bearer):
    client = bearer(make_token(org=org))
    assert client.get(f"/api/0/organizations/{client_org.slug}/releases/").status_code == 404
