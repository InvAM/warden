"""Sentry-compatible `/api/0/` endpoints (the subset used by sentry-cli)."""

import gzip
import io
import zipfile

import pytest

from issues.models import Issue, IssueStatus
from orgs.models import Organization
from orgs.services import create_project
from releases.models import Commit, Deploy, Release, ReleaseCommit, ReleaseHeadCommit
from symbols.models import ArtifactBundle, ArtifactBundleEntry, DebugFile, FileChunk, ReleaseFile

from .conftest import exception_event
from .releases_support import chunked, esbuild_bundle_files, fixture_bytes, make_bundle, sha1, upload_chunks

pytestmark = pytest.mark.usefixtures("warden_files")


@pytest.fixture
def ci(org, make_token, bearer):
    return bearer(make_token(org=org))


@pytest.fixture
def web(org):
    return create_project(org, "Web", "javascript")


def _new_release(ci, org, version="web@1.0.0", projects=("web",), **extra):
    return ci.post(
        f"/api/0/organizations/{org.slug}/releases/",
        {"version": version, "projects": list(projects), **extra},
        format="json",
    )


# --- organizations / projects -----------------------------------------------------------------


def test_organizations_and_projects(ci, org, project, web):
    response = ci.get("/api/0/organizations/")
    assert response.status_code == 200
    assert response.json()[0]["slug"] == org.slug
    assert 'rel="next"; results="false"' in response["Link"]
    detail = ci.get(f"/api/0/organizations/{org.slug}/").json()
    assert {"id", "slug", "name", "dateCreated", "isEarlyAdopter", "require2FA", "requireEmailVerification"} <= set(
        detail
    )
    projects = ci.get(f"/api/0/organizations/{org.slug}/projects/").json()
    assert sorted(p["slug"] for p in projects) == ["backend", "web"]
    assert all(isinstance(p["id"], str) for p in projects)
    assert ci.get(f"/api/0/projects/{org.slug}/web/").json()["platform"] == "javascript"
    assert ci.get(f"/api/0/projects/{org.slug}/nope/").status_code == 404
    assert ci.get(f"/api/0/organizations/{org.slug}/repos/").json() == []


def test_pagination_cursor(ci, org):
    for i in range(3):
        create_project(org, f"P{i}", "other")
    first = ci.get(f"/api/0/organizations/{org.slug}/projects/?per_page=2")
    assert len(first.json()) == 2 and 'rel="next"; results="true"; cursor="0:2:0"' in first["Link"]
    second = ci.get(f"/api/0/organizations/{org.slug}/projects/?per_page=2&cursor=0:2:0")
    assert len(second.json()) == 1 and 'rel="next"; results="false"' in second["Link"]


# --- releases ---------------------------------------------------------------------------------


def test_release_create_list_info_update_delete(ci, org, web, project):
    response = _new_release(ci, org, url="https://example.com/r", dateStarted="2026-10-01T10:00:00Z")
    assert response.status_code == 201
    body = response.json()
    assert body["version"] == "web@1.0.0" and body["projects"][0]["slug"] == "web"
    assert body["dateReleased"] is None and body["url"] == "https://example.com/r"
    # Creating again adds projects and answers 208, like Sentry.
    again = _new_release(ci, org, projects=[str(project.pk)])
    assert again.status_code == 208
    assert {p["slug"] for p in again.json()["projects"]} == {"web", "backend"}
    listing = ci.get(f"/api/0/organizations/{org.slug}/releases/").json()
    assert [r["version"] for r in listing] == ["web@1.0.0"]
    assert ci.get(f"/api/0/projects/{org.slug}/web/releases/").json()[0]["version"] == "web@1.0.0"
    assert ci.get(f"/api/0/organizations/{org.slug}/releases/?query=nomatch").json() == []
    info = ci.get(f"/api/0/organizations/{org.slug}/releases/web@1.0.0/")
    assert info.status_code == 200 and info.json()["versionInfo"]["package"] == "web"
    finalized = ci.put(
        f"/api/0/organizations/{org.slug}/releases/web@1.0.0/",
        {"dateReleased": "2026-10-02T10:00:00Z", "ref": "main"},
        format="json",
    )
    assert finalized.json()["dateReleased"] == "2026-10-02T10:00:00.000Z" and finalized.json()["ref"] == "main"
    archived = ci.put(f"/api/0/organizations/{org.slug}/releases/web@1.0.0/", {"status": "archived"}, format="json")
    assert archived.json()["status"] == "archived"
    assert ci.get(f"/api/0/organizations/{org.slug}/releases/missing/").status_code == 404
    assert ci.delete(f"/api/0/organizations/{org.slug}/releases/web@1.0.0/").status_code == 204
    assert not Release.objects.exists()
    assert ci.delete(f"/api/0/organizations/{org.slug}/releases/web@1.0.0/").status_code == 404


