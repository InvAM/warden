"""Platform manager ("Gestor de plataforma"): data-blind administration through /api/platform/... See docs/ACCESS.md."""

import pytest
from django.core import mail
from django.urls import NoReverseMatch, get_resolver, reverse
from django.urls.resolvers import URLResolver

from access.models import AuditLogEntry, PlatformRole
from accounts.services import may_sign_in
from orgs.models import Invitation, Membership, Organization, Project, Role, Team

from .conftest import exception_event

pytestmark = pytest.mark.django_db

UNSAFE = ("post", "put", "patch", "delete")


@pytest.fixture
def manager(make_user):
    user = make_user("gestor@pattern.pe", "Gema Gestora")
    PlatformRole.objects.create(user=user, role="manager")
    return user


@pytest.fixture
def viewer(org, make_user):
    user = make_user("viewer@pattern.pe", "Vera Viewer")
    Membership.objects.create(organization=org, user=user, role=Role.VIEWER)
    return user


@pytest.fixture
def client_org(make_user):
    organization = Organization.objects.create(name="PepitoStore", allowed_domains=["pepitostore.com"])
    juan = make_user("juan@pepitostore.com", "Juan Pepito")
    Membership.objects.create(organization=organization, user=juan, role=Role.OWNER)
    return organization


# --- data-blindness ---------------------------------------------------------------------------


def _walk(patterns):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _walk(pattern.url_patterns)
        else:
            yield pattern


def _url(name, groups, ids):
    for filler in ("1", "x", "0" * 32):
        try:
            return reverse(name, kwargs={g: ids.get(g, filler) for g in groups})
        except NoReverseMatch:
            continue
    return None


def test_manager_reaches_no_organization_or_project_data(api, manager, org, project, send_event):
    """Every route under an organization (web API, Sentry-compatible API) answers 404 or 403 to a manager-only
    user, for every method; only the /api/platform/ panel routes are allowed."""
    send_event(exception_event())
    team = Team.objects.create(organization=org, name="Core")
    ids = {"org": org.slug, "organization_slug": org.slug, "project": project.slug, "project_slug": project.slug}
    ids["team"] = team.slug
    client = api(manager)
    checked, leaks = 0, []
    for pattern in _walk(get_resolver().url_patterns):
        groups = set(pattern.pattern.regex.groupindex)
        name = pattern.name or ""
        view = getattr(pattern.callback, "view_class", None) or getattr(pattern.callback, "cls", None)
        if not groups & {"org", "organization_slug"} or not name or name.startswith(("platform-", "saml-", "scim-")):
            continue
        url = _url(name, groups, ids)
        if url is None:
            continue
        for method in ("get", *UNSAFE):
            if view is not None and not hasattr(view, method):
                continue
            response = getattr(client, method)(url, {}, format="json")
            checked += 1
            if response.status_code not in (401, 403, 404, 405):
                leaks.append((name, method, url, response.status_code))
    assert checked > 150
    assert leaks == []


def test_manager_spot_checks(api, manager, org, project, project_key, send_event, make_token):
    send_event(exception_event())
    client = api(manager)
    base = f"/api/orgs/{org.slug}/projects/{project.slug}"
    for url in (
        f"/api/orgs/{org.slug}",
        f"/api/orgs/{org.slug}/projects",
        f"{base}",
        f"{base}/issues",
        f"{base}/keys",
        f"{base}/logs/query",
        f"/api/orgs/{org.slug}/members",
        f"/api/orgs/{org.slug}/audit-log",
    ):
        assert client.get(url).status_code == 404, url
    assert client.get("/api/me").json()["organizations"] == []
    # A manager's personal token reaches no organization either.
    token = make_token(user=manager)
    from rest_framework.test import APIClient

    bearer = APIClient()
    bearer.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    assert bearer.get(f"/api/0/organizations/{org.slug}/").status_code in (403, 404)
    assert bearer.get("/api/0/organizations/").json() == []


def test_manager_who_is_also_a_member_gets_member_rights_there_only(api, manager, org, project, client_org):
    Membership.objects.create(organization=org, user=manager, role=Role.VIEWER)
    client = api(manager)
    assert client.get(f"/api/orgs/{org.slug}/projects/{project.slug}/issues").status_code == 200
    assert (
        client.patch(f"/api/orgs/{org.slug}/projects/{project.slug}", {"name": "x"}, format="json").status_code == 403
    )
    assert client.get(f"/api/orgs/{client_org.slug}/projects").status_code == 404
    assert [o["slug"] for o in client.get("/api/me").json()["organizations"]] == [org.slug]


# --- panel permissions ------------------------------------------------------------------------


