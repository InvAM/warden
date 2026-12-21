"""Session replays: web API, retention and an end-to-end run over HTTP with the real SDK envelopes."""

import gzip
import json
import urllib.request
from datetime import timedelta

import pytest
import sentry_sdk
from django.utils import timezone

from access.models import AuditLogEntry
from issues.models import Event
from orgs.models import Organization
from orgs.services import create_project
from replays import services
from replays.models import Replay, ReplayDropStat, ReplaySegment, ReplaySettings
from tests.test_replays_ingest import BUFFER_ID, PLAIN_ERROR, PLAIN_ID, fixture
from warden.retention import project_data


@pytest.fixture(autouse=True)
def _reset_sentry_scopes():
    yield
    # Once a test installed the SDK's Django integration, test-client requests leave their transaction name on
    # the SDK scopes of this thread; clear it so it does not become the culprit of later SDK tests.
    sentry_sdk.get_isolation_scope().clear()
    sentry_sdk.get_current_scope().clear()


@pytest.fixture
def replays_on(project):
    return ReplaySettings.objects.create(project=project, enabled=True)


@pytest.fixture
def loaded(project, replays_on, ingest):
    for kind in ("plain", "buffer"):
        for body in fixture(kind):
            assert ingest(body).status_code == 200
    return project


def base(org, project) -> str:
    return f"/api/orgs/{org.slug}/projects/{project.slug}/replays"


# --- settings ---------------------------------------------------------------------------------


def test_settings_default_off(api, org, project, member):
    data = api(member).get(f"{base(org, project)}/settings").json()
    assert data["enabled"] is False
    assert data["requireMasking"] is True
    assert data["canEdit"] is False
    assert data["updatedAt"] is None
    assert data["drops"]["total"] == 0
    assert {"id": "disabled", "label": "Grabaciones desactivadas"} in data["drops"]["reasons"]


def test_settings_update_requires_admin(api, org, project, member, admin_user):
    url = f"{base(org, project)}/settings"
    assert api(member).put(url, {"enabled": True}, format="json").status_code == 403
    response = api(admin_user).put(url, {"enabled": True}, format="json")
    assert response.status_code == 200, response.content
    assert response.json()["enabled"] is True and response.json()["canEdit"] is True
    assert ReplaySettings.objects.get(project=project).enabled is True
    entry = AuditLogEntry.objects.get(action="replays.update")
    assert entry.data == {"enabled": True}
    response = api(admin_user).patch(url, {"requireMasking": "nope"}, format="json")
    assert response.status_code == 400


def test_settings_report_drops_and_usage(api, org, project, member, ingest):
    for body in fixture("plain"):
        ingest(body)
    data = api(member).get(f"{base(org, project)}/settings").json()
    assert data["drops"]["byReason"] == {"disabled": 4}
    assert data["drops"]["total"] == 4
    assert data["usage"] == {"replays": 0, "segments": 0, "storedBytes": 0}


def test_non_members_get_404(api, org, project, outsider):
    assert api(outsider).get(base(org, project)).status_code == 404
    assert api(outsider).get(f"{base(org, project)}/settings").status_code == 404
    assert api().get(base(org, project)).status_code in (401, 403)


# --- list and detail --------------------------------------------------------------------------


def test_list(api, org, loaded, member):
    data = api(member).get(base(org, loaded)).json()
    assert data["total"] == 2
    by_id = {r["id"]: r for r in data["results"]}
    plain = by_id[PLAIN_ID]
    assert plain["errorCount"] == 1
    assert plain["environment"] == "qa"
    assert plain["release"] == "tienda@1.4.0"
    assert plain["browser"] == {"name": "Chrome", "version": "155.0.0.0"}
    assert plain["os"]["name"] == "Windows"
    assert plain["user"] == {"id": "u-42"}
    assert plain["segmentCount"] == 4
    assert 27_000 < plain["durationMs"] < 30_000
    assert plain["url"].startswith("http://[ip]:8108/tienda/")
    assert by_id[BUFFER_ID]["replayType"] == "buffer"