def test_release_validation(ci, org, web):
    assert _new_release(ci, org, version="bad/version").status_code == 400
    assert _new_release(ci, org, version="latest").status_code == 400
    assert _new_release(ci, org, projects=["unknown"]).status_code == 400
    assert _new_release(ci, org, projects=[]).status_code == 400


def test_project_level_release_endpoints(ci, org, web):
    response = ci.post(f"/api/0/projects/{org.slug}/web/releases/", {"version": "2.0"}, format="json")
    assert response.status_code == 201
    assert ci.get(f"/api/0/projects/{org.slug}/web/releases/2.0/").status_code == 200
    assert ci.put(f"/api/0/projects/{org.slug}/web/releases/2.0/", {"ref": "x"}, format="json").status_code == 200
    assert ci.delete(f"/api/0/projects/{org.slug}/web/releases/2.0/").status_code == 204


def test_project_routes_accept_projects_in_payload(ci, org, web, project):
    """sentry-cli 2.x posts `projects` to the project route and then uses the org route for the release."""
    url = f"/api/0/projects/{org.slug}/web/releases/"
    response = ci.post(url, {"version": "3.0", "projects": ["web", project.slug]}, format="json")
    assert response.status_code == 201, response.content
    assert {p["slug"] for p in response.json()["projects"]} == {"web", project.slug}
    put = ci.put(f"/api/0/projects/{org.slug}/web/releases/3.0/", {"projects": ["web"]}, format="json")
    assert put.status_code == 200, put.content


def test_user_token_release_delete_needs_admin(org, web, member, admin_user, make_token, bearer):
    member_client = bearer(make_token(user=member))
    assert _new_release(member_client, org).status_code == 201
    assert member_client.delete(f"/api/0/organizations/{org.slug}/releases/web@1.0.0/").status_code == 403
    admin_client = bearer(make_token(user=admin_user))
    assert admin_client.delete(f"/api/0/organizations/{org.slug}/releases/web@1.0.0/").status_code == 204
    assert Release.objects.count() == 0


COMMITS = [
    {
        "id": "b" * 40,
        "repository": "pattern/web",
        "message": "Fix button",
        "author_name": "Ana",
        "author_email": "ana@pattern.pe",
        "timestamp": "2026-10-02T09:00:00-05:00",
        "patch_set": [{"path": "src/ui/button.js", "type": "M"}, {"path": "src/new.js", "type": "A"}],
    },
    {
        "id": "a" * 40,
        "repository": "pattern/web",
        "message": "Initial",
        "author_name": "Beto",
        "author_email": "beto@pattern.pe",
        "timestamp": "2026-10-01T09:00:00-05:00",
        "patch_set": [{"path": "src/index.js", "type": "A"}],
    },
]


def test_set_commits_and_previous_with_commits(ci, org, web):
    _new_release(ci, org, version="1.0")
    url = f"/api/0/organizations/{org.slug}/releases/1.0/"
    assert ci.get(f"{url}previous-with-commits/").json() == {}
    response = ci.put(url, {"commits": COMMITS}, format="json")
    assert response.status_code == 200
    body = response.json()
    assert body["commitCount"] == 2 and body["lastCommit"]["id"] == "b" * 40
    assert {a["email"] for a in body["authors"]} == {"ana@pattern.pe", "beto@pattern.pe"}
    commit = Commit.objects.get(key="b" * 40)
    assert commit.repository.name == "pattern/web" and commit.date_added.isoformat().startswith("2026-10-02T14:00")
    assert sorted(commit.file_changes.values_list("filename", "type")) == [
        ("src/new.js", "A"),
        ("src/ui/button.js", "M"),
    ]
    listed = ci.get(f"{url}commits/").json()
    assert [c["id"] for c in listed] == ["b" * 40, "a" * 40]
    # Replacing the commits keeps a single list.
    ci.put(url, {"commits": COMMITS[:1]}, format="json")
    assert ReleaseCommit.objects.filter(release__version="1.0").count() == 1
    _new_release(ci, org, version="1.1")
    previous = ci.get(f"/api/0/organizations/{org.slug}/releases/1.1/previous-with-commits/").json()
    assert previous["version"] == "1.0" and previous["lastCommit"]["id"] == "b" * 40


