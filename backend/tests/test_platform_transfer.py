"""Project transfer between organizations and the platform console (Pattern admins only). See docs/ACCESS.md."""

import io
import json

import pytest
from django.core import mail
from django.core.management import CommandError, call_command
from django.utils import timezone

from access.models import AuditLogEntry
from alerts.models import AlertRule
from integrations.models import CodeMapping, ExternalIssue, Integration
from integrations.models import Repository as IntegrationRepo
from issues.models import Activity, Issue, IssueBookmark, IssueSubscription, PinnedSearch, SavedSearch
from logs.models import LogSettings
from monitors.models import Monitor
from orgs.models import Membership, Organization, Role, Team
from orgs.services import create_project
from privacy.models import PrivacySettings
from releases.models import Commit, Deploy, Release, ReleaseCommit, ReleaseProject
from releases.models import Repository as ReleaseRepo
from servers.alerting import ensure_rules
from servers.models import Host, HostProject, Series, ServerIncident
from symbols.models import ArtifactBundle, ArtifactBundleEntry, DebugFile, ReleaseFile, StoredFile

from .conftest import exception_event

pytestmark = pytest.mark.django_db

URL = "/api/orgs/{org}/projects/{project}/transfer"


@pytest.fixture
def target_org(make_user):
    organization = Organization.objects.create(name="PepitoStore")
    juan = make_user("juan@pepitostore.com", "Juan Pepito")
    Membership.objects.create(organization=organization, user=juan, role=Role.OWNER)
    organization.client_owner = juan
    return organization


def transfer(api, user, project, target, **extra):
    body = {"targetOrg": target.slug, "confirm": project.slug, **extra}
    return api(user).post(URL.format(org=project.organization.slug, project=project.slug), body, format="json")


def preview(api, user, project, target, **params):
    query = {"targetOrg": target.slug, **params}
    url = URL.format(org=project.organization.slug, project=project.slug) + "/preview"
    return api(user).get(url, query)


# --- permissions ------------------------------------------------------------------------------


@pytest.fixture
def viewer(org, make_user):
    user = make_user("viewer@pattern.pe", "Vera Viewer")
    Membership.objects.create(organization=org, user=user, role=Role.VIEWER)
    return user


@pytest.mark.parametrize("who", ["owner", "admin_user", "member", "viewer", "pattern_supervisor"])
def test_only_pattern_admin_can_preview_or_transfer(request, api, project, target_org, who):
    user = request.getfixturevalue(who)
    assert preview(api, user, project, target_org).status_code == 403
    assert transfer(api, user, project, target_org).status_code == 403
    project.refresh_from_db()
    assert project.organization.slug == "pattern"


def test_outsider_and_target_owner_get_404(api, project, target_org, outsider):
    assert transfer(api, outsider, project, target_org).status_code == 404
    # The target organization's owner is not a member of the source organization.
    assert transfer(api, target_org.client_owner, project, target_org).status_code == 404


def test_personal_tokens_cannot_transfer(make_token, bearer, pattern_admin, project, target_org):
    token = make_token(user=pattern_admin, scopes=["org:admin", "project:admin", "project:write"])
    response = bearer(token).post(
        URL.format(org=project.organization.slug, project=project.slug),
        {"targetOrg": target_org.slug, "confirm": project.slug},
        format="json",
    )
    assert response.status_code in (401, 403)
    project.refresh_from_db()
    assert project.organization.slug == "pattern"


def test_transfer_needs_typed_confirmation(api, pattern_admin, project, target_org):
    response = transfer(api, pattern_admin, project, target_org, confirm="otro")
    assert response.status_code == 400
    assert project.slug in response.json()["detail"]


# --- data integrity ---------------------------------------------------------------------------