def test_list_filters_and_sorts(api, org, loaded, member):
    client = api(member)
    url = base(org, loaded)
    assert client.get(url, {"query": PLAIN_ID}).json()["total"] == 1
    assert client.get(url, {"query": "session=0"}).json()["results"][0]["id"] == BUFFER_ID
    assert client.get(url, {"query": "u-42"}).json()["total"] == 2
    assert client.get(url, {"environment": "prod"}).json()["total"] == 0
    assert client.get(url, {"errors": "true"}).json()["total"] == 2
    durations = [r["durationMs"] for r in client.get(url, {"sort": "duration"}).json()["results"]]
    assert durations == sorted(durations, reverse=True)
    newest = client.get(url).json()["results"]
    assert newest[0]["startedAt"] >= newest[1]["startedAt"]
    assert client.get(url, {"sort": "oldest"}).json()["results"] == newest[::-1]
    assert client.get(url, {"sort": "bogus"}).status_code == 400


def test_detail_with_timeline_and_errors(api, org, loaded, member):
    data = api(member).get(f"{base(org, loaded)}/{PLAIN_ID}").json()
    assert data["id"] == PLAIN_ID
    assert data["errorIds"] == [PLAIN_ERROR]
    event = Event.objects.get(event_id=PLAIN_ERROR)
    assert data["errors"] == [
        {
            "eventId": PLAIN_ERROR,
            "issueId": event.issue_id,
            "shortId": data["errors"][0]["shortId"],
            "title": "TypeError: No se pudo procesar el pago: tarjeta undefined",
            "level": "error",
            "timestamp": data["errors"][0]["timestamp"],
        }
    ]
    assert data["masking"] == {"maskAllText": True, "maskAllInputs": True, "blockAllMedia": True}
    timeline = data["timeline"]
    kinds = {item["kind"] for item in timeline}
    assert {"click", "input", "console", "navigation", "network", "error", "multiClick", "slowClick"} <= kinds
    offsets = [item["offsetMs"] for item in timeline]
    assert offsets == sorted(offsets)
    console = [(i["level"], i["message"]) for i in timeline if i["kind"] == "console"]
    assert console == [
        ("log", "added item 1"),
        ("log", "added item 2"),
        ("warning", "entering checkout"),
        ("error", "payment failed, throwing"),
    ]
    error = next(i for i in timeline if i["kind"] == "error")
    assert error["data"]["eventId"] == PLAIN_ERROR and error["data"]["issueId"] == event.issue_id
    assert 20_000 < error["offsetMs"] < 22_000
    network = next(i for i in timeline if i["kind"] == "network")
    assert network["message"] == "GET /cart.json?add=1"
    assert network["data"]["statusCode"] == 200


def test_detail_accepts_dashed_ids_and_404s(api, org, loaded, member):
    client = api(member)
    dashed = f"{PLAIN_ID[:8]}-{PLAIN_ID[8:12]}-{PLAIN_ID[12:16]}-{PLAIN_ID[16:20]}-{PLAIN_ID[20:]}"
    assert client.get(f"{base(org, loaded)}/{dashed}").status_code == 200
    assert client.get(f"{base(org, loaded)}/{'0' * 32}").status_code == 404
    assert client.get(f"{base(org, loaded)}/{'0' * 32}/recording").status_code == 404


def test_recording_is_all_segments_in_order(api, org, loaded, member):
    response = api(member).get(f"{base(org, loaded)}/{PLAIN_ID}/recording")
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    events = json.loads(response.content)
    assert len(events) == 65 + 21 + 24 + 3
    assert events[0]["type"] == 0 and any(e["type"] == 2 for e in events)
    partial = json.loads(api(member).get(f"{base(org, loaded)}/{PLAIN_ID}/recording", {"segment": 3}).content)
    assert len(partial) == 3


def test_recording_gzip(api, org, loaded, member):
    response = api(member).get(f"{base(org, loaded)}/{PLAIN_ID}/recording", HTTP_ACCEPT_ENCODING="gzip, br")
    assert response["Content-Encoding"] == "gzip"
    assert len(json.loads(gzip.decompress(response.content))) == 113


def test_delete_is_reserved_to_pattern(api, org, loaded, member, admin_user, pattern_admin):
    url = f"{base(org, loaded)}/{PLAIN_ID}"
    assert api(member).delete(url).status_code == 403
    assert api(admin_user).delete(url).status_code == 403
    assert api(pattern_admin).delete(url).status_code == 204
    assert not Replay.objects.filter(replay_id=PLAIN_ID).exists()
    assert not ReplaySegment.objects.filter(replay__replay_id=PLAIN_ID).exists()


def test_other_project_replays_are_not_visible(api, org, loaded, member):
    other = create_project(org, "Otro", "javascript")
    assert api(member).get(base(org, other)).json()["total"] == 0
    assert api(member).get(f"{base(org, other)}/{PLAIN_ID}").status_code == 404


# --- retention --------------------------------------------------------------------------------