def test_set_refs(ci, org, web):
    _new_release(ci, org, version="1.0")
    refs = [{"repository": "pattern/web", "commit": "c" * 40, "previousCommit": "b" * 40}]
    response = ci.put(f"/api/0/organizations/{org.slug}/releases/1.0/", {"refs": refs}, format="json")
    assert response.status_code == 200
    head = ReleaseHeadCommit.objects.get()
    assert head.commit.key == "c" * 40 and head.previous_commit == "b" * 40


def test_deploys(ci, org, web):
    _new_release(ci, org, version="1.0")
    url = f"/api/0/organizations/{org.slug}/releases/1.0/deploys/"
    assert ci.post(url, {"name": "x"}, format="json").status_code == 400
    response = ci.post(
        url,
        {"environment": "production", "name": "Deploy 1", "url": "https://ci/1", "dateStarted": "2026-10-02T10:00:00Z"},
        format="json",
    )
    assert response.status_code == 201
    assert response.json()["environment"] == "production" and response.json()["dateFinished"]
    ci.post(url, {"environment": "staging"}, format="json")
    deploys = ci.get(url).json()
    assert {d["environment"] for d in deploys} == {"production", "staging"}
    assert Deploy.objects.count() == 2
    release = ci.get(f"/api/0/organizations/{org.slug}/releases/1.0/").json()
    assert release["deployCount"] == 2 and release["lastDeploy"]["environment"] == "staging"
    assert ci.post(f"/api/0/organizations/{org.slug}/releases/nope/deploys/", {"environment": "p"}).status_code == 404


# --- chunk upload + assemble ------------------------------------------------------------------


def test_chunk_upload_options(ci, org):
    options = ci.get(f"/api/0/organizations/{org.slug}/chunk-upload/").json()
    assert options["hashAlgorithm"] == "sha1" and options["compression"] == ["gzip"]
    assert options["url"] == f"/api/0/organizations/{org.slug}/chunk-upload/"
    assert {"artifact_bundles", "debug_files", "release_files", "proguard"} <= set(options["accept"])
    assert options["chunkSize"] <= options["maxRequestSize"]


def test_chunk_upload_plain_gzip_and_checksum_mismatch(ci, org):
    plain = upload_chunks(ci, org.slug, b"hello world " * 300, size=1000)
    zipped = upload_chunks(ci, org.slug, b"other data " * 300, size=1000, gzip_chunks=True)
    assert FileChunk.objects.filter(checksum__in=plain + zipped).count() == len(set(plain + zipped))
    bad = io.BytesIO(b"abc")
    bad.name = "0" * 40
    response = ci.post(f"/api/0/organizations/{org.slug}/chunk-upload/", {"file": [bad]}, format="multipart")
    assert response.status_code == 400
    broken = io.BytesIO(b"not gzip")
    broken.name = sha1(b"x")
    response = ci.post(f"/api/0/organizations/{org.slug}/chunk-upload/", {"file_gzip": [broken]}, format="multipart")
    assert response.status_code == 400
    assert ci.post(f"/api/0/organizations/{org.slug}/chunk-upload/", {}, format="multipart").status_code == 400