def test_transfer_keeps_id_dsn_and_data(api, pattern_admin, project, project_key, target_org, send_event, member):
    send_event(exception_event())
    issue = Issue.objects.get(project=project)
    dsn = project_key.dsn
    response = transfer(api, pattern_admin, project, target_org)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["to"]["slug"] == target_org.slug
    assert any("sentry-cli" in w for w in body["warnings"])
    project.refresh_from_db()
    project_key.refresh_from_db()
    assert project.organization_id == target_org.pk
    assert project_key.dsn == dsn
    assert Issue.objects.get(pk=issue.pk).project_id == project.pk

    # Events keep arriving with the same DSN, into the same project.
    send_event(exception_event("KeyError", "otra"))
    assert Issue.objects.filter(project=project).count() == 2

    # Visible in the new organization, gone from the old one.
    juan = api(target_org.client_owner)
    assert juan.get(f"/api/orgs/{target_org.slug}/projects/{project.slug}/issues").status_code == 200
    old = api(member)
    assert old.get(f"/api/orgs/pattern/projects/{project.slug}").status_code == 404
    assert old.get(f"/api/orgs/pattern/projects/{project.slug}/issues").status_code == 404


def test_slug_collision_and_new_slug(api, pattern_admin, project, target_org):
    create_project(target_org, "Backend", "django")  # also "backend"
    response = transfer(api, pattern_admin, project, target_org)
    assert response.status_code == 409
    assert response.json()["code"] == "slug_taken"
    assert preview(api, pattern_admin, project, target_org).status_code == 409
    response = transfer(api, pattern_admin, project, target_org, slug="backend-legacy")
    assert response.status_code == 200, response.content
    project.refresh_from_db()
    assert (project.organization_id, project.slug) == (target_org.pk, "backend-legacy")


def test_same_organization_is_refused(api, pattern_admin, project, org):
    response = transfer(api, pattern_admin, project, org)
    assert response.status_code == 400


# --- detach rules -----------------------------------------------------------------------------


@pytest.fixture
def busy_project(project, org, owner, member, target_org, send_event, pattern_admin):
    """The project with something in every relation the transfer handles."""
    send_event(exception_event())
    issue = Issue.objects.get(project=project)
    issue.assigned_to = member
    issue.save(update_fields=["assigned_to"])
    IssueBookmark.objects.create(issue=issue, user=member)
    IssueBookmark.objects.create(issue=issue, user=pattern_admin)
    IssueSubscription.objects.create(issue=issue, user=member)
    team = Team.objects.create(organization=org, name="Core")
    team.projects.add(project)
    SavedSearch.objects.create(organization=org, project=project, owner=member, name="Mías")
    SavedSearch.objects.create(organization=org, project=project, owner=owner, name="Todos", visibility="organization")
    SavedSearch.objects.create(organization=org, project=None, owner=owner, name="Global", visibility="organization")
    PinnedSearch.objects.create(user=member, project=project, query="is:unresolved")
    AlertRule.objects.create(
        project=project,
        name="A miembros",
        actions=[
            {"type": "email", "target": "members", "userIds": [member.pk, target_org.client_owner.pk]},
            {"type": "email", "target": "members", "userIds": [owner.pk]},
            {"type": "email", "target": "all_members"},
        ],
    )
    Monitor.objects.create(project=project, slug="nightly", name="Nightly", owner=member, notify_user_ids=[member.pk])
    integration = Integration.objects.create(organization=org, provider="github", name="GitHub")
    repo = IntegrationRepo.objects.create(organization=org, integration=integration, full_name="pattern/api", url="x")
    repo.projects.add(project)
    CodeMapping.objects.create(project=project, repository=repo, branch="main")
    ExternalIssue.objects.create(issue=issue, integration=integration, provider="github", key="pattern/api#1", url="u")
    PrivacySettings.objects.create(project=project, retention_days=10)
    LogSettings.objects.create(project=project, retention_days=5)
    target_org.min_retention_days = 30
    target_org.save(update_fields=["min_retention_days"])
    return project


def changes(body) -> dict:
    return {c["key"]: c["count"] for c in body["changes"]}