def test_models_are_registered_for_privacy_retention():
    kinds = {k.name: k for k in project_data()}
    assert kinds["replays.replays"].model is Replay
    assert kinds["replays.segments"].model is ReplaySegment


def test_cleanup_deletes_old_replays_segments_and_stats(loaded, settings):
    settings.EVENT_RETENTION_DAYS = 30
    now = timezone.now()
    # The fixtures are real SDK envelopes with fixed timestamps; reset them to "now" so only the rows aged below expire.
    Replay.objects.update(started_at=now)
    ReplaySegment.objects.update(timestamp=now)
    Replay.objects.filter(replay_id=PLAIN_ID).update(started_at=now - timedelta(days=31))
    ReplaySegment.objects.filter(replay__replay_id=BUFFER_ID, segment_id=2).update(timestamp=now - timedelta(days=40))
    ReplayDropStat.objects.create(project=loaded, date=(now - timedelta(days=100)).date(), reason="disabled", count=1)
    counts = services.cleanup(now)
    assert counts == {"replays": 1, "segments": 1, "dropStats": 1}
    assert list(Replay.objects.values_list("replay_id", flat=True)) == [BUFFER_ID]
    assert ReplaySegment.objects.filter(replay__replay_id=PLAIN_ID).count() == 0


def test_replay_retention_can_be_shorter(loaded, settings):
    settings.EVENT_RETENTION_DAYS = 30
    settings.REPLAYS_RETENTION_DAYS = 7
    now = timezone.now()
    Replay.objects.filter(replay_id=PLAIN_ID).update(started_at=now - timedelta(days=8))
    ReplaySegment.objects.filter(replay__replay_id=PLAIN_ID).update(timestamp=now - timedelta(days=8))
    services.cleanup(now)
    assert not Replay.objects.filter(replay_id=PLAIN_ID).exists()
    settings.REPLAYS_RETENTION_DAYS = 90  # never longer than EVENT_RETENTION_DAYS
    from replays import conf

    assert conf.retention_days() == 30


def test_privacy_per_project_retention_covers_replays(loaded):
    from privacy.jobs import retention_job
    from privacy.models import PrivacySettings

    PrivacySettings.objects.create(project=loaded, retention_days=1)
    old = timezone.now() - timedelta(days=3)
    Replay.objects.update(started_at=old)
    ReplaySegment.objects.update(timestamp=old)
    retention_job()
    assert not Replay.objects.exists()
    assert not ReplaySegment.objects.exists()


# --- end to end over HTTP ---------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_end_to_end_browser_envelopes_over_http(live_server, client, make_user):
    """The envelopes captured from @sentry/browser are posted over real HTTP like the browser does
    (CORS preflight, `text/plain` body, key in the query string), then read back through the web API."""
    from orgs.models import Membership, Role

    org = Organization.objects.create(name="Tienda")
    project = create_project(org, "Web", "javascript")
    ReplaySettings.objects.create(project=project, enabled=True)
    key = project.keys.get()
    url = f"{live_server.url}/api/{project.pk}/envelope/?sentry_key={key.public_key}&sentry_version=7"

    preflight = urllib.request.Request(url, method="OPTIONS", headers={"Origin": "http://127.0.0.1:8108"})
    with urllib.request.urlopen(preflight) as response:
        assert response.status == 200
        assert response.headers["Access-Control-Allow-Origin"] == "*"
    for body in fixture("compressed"):
        request = urllib.request.Request(
            url, data=body, method="POST", headers={"Content-Type": "text/plain;charset=UTF-8"}
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 200

    user = make_user("ana@pattern.pe", "Ana")
    Membership.objects.create(organization=org, user=user, role=Role.MEMBER)
    client.force_login(user)
    listing = client.get(f"/api/orgs/{org.slug}/projects/{project.slug}/replays").json()
    assert listing["total"] == 1
    replay = listing["results"][0]
    assert replay["errorCount"] == 1 and replay["segmentCount"] == 4
    detail = client.get(f"/api/orgs/{org.slug}/projects/{project.slug}/replays/{replay['id']}").json()
    assert detail["errors"][0]["title"].startswith("TypeError")
    events = client.get(f"/api/orgs/{org.slug}/projects/{project.slug}/replays/{replay['id']}/recording").json()
    assert sum(1 for e in events if e["type"] == 2) == 1  # one full snapshot, then incremental events
    assert Event.objects.get(project=project).data["contexts"]["replay"]["replay_id"] == replay["id"]
