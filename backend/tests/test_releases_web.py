"""Web API of the Releases UI: lists, details, suspect commits, resolve in next release, artifacts, debug files."""

import pytest

from issues.models import Issue, IssueStatus
from orgs.services import create_project
from releases.models import Deploy, Release, ReleaseProject, ResolveInNextRelease
from releases.services import get_or_create_release, set_commits
from symbols.models import ArtifactBundle, DebugFile
from symbols.services import create_artifact_bundle, create_debug_file, save_release_file

from .conftest import exception_event
from .releases_support import esbuild_bundle_files, fixture_bytes, js_event, make_bundle, sha1, stacks

pytestmark = pytest.mark.usefixtures("warden_files")

COMMITS = [
    {
        "id": "f" * 40,
        "repository": "pattern/backend",
        "message": "Refactor utils\n\nlong body",
        "author_name": "Ana",
        "author_email": "ana@pattern.pe",
        "timestamp": "2026-10-02T09:00:00Z",
        "patch_set": [{"path": "backend/app/utils.py", "type": "M"}, {"path": "README.md", "type": "M"}],
    },
    {
        "id": "e" * 40,
        "repository": "pattern/backend",
        "message": "Docs",
        "author_name": "Beto",
        "author_email": "beto@pattern.pe",
        "timestamp": "2026-10-01T09:00:00Z",
        "patch_set": [{"path": "docs/index.md", "type": "A"}],
    },
]


@pytest.fixture
def stored(django_capture_on_commit_callbacks, send_event):
    """send_event that also runs the after-commit hooks (release auto-creation)."""

    def _send(event):
        with django_capture_on_commit_callbacks(execute=True):
            return send_event(event)

    return _send


def test_events_create_releases(org, project, stored):
    stored(exception_event(release="backend@1.0"))
    stored(exception_event(release="backend@1.0"))
    release = Release.objects.get(version="backend@1.0")
    assert list(release.release_projects.values_list("project_id", flat=True)) == [project.pk]
    stored(exception_event(release="bad/version"))
    assert not Release.objects.filter(version="bad/version").exists()


def test_release_list_and_detail(api, org, project, member, stored):
    stored(exception_event(release="backend@1.0"))
    stored(exception_event("KeyError", "x", frames=[{"filename": "k.py", "function": "k"}], release="backend@1.0"))
    release = Release.objects.get(version="backend@1.0")
    set_commits(release, COMMITS)
    Deploy.objects.create(release=release, environment="production", name="d1")
    Deploy.objects.create(release=release, environment="staging", name="s1")
    save_release_file(org, "backend@1.0", "", "~/a.js", b"x")
    get_or_create_release(org, "backend@0.9", [project])
    client = api(member)
    listing = client.get(f"/api/orgs/{org.slug}/releases?project={project.slug}").json()
    assert listing["total"] == 2
    row = next(r for r in listing["results"] if r["version"] == "backend@1.0")
    assert row["newIssues"] == 2 and row["eventCount"] == 2 and row["commitCount"] == 2
    assert row["artifactCount"] == 1 and row["deployCount"] == 2
    assert [d["environment"] for d in row["lastDeploys"]] == ["production", "staging"]
    assert row["lastCommit"]["shortId"] == "fffffff" and row["projects"][0]["slug"] == "backend"
    assert client.get(f"/api/orgs/{org.slug}/releases?query=0.9").json()["total"] == 1
    detail = client.get(f"/api/orgs/{org.slug}/releases/backend@1.0?project={project.slug}").json()
    assert detail["version"] == "backend@1.0" and detail["headCommits"] == []
    commits = client.get(f"/api/orgs/{org.slug}/releases/backend@1.0/commits").json()
    assert commits["total"] == 2 and commits["results"][0]["files"][0]["filename"] in {
        "backend/app/utils.py",
        "README.md",
    }
    deploys = client.get(f"/api/orgs/{org.slug}/releases/backend@1.0/deploys").json()
    assert {d["name"] for d in deploys} == {"d1", "s1"}
    issues = client.get(f"/api/orgs/{org.slug}/releases/backend@1.0/issues?project={project.slug}").json()
    assert len(issues) == 2 and issues[0]["shortId"].startswith("BACKEND-")
    assert client.get(f"/api/orgs/{org.slug}/releases/nope").status_code == 404
    assert client.get(f"/api/orgs/{org.slug}/releases?project=nope").status_code == 404