def panel_calls(org, project, target):
    p = f"/api/platform/organizations/{org.slug}"
    return [
        ("get", "/api/platform/organizations", None),
        ("get", p, None),
        ("get", f"{p}/members", None),
        ("get", f"{p}/projects", None),
        ("get", f"{p}/policy", None),
        ("get", "/api/platform/people", None),
        ("get", "/api/platform/audit", None),
        ("get", f"{p}/projects/{project.slug}/transfer/preview?targetOrg={target.slug}", None),
        ("post", f"{p}/invitations", {"email": "nuevo@gmail.com", "role": "member"}),
        ("post", f"{p}/projects", {"name": "Nuevo", "platform": "python"}),
        ("put", f"{p}/policy", {"managedByPattern": True}),
        ("patch", p, {"name": org.name}),
    ]


@pytest.mark.parametrize("who", ["pattern_admin", "manager"])
def test_admin_and_manager_use_every_panel_endpoint(request, api, org, project, client_org, owner, who):
    client = api(request.getfixturevalue(who))
    for method, url, body in panel_calls(org, project, client_org):
        response = getattr(client, method)(url, body, format="json")
        assert response.status_code in (200, 201), (method, url, response.content)


def test_supervisor_reads_the_panel_but_cannot_change_it(api, pattern_supervisor, org, project, client_org):
    client = api(pattern_supervisor)
    for method, url, body in panel_calls(org, project, client_org):
        response = getattr(client, method)(url, body, format="json")
        if method == "get" and "transfer" not in url:
            assert response.status_code == 200, url
        else:
            assert response.status_code == 403, (method, url)


@pytest.mark.parametrize("who", ["owner", "member", "viewer", "outsider"])
def test_clients_cannot_reach_the_panel(request, api, org, project, client_org, who):
    client = api(request.getfixturevalue(who))
    for method, url, body in panel_calls(org, project, client_org):
        assert getattr(client, method)(url, body, format="json").status_code == 404, (method, url)


def test_anonymous_cannot_reach_the_panel(api, org, project, client_org):
    for method, url, body in panel_calls(org, project, client_org):
        assert getattr(api(), method)(url, body, format="json").status_code in (401, 403), url


# --- what the panel shows and does ------------------------------------------------------------


def test_projects_come_without_dsn_or_data(api, manager, org, project, send_event):
    send_event(exception_event())
    client = api(manager)
    listed = client.get(f"/api/platform/organizations/{org.slug}/projects").json()
    assert listed == [
        {
            "id": project.pk,
            "slug": project.slug,
            "name": project.name,
            "platform": "django",
            "createdAt": listed[0]["createdAt"],
        }
    ]
    created = client.post(
        f"/api/platform/organizations/{org.slug}/projects", {"name": "Pagos", "platform": "python"}, format="json"
    )
    assert created.status_code == 201
    body = created.json()
    assert set(body) == {"id", "slug", "name", "platform", "createdAt"}
    assert "dsn" not in str(body).lower() and "key" not in str(body).lower()
    assert Project.objects.get(pk=body["id"]).keys.count() == 1  # the project has its key; the panel does not show it
    detail = client.get(f"/api/platform/organizations/{org.slug}").json()
    assert detail["lastActivity"] is None  # a manager does not see when data arrived


def test_transfer_preview_for_a_manager_has_counts_only(api, manager, org, project, client_org, send_event):
    send_event(exception_event("ValueError", "secreto del cliente"))
    client = api(manager)
    preview = client.get(
        f"/api/platform/organizations/{org.slug}/projects/{project.slug}/transfer/preview",
        {"targetOrg": client_org.slug},
    ).json()
    assert "secreto" not in str(preview)
    assert {m["key"]: m["count"] for m in preview["moves"]}["issues"] == 1
    assert all(set(item) <= {"key", "label", "count", "detail"} for item in preview["moves"] + preview["changes"])
    done = client.post(
        f"/api/platform/organizations/{org.slug}/projects/{project.slug}/transfer",
        {"targetOrg": client_org.slug, "confirm": project.slug},
        format="json",
    )
    assert done.status_code == 200
    project.refresh_from_db()
    assert project.organization_id == client_org.pk
    entry = AuditLogEntry.objects.get(action="project.transfer")
    assert entry.actor == manager and entry.actor_platform == "manager"


def test_invites_from_any_domain_skip_the_domain_gates(api, manager, settings, client_org):
    settings.ALLOWED_EMAIL_DOMAINS = ["pattern.pe"]
    client = api(manager)
    assert not may_sign_in("ana.cliente@gmail.com")
    response = client.post(
        f"/api/platform/organizations/{client_org.slug}/invitations",
        {"email": "Ana.Cliente@gmail.com", "role": "viewer", "isExternal": True, "provider": "Agencia X"},
        format="json",
    )
    assert response.status_code == 201, response.content
    invitation = Invitation.objects.get(organization=client_org, email="ana.cliente@gmail.com")
    assert (invitation.role, invitation.is_external, invitation.provider) == ("viewer", True, "Agencia X")
    assert may_sign_in("ana.cliente@gmail.com")  # neither pattern.pe nor pepitostore.com: the invitation lets her in