def test_artifact_bundle_assemble_flow(ci, org, web):
    bundle = make_bundle(esbuild_bundle_files("50a6bea6-b701-5e67-bc73-e6fa10ab0e80"), org=org.slug)
    checksum = sha1(bundle)
    chunks = [sha1(c) for c in (bundle[:2000], bundle[2000:])]
    url = f"/api/0/organizations/{org.slug}/artifactbundle/assemble/"
    payload = {"checksum": checksum, "chunks": chunks, "projects": ["web"], "version": "web@1.0.0"}
    first = ci.post(url, payload, format="json").json()
    assert first["state"] == "not_found" and first["missingChunks"] == chunks
    upload_chunks(ci, org.slug, bundle, size=2000)
    done = ci.post(url, payload, format="json").json()
    assert done == {"state": "ok", "missingChunks": [], "detail": None}
    bundle_obj = ArtifactBundle.objects.get()
    assert bundle_obj.release == "web@1.0.0" and bundle_obj.artifact_count == 2
    entries = {e.url: e for e in ArtifactBundleEntry.objects.all()}
    assert entries["~/assets/app.min.js"].debug_id == "50a6bea6-b701-5e67-bc73-e6fa10ab0e80"
    assert entries["~/assets/app.min.js.map"].file_type == "source_map"
    assert not FileChunk.objects.exists()  # chunks are dropped once assembled
    # Idempotent: the same bundle again is already there.
    assert ci.post(url, payload, format="json").json()["state"] == "ok"
    assert ArtifactBundle.objects.count() == 1


def test_artifact_bundle_assemble_errors(ci, org, web):
    url = f"/api/0/organizations/{org.slug}/artifactbundle/assemble/"
    assert ci.post(url, {"checksum": "x", "chunks": [], "projects": ["web"]}, format="json").status_code == 400
    assert ci.post(url, {"checksum": "a" * 40, "chunks": [], "projects": []}, format="json").status_code == 400
    data = b"not a zip at all"
    chunks = upload_chunks(ci, org.slug, data)
    response = ci.post(url, {"checksum": sha1(data), "chunks": chunks, "projects": ["web"]}, format="json").json()
    assert response["state"] == "error" and "zip" in response["detail"]
    wrong = ci.post(url, {"checksum": "b" * 40, "chunks": chunks, "projects": ["web"]}, format="json").json()
    assert wrong["state"] == "error"


def test_legacy_release_bundle_assemble(ci, org, web):
    _new_release(ci, org, version="1.0")
    bundle = make_bundle(esbuild_bundle_files(), sysb=False, release="1.0", dist="d1")
    chunks = upload_chunks(ci, org.slug, bundle, size=4096)
    url = f"/api/0/organizations/{org.slug}/releases/1.0/assemble/"
    response = ci.post(url, {"checksum": sha1(bundle), "chunks": chunks}, format="json").json()
    assert response["state"] == "ok"
    names = set(ReleaseFile.objects.values_list("name", "dist"))
    assert names == {("~/assets/app.min.js", "d1"), ("~/assets/app.min.js.map", "d1")}
    missing = ci.post(f"/api/0/organizations/{org.slug}/releases/nope/assemble/", {"checksum": "a" * 40, "chunks": []})
    assert missing.status_code == 404


# --- legacy release files ---------------------------------------------------------------------


def test_release_files_upload_list_download_delete(ci, org, web):
    _new_release(ci, org, version="1.0")
    url = f"/api/0/projects/{org.slug}/web/releases/1.0/files/"
    upload = io.BytesIO(b"console.log(1)")
    upload.name = "app.js"
    response = ci.post(
        url, {"file": upload, "name": "~/app.js", "header": ["Sourcemap:app.js.map"]}, format="multipart"
    )
    assert response.status_code == 201
    created = response.json()
    assert created["headers"] == {"Sourcemap": "app.js.map"} and created["sha1"] == sha1(b"console.log(1)")
    duplicate = io.BytesIO(b"x")
    duplicate.name = "app.js"
    assert ci.post(url, {"file": duplicate, "name": "~/app.js"}, format="multipart").status_code == 409
    org_url = f"/api/0/organizations/{org.slug}/releases/1.0/files/"
    assert [f["name"] for f in ci.get(org_url).json()] == ["~/app.js"]
    assert ci.get(f"{org_url}?checksum={'0' * 40}").json() == []
    download = ci.get(f"{org_url}{created['id']}/?download=1")
    assert download.status_code == 200 and download.content == b"console.log(1)"
    assert ci.get(f"{org_url}{created['id']}/").json()["name"] == "~/app.js"
    assert ci.delete(f"{org_url}{created['id']}/").status_code == 204
    assert not ReleaseFile.objects.exists()
    assert ci.get(f"/api/0/organizations/{org.slug}/releases/nope/files/").status_code == 404