def test_release_artifacts(api, org, member):
    web = create_project(org, "Web", "javascript")
    get_or_create_release(org, "web@1", [web])
    bundle = make_bundle(esbuild_bundle_files(stacks()["debugId"]))
    create_artifact_bundle(org, sha1(bundle), bundle, [web], "web@1")
    save_release_file(org, "web@1", "", "~/legacy.js", b"1")
    data = api(member).get(f"/api/orgs/{org.slug}/releases/web@1/artifacts").json()
    assert data["bundles"][0]["artifactCount"] == 2 and data["bundles"][0]["projects"] == ["web"]
    assert {f["type"] for f in data["bundles"][0]["files"]} == {"minified_source", "source_map"}
    assert data["releaseFiles"][0]["name"] == "~/legacy.js"
    bundles = api(member).get(f"/api/orgs/{org.slug}/projects/web/artifact-bundles").json()
    assert bundles["total"] == 1
    bundle_id = bundles["results"][0]["id"]
    assert len(api(member).get(f"/api/orgs/{org.slug}/projects/web/artifact-bundles/{bundle_id}").json()["files"]) == 2
    assert api(member).delete(f"/api/orgs/{org.slug}/projects/web/artifact-bundles/{bundle_id}").status_code == 403


def test_release_delete_permissions(api, org, project, member, admin_user, outsider):
    get_or_create_release(org, "1.0", [project])
    assert api(outsider).get(f"/api/orgs/{org.slug}/releases").status_code == 404
    assert api(member).delete(f"/api/orgs/{org.slug}/releases/1.0").status_code == 403
    assert api(admin_user).delete(f"/api/orgs/{org.slug}/releases/1.0").status_code == 204
    assert not Release.objects.exists()


# --- resolve in next release ------------------------------------------------------------------


def test_resolve_in_next_release_via_api_release(
    api, org, project, member, stored, make_token, bearer, django_capture_on_commit_callbacks
):
    stored(exception_event(release="backend@1.0"))
    issue = Issue.objects.get()
    url = f"/api/orgs/{org.slug}/projects/{project.slug}/issues/{issue.pk}/resolve-in-next-release"
    client = api(member)
    assert client.get(url).json()["pending"] is False
    response = client.post(url)
    assert response.status_code == 201
    assert response.json()["pending"] is True and response.json()["currentRelease"] == "backend@1.0"
    # More events of the current release do not resolve it.
    stored(exception_event(release="backend@1.0"))
    assert Issue.objects.get().status == IssueStatus.UNRESOLVED
    ci = bearer(make_token(org=org))
    with django_capture_on_commit_callbacks(execute=True):
        ci.post(
            f"/api/0/organizations/{org.slug}/releases/",
            {"version": "backend@1.1", "projects": [project.slug]},
            format="json",
        )
    issue.refresh_from_db()
    assert issue.status == IssueStatus.RESOLVED and issue.resolved_at is not None
    state = client.get(url).json()
    assert state["pending"] is False and state["resolvedIn"] == "backend@1.1"
    assert state["createdBy"]["email"] == member.email


def test_resolve_in_next_release_via_new_release_in_events(api, org, project, member, stored):
    stored(exception_event(release="backend@2.0"))
    issue = Issue.objects.get()
    api(member).post(f"/api/orgs/{org.slug}/projects/{project.slug}/issues/{issue.pk}/resolve-in-next-release")
    other = exception_event("OtherError", "y", frames=[{"filename": "z.py", "function": "z"}], release="backend@2.1")
    stored(other)
    issue.refresh_from_db()
    assert issue.status == IssueStatus.RESOLVED
    assert ResolveInNextRelease.objects.get().resolved_in.version == "backend@2.1"