def test_preview_counts_match_transfer_and_change_nothing(api, pattern_admin, busy_project, target_org):
    response = preview(api, pattern_admin, busy_project, target_org)
    assert response.status_code == 200, response.content
    planned = response.json()
    busy_project.refresh_from_db()
    assert busy_project.organization.slug == "pattern"
    assert Issue.objects.filter(project=busy_project, assigned_to__isnull=False).count() == 1
    assert busy_project.teams.count() == 1
    moves = {m["key"]: m["count"] for m in planned["moves"]}
    assert moves["issues"] == 1 and moves["keys"] == 1

    done = transfer(api, pattern_admin, busy_project, target_org).json()
    assert changes(done) == changes(planned)
    assert changes(planned) == {
        "teams": 1,
        "assignees": 1,
        "bookmarks": 1,  # the member's; Pattern admin keeps theirs
        "subscriptions": 1,
        "recipients": 3,  # member twice (rule + monitor) and the old owner
        "emptyActions": 1,
        "monitorOwners": 1,
        "savedSearches": 1,
        "personalSearches": 2,  # member's private saved search + pinned search
        "repositories": 1,
        "codeMappings": 1,
        "externalIssues": 1,
        "retention": 2,
    }


def test_detach_rules(api, pattern_admin, busy_project, target_org, member):
    transfer(api, pattern_admin, busy_project, target_org)
    issue = Issue.objects.get(project=busy_project)
    assert issue.assigned_to is None
    assert Activity.objects.filter(issue=issue, kind="unassigned").exists()  # history kept
    assert list(IssueBookmark.objects.filter(issue=issue).values_list("user__email", flat=True)) == [
        "plataforma@pattern.pe"
    ]
    assert not IssueSubscription.objects.filter(issue=issue).exists()
    assert busy_project.teams.count() == 0
    assert list(SavedSearch.objects.filter(project=busy_project).values_list("name", "organization_id")) == [
        ("Todos", target_org.pk)
    ]
    assert SavedSearch.objects.filter(name="Global", organization__slug="pattern").exists()
    assert not PinnedSearch.objects.filter(project=busy_project).exists()
    rule = AlertRule.objects.get(project=busy_project, name="A miembros")
    # The old owner's action had nobody left and goes; the target's owner stays.
    assert rule.actions == [
        {"type": "email", "target": "members", "userIds": [target_org.client_owner.pk]},
        {"type": "email", "target": "all_members"},
    ]
    monitor = Monitor.objects.get(project=busy_project)
    assert monitor.owner is None and monitor.notify_user_ids == []
    assert not CodeMapping.objects.filter(project=busy_project).exists()
    assert not IntegrationRepo.objects.filter(projects=busy_project).exists()
    assert not ExternalIssue.objects.filter(issue=issue).exists()
    assert PrivacySettings.objects.get(project=busy_project).retention_days == 30
    assert LogSettings.objects.get(project=busy_project).retention_days == 30


def test_member_of_both_organizations_stays_assigned(api, pattern_admin, project, target_org, member, send_event):
    Membership.objects.create(organization=target_org, user=member, role=Role.MEMBER)
    send_event(exception_event())
    Issue.objects.filter(project=project).update(assigned_to=member)
    body = transfer(api, pattern_admin, project, target_org).json()
    assert "assignees" not in changes(body)
    assert Issue.objects.get(project=project).assigned_to == member


# --- releases, source maps, servers ----------------------------------------------------------


def _release(org, version, *projects):
    release = Release.objects.create(organization=org, version=version)
    for p in projects:
        ReleaseProject.objects.create(release=release, project=p)
    repo, _ = ReleaseRepo.objects.get_or_create(organization=org, name="pattern/api")
    commit, _ = Commit.objects.get_or_create(organization=org, repository=repo, key="a" * 40)
    ReleaseCommit.objects.create(release=release, commit=commit)
    Deploy.objects.create(release=release, environment="production")
    return release


def test_releases_move_or_copy(api, pattern_admin, project, org, target_org):
    other = create_project(org, "Web", "react")
    only_mine = _release(org, "api@1.0", project)
    shared = _release(org, "api@2.0", project, other)
    body = transfer(api, pattern_admin, project, target_org).json()
    assert changes(body)["releasesMoved"] == 1 and changes(body)["releasesCopied"] == 1

    only_mine.refresh_from_db()
    assert only_mine.organization_id == target_org.pk
    commit = ReleaseCommit.objects.get(release=only_mine).commit
    assert commit.organization_id == target_org.pk and commit.repository.organization_id == target_org.pk

    shared.refresh_from_db()
    assert shared.organization_id == org.pk
    assert list(shared.projects.all()) == [other]  # the old organization keeps it for Web
    copy = Release.objects.get(organization=target_org, version="api@2.0")
    assert list(copy.projects.all()) == [project]
    assert Deploy.objects.filter(release=copy).count() == 1
    assert ReleaseCommit.objects.get(release=copy).commit.organization_id == target_org.pk