def test_release_file_upload_needs_existing_release(ci, org, web):
    upload = io.BytesIO(b"x")
    upload.name = "a.js"
    response = ci.post(f"/api/0/organizations/{org.slug}/releases/2.0/files/", {"file": upload, "name": "~/a.js"})
    assert response.status_code == 404


# --- debug files ------------------------------------------------------------------------------


def _assemble_dif(ci, org, project, data: bytes, name: str, debug_id=None):
    url = f"/api/0/projects/{org.slug}/{project}/files/difs/assemble/"
    checksum = sha1(data)
    chunks = [sha1(c) for c in chunked(data, 4096)]
    spec = {"name": name, "chunks": chunks, **({"debug_id": debug_id} if debug_id else {})}
    first = ci.post(url, {checksum: spec}, format="json").json()[checksum]
    if first["state"] == "not_found":
        assert set(first["missingChunks"]) == set(chunks)  # duplicated chunks are listed once
        upload_chunks(ci, org.slug, data, size=4096)
        first = ci.post(url, {checksum: spec}, format="json").json()[checksum]
    return first


def test_difs_assemble_elf_macho_breakpad(ci, org, project):
    elf = _assemble_dif(ci, org, project.slug, fixture_bytes("native/crash.elf"), "crash.elf")
    assert elf["state"] == "ok"
    assert elf["dif"]["symbolType"] == "elf" and elf["dif"]["cpuName"] == "x86_64"
    assert {"symtab", "debug"} <= set(elf["dif"]["data"]["features"])
    macho = _assemble_dif(ci, org, project.slug, fixture_bytes("native/crash.macho"), "crash")
    assert macho["dif"]["symbolType"] == "macho" and macho["dif"]["cpuName"] == "arm64"
    sym = _assemble_dif(ci, org, project.slug, fixture_bytes("native/crash.sym"), "crash.sym")
    assert sym["dif"]["symbolType"] == "breakpad"
    # Uploading again is a no-op that reports the stored file.
    again = _assemble_dif(ci, org, project.slug, fixture_bytes("native/crash.elf"), "crash.elf")
    assert again["state"] == "ok" and again["dif"]["id"] == elf["dif"]["id"]
    assert DebugFile.objects.filter(project=project).count() == 3


def test_difs_assemble_proguard_uses_client_debug_id(ci, org, project):
    uuid = "4314f7d7-0022-5d29-a4d0-d315781fc999"
    result = _assemble_dif(
        ci, org, project.slug, fixture_bytes("proguard/mapping.txt"), f"/proguard/{uuid}.txt", debug_id=uuid
    )
    assert result["state"] == "ok" and result["dif"]["debugId"] == uuid and result["dif"]["symbolType"] == "proguard"


def test_difs_assemble_unknown_format_is_an_error(ci, org, project):
    result = _assemble_dif(ci, org, project.slug, b"\x00\x01garbage" * 10, "blob.bin")
    assert result["state"] == "error"


def test_dsyms_list_unknown_delete_and_legacy_upload(ci, org, project, admin_user, member, make_token, bearer):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("crash.sym", fixture_bytes("native/crash.sym"))
        zf.writestr("crash.elf", fixture_bytes("native/crash.elf"))
    archive.seek(0)
    archive.name = "difs.zip"
    url = f"/api/0/projects/{org.slug}/{project.slug}/files/dsyms/"
    response = ci.post(url, {"file": archive}, format="multipart")
    assert response.status_code == 201 and len(response.json()) == 2
    listing = ci.get(url).json()
    assert {d["symbolType"] for d in listing} == {"breakpad", "elf"}
    elf_sha = sha1(fixture_bytes("native/crash.elf"))
    unknown = ci.get(f"{url}unknown/?checksums={elf_sha}&checksums={'1' * 40}").json()
    assert unknown == {"missing": ["1" * 40]}
    file_id = listing[0]["id"]
    # Deleting needs project:write and an admin role.
    assert ci.delete(f"{url}?id={file_id}").status_code == 403
    member_client = bearer(make_token(user=member, scopes=["project:write"]))
    assert member_client.delete(f"{url}?id={file_id}").status_code == 403
    admin_client = bearer(make_token(user=admin_user, scopes=["project:write"]))
    assert admin_client.delete(f"{url}?id={file_id}").status_code == 204
    assert DebugFile.objects.count() == 1