def test_resolve_in_next_release_cancel(api, org, project, member, stored):
    stored(exception_event())
    issue = Issue.objects.get()
    url = f"/api/orgs/{org.slug}/projects/{project.slug}/issues/{issue.pk}/resolve-in-next-release"
    assert api(member).post(url).json()["currentRelease"] is None
    assert api(member).delete(url).status_code == 204
    assert not ResolveInNextRelease.objects.exists()
    get_or_create_release(org, "3.0", [project])
    issue.refresh_from_db()
    assert issue.status == IssueStatus.UNRESOLVED
    assert (
        api(member).get(f"/api/orgs/{org.slug}/projects/{project.slug}/issues/999/resolve-in-next-release").status_code
        == 404
    )


# --- suspect commits --------------------------------------------------------------------------


def test_suspect_commits_match_in_app_frames(api, org, project, member, stored):
    frames = [
        {"filename": "app/views.py", "abs_path": "/srv/backend/app/views.py", "function": "index", "in_app": True},
        {"filename": "app/utils.py", "abs_path": "/srv/backend/app/utils.py", "function": "helper", "in_app": True},
        {"filename": "django/core.py", "function": "dispatch", "in_app": False},
    ]
    stored(exception_event(frames=frames, release="backend@5"))
    set_commits(Release.objects.get(version="backend@5"), COMMITS)
    issue = Issue.objects.get()
    data = api(member).get(f"/api/orgs/{org.slug}/projects/{project.slug}/issues/{issue.pk}/suspect-commits").json()
    assert data["releases"] == ["backend@5"]
    assert [c["id"] for c in data["commits"]] == ["f" * 40]
    commit = data["commits"][0]
    assert commit["files"] == [{"filename": "backend/app/utils.py", "type": "M", "functions": ["helper"]}]
    assert commit["release"] == "backend@5" and commit["timestamp"].startswith("2026-10-02")


def test_suspect_commits_fall_back_to_recent_releases_and_js_paths(
    api, org, member, stored, django_capture_on_commit_callbacks
):
    web = create_project(org, "Web", "javascript")
    release, _ = get_or_create_release(org, "web@1", [web])
    set_commits(
        release,
        [
            {
                "id": "1" * 40,
                "repository": "web",
                "message": "button",
                "patch_set": [{"path": "src/ui/button.js", "type": "M"}, {"path": "src/index.js", "type": "M"}],
            }
        ],
    )
    bundle = make_bundle(esbuild_bundle_files(stacks()["debugId"]))
    create_artifact_bundle(org, sha1(bundle), bundle, [web])
    from .conftest import make_envelope

    event = js_event(stacks()["stacks"]["debugid_run"], debug_id=stacks()["debugId"])
    client = api(member)
    from rest_framework.test import APIClient

    ingest_client = APIClient()
    with django_capture_on_commit_callbacks(execute=True):
        ingest_client.post(
            f"/api/{web.pk}/envelope/?sentry_key={web.keys.first().public_key}",
            data=make_envelope([event]),
            content_type="application/x-sentry-envelope",
        )
    issue = Issue.objects.get(project=web)
    data = client.get(f"/api/orgs/{org.slug}/projects/web/issues/{issue.pk}/suspect-commits").json()
    assert data["releases"] == ["web@1"]
    files = {f["filename"] for f in data["commits"][0]["files"]}
    assert files == {"src/ui/button.js", "src/index.js"}


def test_suspect_commits_empty_without_releases(api, org, project, member, stored):
    stored(exception_event())
    issue = Issue.objects.get()
    data = api(member).get(f"/api/orgs/{org.slug}/projects/{project.slug}/issues/{issue.pk}/suspect-commits").json()
    assert data == {"releases": [], "commits": []}


def test_path_matching_rules():
    from releases.suspects import match_score, normalize_path

    assert normalize_path("webpack://app/./src/App.tsx") == "src/App.tsx"
    assert normalize_path("https://x.com/static/js/a.js?v=1") == "static/js/a.js"
    assert normalize_path("~/src/a.js") == "src/a.js"
    assert normalize_path("../../src/a.js") == "src/a.js"
    assert match_score("src/ui/button.js", "web/src/ui/button.js") == 3
    assert match_score("lib/index.js", "src/index.js") == 0  # basename only, both with directories
    assert match_score("index.js", "src/index.js") == 1