def test_release_the_target_already_has_keeps_deploys_and_commits(api, pattern_admin, project, org, target_org):
    old = _release(org, "api@3.0", project)
    theirs = Release.objects.create(organization=target_org, version="api@3.0")
    body = transfer(api, pattern_admin, project, target_org).json()
    assert changes(body)["releasesCopied"] == 1

    assert not Release.objects.filter(pk=old.pk).exists()  # only this project used it
    assert list(theirs.projects.all()) == [project]
    assert Deploy.objects.filter(release=theirs).count() == 1
    assert ReleaseCommit.objects.get(release=theirs).commit.organization_id == target_org.pk


def test_source_maps_and_debug_files_are_copied(api, pattern_admin, project, org, target_org, warden_files):
    from symbols import storage

    other = create_project(org, "Web", "react")
    _release(org, "api@1.0", project)
    key = storage.save_bytes(storage.file_key(org.pk, "c" * 40), b"//# sourceMappingURL=app.js.map")
    stored = StoredFile.objects.create(organization=org, checksum="c" * 40, size=10, key=key)
    exclusive = ArtifactBundle.objects.create(organization=org, checksum="1" * 40, release="api@1.0")
    exclusive.projects.add(project)
    ArtifactBundleEntry.objects.create(bundle=exclusive, path="app.js", file=stored, url="~/app.js")
    shared = ArtifactBundle.objects.create(organization=org, checksum="2" * 40)
    shared.projects.add(project, other)
    ArtifactBundleEntry.objects.create(bundle=shared, path="vendor.js", file=stored, url="~/vendor.js")
    ReleaseFile.objects.create(organization=org, release="api@1.0", name="~/app.js", file=stored)
    DebugFile.objects.create(project=project, debug_id="abc", object_name="app", file=stored)

    body = transfer(api, pattern_admin, project, target_org).json()
    assert changes(body)["bundlesMoved"] == 1 and changes(body)["bundlesCopied"] == 1
    assert changes(body)["releaseFiles"] == 1

    exclusive.refresh_from_db()
    assert exclusive.organization_id == target_org.pk
    new_file = exclusive.entries.get().file
    assert new_file.organization_id == target_org.pk
    assert storage.read_bytes(new_file.key) == b"//# sourceMappingURL=app.js.map"
    shared.refresh_from_db()
    assert list(shared.projects.all()) == [other]
    copy = ArtifactBundle.objects.get(organization=target_org, checksum="2" * 40)
    assert list(copy.projects.all()) == [project]
    assert ReleaseFile.objects.filter(organization=target_org, release="api@1.0").exists()
    assert ReleaseFile.objects.filter(organization=org, release="api@1.0").exists()
    assert DebugFile.objects.get(project=project).file.organization_id == target_org.pk


def _host(org, name, *projects):
    now = timezone.now()
    host = Host.objects.create(organization=org, name=name, first_seen=now, last_seen=now)
    Series.objects.create(host=host, metric="cpu", last_seen=now)
    for p in projects:
        HostProject.objects.create(host=host, project=p, first_seen=now, last_seen=now)
        Series.objects.create(host=host, project=p, metric="unit_cpu", target="api.service", last_seen=now)
    return host