def test_people_management_is_audited_as_manager(
    api, manager, client_org, make_user, django_capture_on_commit_callbacks
):
    client = api(manager)
    p = f"/api/platform/organizations/{client_org.slug}"
    with django_capture_on_commit_callbacks(execute=True):
        assert (
            client.post(f"{p}/invitations", {"email": "dev@agencia.io", "role": "member"}, format="json").status_code
            == 201
        )
    assert mail.outbox[-1].to == ["dev@agencia.io"]
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(f"{p}/invitations/dev@agencia.io").status_code == 200  # resend
    assert len(mail.outbox) == 2
    assert client.delete(f"{p}/invitations/dev@agencia.io").status_code == 204
    seat = make_user("dana@pattern.pe", "Dana Dev")
    response = client.post(
        f"{p}/invitations", {"email": seat.email, "role": "member", "platformManaged": True}, format="json"
    )
    assert response.json()["member"]["platformManaged"] is True  # managers manage Pattern seats
    assert client.patch(f"{p}/members/{seat.pk}", {"role": "viewer"}, format="json").status_code == 200
    assert client.delete(f"{p}/members/{seat.pk}").status_code == 204
    juan = Membership.objects.get(organization=client_org, role=Role.OWNER).user
    assert client.patch(f"{p}/members/{juan.pk}", {"role": "admin"}, format="json").status_code == 400  # last owner
    assert client.delete(f"{p}/members/{juan.pk}").status_code == 400
    actions = list(AuditLogEntry.objects.filter(organization=client_org).values_list("action", "actor_platform"))
    assert ("member.invite", "manager") in actions
    assert ("member.invite_resend", "manager") in actions
    assert ("invitation.cancel", "manager") in actions
    assert ("member.add", "manager") in actions
    assert ("member.role", "manager") in actions
    assert ("member.remove", "manager") in actions


def test_policy_and_org_creation(api, manager, settings):
    client = api(manager)
    created = client.post("/api/platform/organizations", {"name": "Acme", "ownerEmail": "ceo@acme.com"}, format="json")
    assert created.status_code == 201
    slug = created.json()["slug"]
    assert Invitation.objects.get(organization__slug=slug).role == Role.OWNER
    assert not Membership.objects.filter(user=manager).exists()  # the manager is not a member
    policy = client.put(
        f"/api/platform/organizations/{slug}/policy",
        {
            "allowedDomains": ["acme.com"],
            "domainDefaultRole": "member",
            "managedByPattern": False,
            "minRetentionDays": 30,
        },
        format="json",
    ).json()
    assert policy == {
        "allowedDomains": ["acme.com"],
        "domainDefaultRole": "member",
        "managedByPattern": False,
        "minRetentionDays": 30,
    }
    bad = client.put(f"/api/platform/organizations/{slug}/policy", {"allowedDomains": ["gmail.com"]}, format="json")
    assert bad.status_code == 400
    assert set(AuditLogEntry.objects.filter(organization__slug=slug).values_list("action", flat=True)) >= {
        "org.create",
        "member.invite",
        "org.domains",
        "org.managed_by_pattern",
        "org.min_retention",
    }


def test_admin_audit_lists_administration_only(api, manager, org, project, owner, send_event, make_user):
    from access import audit

    audit.log(None, org, "member.role", target=owner, data={"from": "admin", "to": "owner"}, actor=owner)
    audit.log(None, org, "privacy.purge", target=project, data={}, actor=owner)  # data-bearing: not listed
    audit.log(None, org, "key.create", target=project, data={}, actor=owner)  # keys: not listed
    audit.log(None, None, "platform.role_grant", target=("user", 1, "x@pattern.pe"), data={}, actor=None)
    rows = api(manager).get("/api/platform/audit").json()["results"]
    actions = {r["action"] for r in rows}
    assert {"member.role", "platform.role_grant"} <= actions
    assert not actions & {"privacy.purge", "key.create"}
    assert next(r for r in rows if r["action"] == "member.role")["organization"]["slug"] == org.slug


def test_grant_command_accepts_manager(manager):
    from io import StringIO

    from django.core.management import call_command

    out = StringIO()
    call_command("warden_platform_role", "grant", "otro@pattern.pe", "manager", stdout=out)
    assert "Gestor de plataforma" in out.getvalue()
    assert PlatformRole.objects.get(user__email="otro@pattern.pe").role == "manager"