# --- event symbolication + debug files --------------------------------------------------------


def test_event_symbolication_endpoint(api, org, member, django_capture_on_commit_callbacks):
    web = create_project(org, "Web", "javascript")
    bundle = make_bundle(esbuild_bundle_files(stacks()["debugId"]))
    create_artifact_bundle(org, sha1(bundle), bundle, [web])
    from rest_framework.test import APIClient

    from .conftest import make_envelope

    event = js_event(stacks()["stacks"]["debugid_run"], debug_id=stacks()["debugId"])
    APIClient().post(
        f"/api/{web.pk}/envelope/?sentry_key={web.keys.first().public_key}",
        data=make_envelope([event]),
        content_type="application/x-sentry-envelope",
    )
    data = api(member).get(f"/api/orgs/{org.slug}/projects/web/events/{event['event_id']}/symbolication").json()
    assert data["hasRawStacktrace"] is True
    raw = data["exceptions"][0]["rawStacktrace"]["frames"]
    assert raw[-1]["function"] == "a" and raw[-1]["absPath"].endswith("app.min.js") and "inApp" in raw[-1]
    assert data["exceptions"][0]["frames"][-1] == {
        "symbolicated": True,
        "sourcemap": "~/assets/app.min.js.map",
        "resolvedWith": "debug-id",
        "image": None,
    }
    assert data["images"][0]["type"] == "sourcemap" and data["errors"] == []
    assert api(member).get(f"/api/orgs/{org.slug}/projects/web/events/{'0' * 32}/symbolication").status_code == 404


def test_debug_files_list_and_delete(api, org, project, member, admin_user):
    create_debug_file(project, fixture_bytes("native/crash.elf"), "crash.elf")
    create_debug_file(project, fixture_bytes("native/crash.sym"), "crash.sym")
    url = f"/api/orgs/{org.slug}/projects/{project.slug}/debug-files"
    listing = api(member).get(url).json()
    assert listing["total"] == 2 and {d["kind"] for d in listing["results"]} == {"elf", "breakpad"}
    assert api(member).get(f"{url}?kind=elf").json()["total"] == 1
    assert api(member).get(f"{url}?query=e5f296ae").json()["total"] == 2
    file_id = listing["results"][0]["id"]
    assert api(member).delete(f"{url}/{file_id}").status_code == 403
    assert api(admin_user).delete(f"{url}/{file_id}").status_code == 204
    assert DebugFile.objects.count() == 1


def test_cleanup_jobs(org, project):
    from datetime import timedelta

    from django.utils import timezone

    from symbols.models import FileChunk, StoredFile
    from symbols.services import cleanup_expired_chunks, cleanup_orphan_files, store_chunk, store_file

    store_chunk(org, b"chunk")
    FileChunk.objects.update(created_at=timezone.now() - timedelta(days=2))
    assert cleanup_expired_chunks() == 1 and not FileChunk.objects.exists()
    orphan = store_file(org, b"orphan")
    create_debug_file(project, fixture_bytes("native/crash.sym"), "crash.sym")
    StoredFile.objects.update(created_at=timezone.now() - timedelta(days=2))
    assert cleanup_orphan_files() == 1
    assert not StoredFile.objects.filter(pk=orphan.pk).exists() and StoredFile.objects.count() == 1
    assert ArtifactBundle.objects.count() == 0 and ReleaseProject.objects.count() == 0


# --- regressions and team visibility ----------------------------------------------------------