def test_servers_follow_the_project(api, pattern_admin, project, org, target_org):
    other = create_project(org, "Web", "react")
    solo = _host(org, "api-1", project)
    shared = _host(org, "web-1", project, other)
    rule = next(r for r in ensure_rules(org) if r.kind == "cpu")
    now = timezone.now()
    ServerIncident.objects.create(rule=rule, organization=org, host=solo, severity="critical", started_at=now)
    ServerIncident.objects.create(
        rule=rule, organization=org, host=shared, project=project, severity="warning", started_at=now
    )
    ServerIncident.objects.create(rule=rule, organization=org, host=shared, severity="warning", started_at=now)

    body = transfer(api, pattern_admin, project, target_org).json()
    assert changes(body)["hostsMoved"] == 1 and changes(body)["hostsShared"] == 1
    assert changes(body)["serverIncidents"] == 2

    solo.refresh_from_db()
    assert solo.organization_id == target_org.pk  # the whole machine (and its host series) moved
    assert Series.objects.filter(host=solo).count() == 2
    copy = Host.objects.get(organization=target_org, name="web-1")
    assert HostProject.objects.get(project=project, host__name="web-1").host == copy
    assert Series.objects.filter(host=copy, project=project).count() == 1
    assert Series.objects.filter(host=shared, project__isnull=True).count() == 1  # machine-wide stays
    assert HostProject.objects.filter(host=shared, project=other).exists()
    moved = ServerIncident.objects.filter(organization=target_org)
    assert moved.count() == 2
    assert all(i.rule.organization_id == target_org.pk for i in moved)
    assert ServerIncident.objects.filter(organization=org, host=shared, project__isnull=True).count() == 1


# --- audit, email, command --------------------------------------------------------------------


def test_audit_in_both_organizations_and_platform(api, pattern_admin, project, org, target_org, owner):
    transfer(api, pattern_admin, project, target_org)
    out = AuditLogEntry.objects.get(organization=org, action="project.transfer_out")
    into = AuditLogEntry.objects.get(organization=target_org, action="project.transfer_in")
    platform = AuditLogEntry.objects.get(organization__isnull=True, action="project.transfer")
    for entry in (out, into, platform):
        assert entry.actor == pattern_admin and entry.actor_platform == "admin"
        assert entry.data["from"] == "pattern" and entry.data["to"] == target_org.slug
    # The platform console lists it.
    rows = api(pattern_admin).get("/api/platform/audit-log").json()["results"]
    assert any(r["action"] == "project.transfer" for r in rows)


def test_owners_of_both_organizations_are_emailed(
    api, pattern_admin, project, owner, target_org, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        transfer(api, pattern_admin, project, target_org)
    recipients = sorted(r for m in mail.outbox for r in m.to)
    assert recipients == ["juan@pepitostore.com", "owner@pattern.pe"]


def test_management_command(project, target_org, pattern_admin):
    out = io.StringIO()
    call_command("warden_transfer_project", "pattern", project.slug, target_org.slug, "--dry-run", stdout=out)
    assert json.loads(out.getvalue())["to"]["slug"] == target_org.slug
    project.refresh_from_db()
    assert project.organization.slug == "pattern"
    with pytest.raises(CommandError):
        call_command("warden_transfer_project", "pattern", project.slug, target_org.slug, "--actor", "x@y.com")
    out = io.StringIO()
    call_command(
        "warden_transfer_project", "pattern", project.slug, target_org.slug, "--actor", pattern_admin.email, stdout=out
    )
    project.refresh_from_db()
    assert project.organization_id == target_org.pk
    assert AuditLogEntry.objects.get(action="project.transfer").actor == pattern_admin
    with pytest.raises(CommandError):
        call_command("warden_transfer_project", "pattern", "nope", target_org.slug)


# --- console --------------------------------------------------------------------------------


def test_platform_organizations_and_people(api, pattern_admin, pattern_supervisor, owner, project, target_org):
    rows = {r["slug"]: r for r in api(pattern_admin).get("/api/platform/organizations").json()}
    assert rows["pattern"]["projectCount"] == 1 and rows["pattern"]["memberCount"] == 1
    assert rows["pattern"]["owners"] == [{"email": "owner@pattern.pe", "name": "Olga Owner"}]
    assert rows[target_org.slug]["owners"][0]["email"] == "juan@pepitostore.com"
    assert api(pattern_supervisor).get("/api/platform/organizations").status_code == 200
    people = api(pattern_supervisor).get("/api/platform/people").json()
    assert {p["platformRole"] for p in people["people"]} == {"admin", "supervisor"}
    assert "warden_platform_role" in people["grantCommand"]
    for path in ("/api/platform/organizations", "/api/platform/people"):
        assert api(owner).get(path).status_code == 404