def test_proguard_artifact_release_association(ci, org, project):
    uuid = "4314f7d7-0022-5d29-a4d0-d315781fc999"
    _assemble_dif(ci, org, project.slug, fixture_bytes("proguard/mapping.txt"), f"/proguard/{uuid}.txt", uuid)
    url = f"/api/0/projects/{org.slug}/{project.slug}/files/proguard-artifact-releases/"
    payload = {"release_name": "app@1.0+1", "proguard_uuid": uuid}
    assert ci.post(url, payload, format="json").status_code == 201
    assert ci.post(url, payload, format="json").status_code == 409
    assert DebugFile.objects.get().data["releases"] == ["app@1.0+1"]
    assert ci.post(url, {"release_name": "x", "proguard_uuid": "0" * 32}, format="json").status_code == 404


# --- issues / events --------------------------------------------------------------------------


def test_issues_list_and_bulk_update(org, project, member, make_token, bearer, send_event):
    send_event(exception_event("ValueError", "one"))
    send_event(exception_event("KeyError", "two", frames=[{"filename": "b.py", "function": "g", "in_app": True}]))
    client = bearer(make_token(user=member, scopes=["event:read", "event:write"]))
    url = f"/api/0/projects/{org.slug}/{project.slug}/issues/"
    issues = client.get(url).json()
    assert len(issues) == 2 and issues[0]["shortId"].startswith("BACKEND-")
    first = Issue.objects.order_by("id").first()
    response = client.put(f"{url}?id={first.pk}", {"status": "resolved"}, format="json")
    assert response.status_code == 200 and response.json()["updated"] == 1
    assert Issue.objects.get(pk=first.pk).status == IssueStatus.RESOLVED
    assert len(client.get(url).json()) == 1  # default query is:unresolved
    assert len(client.get(f"{url}?query=is:resolved").json()) == 1
    client.put(f"{url}?status=unresolved", {"status": "muted"}, format="json")
    assert Issue.objects.filter(status=IssueStatus.IGNORED).count() == 1
    assert client.put(url, {"status": "bogus"}, format="json").status_code == 400
    read_only = bearer(make_token(user=member, scopes=["event:read"]))
    assert read_only.put(url, {"status": "resolved"}, format="json").status_code == 403


def test_events_list(org, project, member, make_token, bearer, send_event):
    event_id = send_event(exception_event(tags={"feature": "x"}))
    client = bearer(make_token(user=member, scopes=["event:read"]))
    events = client.get(f"/api/0/projects/{org.slug}/{project.slug}/events/").json()
    assert events[0]["eventID"] == event_id
    assert {"key": "feature", "value": "x"} in events[0]["tags"]


# --- fallbacks --------------------------------------------------------------------------------


def test_unknown_and_unsupported_endpoints(ci, org):
    unknown = ci.get(f"/api/0/organizations/{org.slug}/something-new/")
    assert unknown.status_code == 404 and "docs/features/releases.md" in unknown.json()["detail"]
    unsupported = ci.post(f"/api/0/organizations/{org.slug}/monitors/", {}, format="json")
    assert unsupported.status_code == 501 and "no implementa" in unsupported.json()["detail"]
    assert ci.get("/api/0/users/me/regions/").status_code == 404


def test_cross_org_access_is_404(ci, org):
    other = Organization.objects.create(name="Other")
    create_project(other, "Secret", "other")
    assert ci.get(f"/api/0/projects/{other.slug}/secret/").status_code == 404
    assert ci.get(f"/api/0/organizations/{other.slug}/chunk-upload/").status_code == 404


def test_gzip_chunk_roundtrip_is_byte_exact(ci, org, web):
    data = gzip.compress(b"payload") * 50
    chunks = upload_chunks(ci, org.slug, data, size=333, gzip_chunks=True)
    from symbols.services import assemble_bytes

    assert assemble_bytes(Organization.objects.get(pk=org.pk), sha1(data), chunks) == data