def test_regressions_are_counted_per_release(api, org, project, member, stored):
    stored(exception_event(release="backend@1.0"))
    issue = Issue.objects.get()
    Issue.objects.filter(pk=issue.pk).update(status=IssueStatus.RESOLVED)
    stored(exception_event(release="backend@1.1"))
    assert Issue.objects.get().status == IssueStatus.UNRESOLVED
    from releases.models import ReleaseRegression

    regression = ReleaseRegression.objects.get()
    assert regression.release == "backend@1.1" and regression.issue_id == issue.pk
    client = api(member)
    listing = client.get(f"/api/orgs/{org.slug}/releases?project={project.slug}").json()
    by_version = {r["version"]: r for r in listing["results"]}
    assert by_version["backend@1.1"]["regressions"] == 1 and by_version["backend@1.1"]["newIssues"] == 0
    assert by_version["backend@1.0"]["regressions"] == 0 and by_version["backend@1.0"]["newIssues"] == 1
    url = f"/api/orgs/{org.slug}/releases/backend@1.1/issues?project={project.slug}"
    regressed = client.get(f"{url}&kind=regressed").json()
    assert [i["id"] for i in regressed] == [issue.pk]
    assert regressed[0]["regressedAt"] and regressed[0]["firstRelease"] == "backend@1.0"
    assert client.get(url).json() == []
    assert client.get(f"{url}&kind=bogus").status_code == 400


def test_regressions_follow_retention(org, project, stored, settings):
    from datetime import timedelta

    from django.utils import timezone

    from releases.models import ReleaseRegression
    from releases.services import cleanup_old_regressions
    from warden.retention import project_data

    assert "releases.regressions" in {k.name for k in project_data()}
    stored(exception_event(release="backend@1.0"))
    issue = Issue.objects.get()
    ReleaseRegression.objects.create(project=project, issue=issue, release="backend@1.0")
    ReleaseRegression.objects.create(
        project=project,
        issue=issue,
        release="backend@0.1",
        created_at=timezone.now() - timedelta(days=settings.EVENT_RETENTION_DAYS + 1),
    )
    assert cleanup_old_regressions() == 1
    assert list(ReleaseRegression.objects.values_list("release", flat=True)) == ["backend@1.0"]


def test_releases_respect_team_visibility(api, org, project, member, stored, make_token, bearer):
    from orgs.models import Team, TeamMembership

    hidden = create_project(org, "Hidden", "python")
    get_or_create_release(org, "shared@1", [project, hidden])
    get_or_create_release(org, "hidden@1", [hidden])
    org.open_membership = False
    org.save(update_fields=["open_membership"])
    team = Team.objects.create(organization=org, name="Core", slug="core")
    team.projects.add(project)
    TeamMembership.objects.create(team=team, user=member)
    client = api(member)
    listing = client.get(f"/api/orgs/{org.slug}/releases").json()
    assert [r["version"] for r in listing["results"]] == ["shared@1"]
    assert [p["slug"] for p in listing["results"][0]["projects"]] == [project.slug]
    assert client.get(f"/api/orgs/{org.slug}/releases/hidden@1").status_code == 404
    assert client.get(f"/api/orgs/{org.slug}/releases/hidden@1/commits").status_code == 404
    assert client.get(f"/api/orgs/{org.slug}/releases?project={hidden.slug}").status_code == 404
    assert client.get(f"/api/orgs/{org.slug}/releases/shared@1").status_code == 200
    # Personal tokens see the same projects; organization tokens (CI) see all of them.
    user_api = bearer(make_token(user=member, scopes=["org:read", "project:read", "project:releases"]))
    slugs = [p["slug"] for p in user_api.get(f"/api/0/organizations/{org.slug}/projects/").json()]
    assert slugs == [project.slug]
    assert user_api.get(f"/api/0/projects/{org.slug}/{hidden.slug}/").status_code == 404
    versions = [r["version"] for r in user_api.get(f"/api/0/organizations/{org.slug}/releases/").json()]
    assert versions == ["shared@1"]
    assert user_api.get(f"/api/0/organizations/{org.slug}/releases/hidden@1/").status_code == 404
    response = user_api.post(
        f"/api/0/organizations/{org.slug}/releases/", {"version": "x@1", "projects": [hidden.slug]}, format="json"
    )
    assert response.status_code == 400
    ci = bearer(make_token(org=org))
    assert len(ci.get(f"/api/0/organizations/{org.slug}/projects/").json()) == 2
