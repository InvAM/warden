"""Profiling ingestion: envelope items, normalization, scrubbing, quota, dedupe, retention and blobs."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from ingest import hooks
from profiling import conf, jobs
from profiling.ingestion import handle_profile_item
from profiling.models import FunctionStat, Profile, ProfileQuotaWindow, ProfilingSettings, TransactionStat
from profiling.storage import get_storage, load_document
from tests.conftest import make_envelope
from tests.profiling_support import fresh, load_fixture, profile_item, profile_storage  # noqa: F401 (fixture)
from warden.periodic import jobs as periodic_jobs
from warden.retention import project_data

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("profile_storage")]

TXN = load_fixture("python_transaction_profile.json")
CHUNK = load_fixture("python_profile_chunk.json")
NODE_CHUNK = load_fixture("node_profile_chunk.json")


def send(ingest, payload, item_type="profile", **headers):
    response = ingest(make_envelope(extra_items=[profile_item(payload, item_type, **headers)]))
    assert response.status_code == 200
    return response


@pytest.fixture
def scrubbers(monkeypatch):
    """Replace the registered payload scrubbers for one test."""

    def _set(*fns):
        monkeypatch.setattr(hooks, "_payload_scrubbers", list(fns))

    return _set


def test_transaction_profile_is_stored(ingest, project):
    send(ingest, fresh(TXN))
    profile = Profile.objects.get(project=project)
    assert profile.kind == "transaction"
    assert profile.profile_id == "1802e6dc2e034b52bc93382bcda6c3fb"
    assert profile.transaction_name == "POST /checkout"
    assert profile.transaction_id == "37fefec649564e03acb410c717ba07c3"
    assert profile.trace_id == "e1f2d5014254449b80c2449d52457753"
    assert profile.active_thread_id == "14924"
    assert (profile.environment, profile.release, profile.platform) == ("production", "shop@1.4.0", "python")
    assert profile.duration_ns == 128_214_300
    assert profile.runtime == "CPython 3.13.15"
    assert profile.thread_count == 3
    assert profile.blob_size > 0 and get_storage().exists(profile.blob_key)

    doc = load_document(profile.blob_key)
    assert doc["format"] == 1 and doc["kind"] == "transaction"
    assert len(doc["samples"]["t"]) == profile.sample_count == 21
    # Stacks are stored root -> leaf: the leaf of the main thread's deepest stack is in-app code.
    deepest = max(doc["stacks"], key=len)
    assert doc["frames"][deepest[0]]["function"] in ("<module>", "Thread._bootstrap")

    stat = TransactionStat.objects.get(project=project)
    assert (stat.transaction_name, stat.count) == ("POST /checkout", 1)
    functions = {f.function: f for f in FunctionStat.objects.filter(project=project)}
    # Only the active thread feeds the stats: the SDK's sampler thread does not.
    assert "compute_taxes" in functions and functions["compute_taxes"].in_app
    assert not any("ThreadScheduler" in name for name in functions)


@pytest.mark.parametrize("fixture", [CHUNK, NODE_CHUNK], ids=["python", "node"])
def test_profile_chunk_is_stored(ingest, project, fixture):
    send(ingest, fresh(fixture), "profile_chunk", platform=fixture["headers"]["platform"])
    chunk = Profile.objects.get(project=project)
    assert chunk.kind == "chunk"
    assert chunk.profile_id == fixture["payload"]["chunk_id"]
    assert chunk.profiler_id == fixture["payload"]["profiler_id"]
    assert chunk.transaction_name == ""
    assert chunk.sample_count == len(fixture["payload"]["profile"]["samples"])
    assert chunk.sdk_name == fixture["payload"]["client_sdk"]["name"]
    assert abs((datetime.now(UTC) - chunk.timestamp).total_seconds()) < 60
    assert TransactionStat.objects.get(project=project).transaction_name == ""


def test_node_frames_are_normalized(ingest, project):
    send(ingest, fresh(NODE_CHUNK), "profile_chunk", platform="node")
    doc = load_document(Profile.objects.get(project=project).blob_key)
    frames = {f["function"]: f for f in doc["frames"]}
    assert frames["computeTaxes"]["inApp"] is True
    # ESM frames carry the file URL as module: the package is the short path.
    assert frames["computeTaxes"]["package"] == "shop-node/profile.mjs"
    sdk_frames = [f for f in doc["frames"] if "node_modules" in f["absPath"]]
    assert sdk_frames and not any(f["inApp"] for f in sdk_frames)


def test_duplicate_profile_is_ignored(ingest, project):
    payload = fresh(TXN)
    send(ingest, payload)
    send(ingest, payload)
    assert Profile.objects.filter(project=project).count() == 1
    assert TransactionStat.objects.get(project=project).count == 1


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.pop("profile"),
        lambda p: p["profile"].update(samples=[]),
        lambda p: p.update(version="3"),
        lambda p: p.update(event_id="not-an-id"),
        lambda p: p["profile"].update(stacks=[[999]]),
    ],
    ids=["no-profile", "no-samples", "version", "bad-id", "bad-stack"],
)
def test_invalid_profiles_are_dropped_but_envelope_ok(ingest, project, mutate):
    payload = fresh(TXN)
    mutate(payload)
    send(ingest, payload)
    assert not Profile.objects.filter(project=project).exists()


def test_invalid_json_and_old_profiles_are_dropped(ingest, project):
    response = ingest(make_envelope(extra_items=[({"type": "profile"}, b"{not json")]))
    assert response.status_code == 200
    send(ingest, fresh(TXN, now=datetime.now(UTC) - timedelta(days=60)))
    assert not Profile.objects.filter(project=project).exists()


def test_oversized_profile_is_dropped(ingest, project, settings):
    settings.WARDEN_PROFILE_MAX_SIZE = 2048
    send(ingest, fresh(TXN))
    assert not Profile.objects.exists()


def test_samples_are_capped_and_marked_truncated(ingest, project, settings):
    settings.WARDEN_PROFILE_MAX_SAMPLES = 100  # the minimum allowed
    payload = fresh(TXN)
    samples = payload["profile"]["samples"]
    payload["profile"]["samples"] = [
        {**samples[i % len(samples)], "elapsed_since_start_ns": str(i * 10_000_000)} for i in range(150)
    ]
    send(ingest, payload)
    profile = Profile.objects.get(project=project)
    assert profile.truncated and profile.sample_count == 100


def test_quota_per_hour(ingest, project, settings):
    settings.WARDEN_PROFILE_QUOTA_PER_HOUR = 2
    for _ in range(3):
        send(ingest, fresh(TXN, event_id=uuid.uuid4().hex))
    assert Profile.objects.filter(project=project).count() == 2
    window = ProfileQuotaWindow.objects.get(project=project)
    assert (window.count, window.dropped) == (2, 1)
    ProfilingSettings.objects.create(project=project, quota_per_hour=0)  # project override: unlimited
    send(ingest, fresh(TXN, event_id=uuid.uuid4().hex))
    assert Profile.objects.filter(project=project).count() == 3


# --- personal data -------------------------------------------------------------------------------------


def test_metadata_is_scrubbed_by_the_privacy_feature(ingest, project):
    payload = fresh(TXN)
    payload["transactions"][0]["name"] = "GET /users/ana@example.com/agent"
    payload["profile"]["thread_metadata"]["14924"]["name"] = "worker ana@example.com"
    send(ingest, payload)
    profile = Profile.objects.get(project=project)
    assert "ana@example.com" not in profile.transaction_name
    doc = load_document(profile.blob_key)
    assert all("ana@example.com" not in t["name"] for t in doc["threads"])
    # The sampled body is untouched: thread ids and offsets survive (a full scrub could rewrite them).
    assert {t["id"] for t in doc["threads"]} == {"14924", "2080", "19940"}


def test_luhn_valid_thread_ids_survive(ingest, project):
    payload = fresh(TXN)
    luhn_tid = "140737488355320"  # 15 digits, passes the Luhn check like a card number
    body = payload["profile"]
    body["thread_metadata"][luhn_tid] = body["thread_metadata"].pop("14924")
    for sample in body["samples"]:
        if sample["thread_id"] == "14924":
            sample["thread_id"] = luhn_tid
    payload["transactions"][0]["active_thread_id"] = luhn_tid
    send(ingest, payload)
    profile = Profile.objects.get(project=project)
    assert profile.active_thread_id == luhn_tid
    assert luhn_tid in {t["id"] for t in load_document(profile.blob_key)["threads"]}
    assert FunctionStat.objects.filter(project=project, function="compute_taxes").exists()


def test_body_is_not_passed_to_scrubbers_and_metadata_is(ingest, project, scrubbers):
    seen = []
    scrubbers(lambda ctx, kind, payload: seen.append((kind, json.loads(json.dumps(payload)))))
    send(ingest, fresh(TXN))
    kind, payload = seen[0]
    assert kind == "profile"
    assert set(payload["profile"]) == {"thread_metadata"}
    assert payload["transactions"][0]["name"] == "POST /checkout"
    # The body is put back before parsing.
    assert Profile.objects.get(project=project).sample_count == 21


@pytest.mark.parametrize("item_type,fixture", [("profile", TXN), ("profile_chunk", CHUNK)])
def test_failed_scrubber_drops_the_profile(ingest, project, scrubbers, item_type, fixture):
    def boom(ctx, kind, payload):
        raise RuntimeError("scrubber down")

    scrubbers(boom)
    send(ingest, fresh(fixture), item_type)
    assert not Profile.objects.exists()


def test_handler_lets_drop_event_propagate(project, scrubbers):
    def drop(ctx, kind, payload):
        raise hooks.DropEvent("custom")

    scrubbers(drop)
    ctx = hooks.IngestContext(project=project)
    item = SimpleNamespace(type="profile", payload=json.dumps(fresh(TXN)).encode(), headers={})
    with pytest.raises(hooks.DropEvent):
        handle_profile_item(ctx, item)


# --- retention ---------------------------------------------------------------------------------------


def test_models_are_registered_for_project_retention():
    kinds = {kind.name: kind for kind in project_data()}
    assert (kinds["profiling.profiles"].model, kinds["profiling.profiles"].time_field) == (Profile, "timestamp")
    assert kinds["profiling.transaction_stats"].time_field == "bucket"
    assert kinds["profiling.function_stats"].time_field == "bucket"
    assert "profiling.retention" in {job.name for job in periodic_jobs()}


def _age(days: int):
    when = datetime.now(UTC) - timedelta(days=days)
    Profile.objects.filter(kind="transaction").update(timestamp=when)
    TransactionStat.objects.filter(transaction_name="POST /checkout").update(bucket=when)
    FunctionStat.objects.filter(transaction_name="POST /checkout").update(bucket=when)


def test_retention_deletes_rows_stats_and_blobs(ingest, project, django_capture_on_commit_callbacks):
    send(ingest, fresh(TXN))
    send(ingest, fresh(CHUNK), "profile_chunk")
    old = Profile.objects.get(kind="transaction")
    _age(20)
    with django_capture_on_commit_callbacks(execute=True):
        stats = jobs.retention()
    assert stats["profiles"] == 1 and stats["transactionStats"] == 1 and stats["functionStats"] > 0
    assert not get_storage().exists(old.blob_key)
    assert list(Profile.objects.values_list("kind", flat=True)) == ["chunk"]


def test_retention_never_exceeds_event_retention(settings):
    settings.EVENT_RETENTION_DAYS = 7
    settings.WARDEN_PROFILE_RETENTION_DAYS = 14
    assert conf.retention_days() == 7
    settings.EVENT_RETENTION_DAYS = 30
    assert conf.retention_days() == 14


def test_privacy_purge_deletes_profiles_and_blobs(ingest, project, django_capture_on_commit_callbacks):
    from privacy import jobs as privacy_jobs
    from privacy.models import PurgeJob

    send(ingest, fresh(TXN))
    profile = Profile.objects.get()
    job = PurgeJob.objects.create(
        project=project,
        date_from=datetime.now(UTC) - timedelta(days=1),
        date_to=datetime.now(UTC) + timedelta(days=1),
        kinds=["profiling.profiles", "profiling.transaction_stats", "profiling.function_stats"],
    )
    with django_capture_on_commit_callbacks(execute=True):
        privacy_jobs.process_purges()
    job.refresh_from_db()
    assert job.status == "done", job.error
    assert not Profile.objects.exists()
    assert not FunctionStat.objects.exists() and not TransactionStat.objects.exists()
    assert not get_storage().exists(profile.blob_key)


def test_privacy_project_retention_covers_profiles(ingest, project, django_capture_on_commit_callbacks):
    from privacy import jobs as privacy_jobs
    from privacy.models import PrivacySettings

    send(ingest, fresh(TXN))
    _age(5)
    PrivacySettings.objects.create(project=project, retention_days=3)
    with django_capture_on_commit_callbacks(execute=True):
        report = privacy_jobs.apply_retention()
    assert report[project.pk]["profiling.profiles"] == 1
    assert not Profile.objects.exists()


def test_project_deletion_removes_blobs(ingest, project, django_capture_on_commit_callbacks):
    send(ingest, fresh(TXN))
    key = Profile.objects.get().blob_key
    with django_capture_on_commit_callbacks(execute=True):
        project.delete()
    assert not get_storage().exists(key)
