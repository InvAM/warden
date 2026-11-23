"""Profiling web API: profile lists and lookups, flame graphs, slowest functions, filters and settings."""

import gzip
import json
import uuid

import pytest

from profiling.models import Profile
from profiling.storage import get_storage
from tests.conftest import make_envelope
from tests.profiling_support import fresh, load_fixture, profile_item, profile_storage  # noqa: F401 (fixture)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("profile_storage")]

TXN = load_fixture("python_transaction_profile.json")
CHUNK = load_fixture("python_profile_chunk.json")


def send(ingest, payload, item_type="profile"):
    assert ingest(make_envelope(extra_items=[profile_item(payload, item_type)])).status_code == 200


def txn_profile(name="POST /checkout", environment="production", release="shop@1.4.0", trace_id=None):
    payload = fresh(TXN, event_id=uuid.uuid4().hex, environment=environment, release=release)
    payload["transactions"][0].update(name=name, id=uuid.uuid4().hex, trace_id=trace_id or uuid.uuid4().hex)
    return payload


@pytest.fixture
def base(org, project):
    return f"/api/orgs/{org.slug}/projects/{project.slug}/profiling"


@pytest.fixture
def data(ingest):
    """Three transaction profiles (two transactions, two environments, two releases) and one chunk."""
    send(ingest, txn_profile(trace_id="a" * 32))
    send(ingest, txn_profile(environment="staging", release="shop@1.5.0"))
    send(ingest, txn_profile(name="GET /agent/run", trace_id="a" * 32))
    send(ingest, fresh(CHUNK), "profile_chunk")
    return Profile.objects.order_by("id")


@pytest.fixture
def get(api, member):
    client = api(member)

    def _get(path, status=200):
        response = client.get(path)
        assert response.status_code == status, response.content
        return response.json() if response["Content-Type"].startswith("application/json") else response

    return _get


# --- access ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["profiles", "functions", "transactions", "filters", "settings", "flamegraph?transaction=x"]
)
def test_outsiders_get_404_and_anonymous_401(api, outsider, base, path):
    assert api(outsider).get(f"{base}/{path}").status_code == 404
    assert api().get(f"{base}/{path}").status_code in (401, 403)


def test_profile_of_another_project_is_404(data, org, get):
    from orgs.services import create_project

    other = create_project(org, "Other", "python")
    profile = data.first()
    get(f"/api/orgs/{org.slug}/projects/{other.slug}/profiling/profiles/{profile.profile_id}", 404)


# --- lists -------------------------------------------------------------------------------------------


def test_list_profiles_and_filters(data, base, get):
    everything = get(f"{base}/profiles")
    assert everything["total"] == 4
    first = everything["results"][0]
    assert {"profileId", "kind", "transaction", "traceId", "timestamp", "durationMs", "sampleCount"} <= set(first)

    by_name = get(f"{base}/profiles?transaction=POST%20/checkout")
    assert by_name["total"] == 2 and {p["transaction"] for p in by_name["results"]} == {"POST /checkout"}
    by_trace = get(f"{base}/profiles?traceId={'A' * 32}")
    assert {p["transaction"] for p in by_trace["results"]} == {"POST /checkout", "GET /agent/run"}
    txn_id = data.first().transaction_id
    assert [p["transactionId"] for p in get(f"{base}/profiles?transactionId={txn_id}")["results"]] == [txn_id]
    chunk = data.get(kind="chunk")
    assert get(f"{base}/profiles?profilerId={chunk.profiler_id}")["total"] == 1
    assert get(f"{base}/profiles?environment=staging")["total"] == 1
    assert get(f"{base}/profiles?release=shop@1.5.0")["total"] == 1
    assert get(f"{base}/profiles?kind=chunk")["total"] == 1
    get(f"{base}/profiles?traceId=nope", 400)
    get(f"{base}/profiles?period=2y", 400)


def test_transactions_overview(data, base, get):
    body = get(f"{base}/transactions")
    rows = {r["transaction"]: r for r in body["results"]}
    assert rows["POST /checkout"]["profiles"] == 2
    assert rows["POST /checkout"]["p75DurationMs"] > 0
    assert rows[""]["kind"] == "chunk"
    assert rows["POST /checkout"]["topFunctions"][0]["inApp"] is True
    assert {r["transaction"] for r in get(f"{base}/transactions?environment=staging")["results"]} == {"POST /checkout"}
    assert get(f"{base}/transactions?query=agent")["results"][0]["transaction"] == "GET /agent/run"


def test_filters(data, base, get):
    body = get(f"{base}/filters")
    assert body["environments"] == ["production", "staging"]
    assert set(body["releases"]) == {"shop@1.4.0", "shop@1.5.0"}


# --- functions ---------------------------------------------------------------------------------------


def test_slowest_functions_with_filters(data, base, get):
    body = get(f"{base}/functions")
    names = [f["function"] for f in body["results"]]
    assert "compute_taxes" in names
    row = next(f for f in body["results"] if f["function"] == "compute_taxes")
    assert row["inApp"] is True and row["selfMs"] > 0 and row["totalMs"] >= row["selfMs"]
    assert row["profiles"] >= 3 and "POST /checkout" in row["transactions"]
    # Sorted by self time (default).
    selfs = [f["selfMs"] for f in body["results"]]
    assert selfs == sorted(selfs, reverse=True)

    staging = get(f"{base}/functions?environment=staging")
    assert next(f for f in staging["results"] if f["function"] == "compute_taxes")["profiles"] == 1
    release = get(f"{base}/functions?release=shop@1.5.0&transaction=POST%20/checkout")
    assert next(f for f in release["results"] if f["function"] == "compute_taxes")["profiles"] == 1
    assert get(f"{base}/functions?transaction=nope")["results"] == []
    assert all(f["inApp"] for f in get(f"{base}/functions?inApp=1")["results"])
    assert get(f"{base}/functions?query=taxes")["results"][0]["function"] == "compute_taxes"
    for sort in ("total", "avg", "p75", "count", "regression"):
        get(f"{base}/functions?sort={sort}")
    get(f"{base}/functions?sort=bogus", 400)


# --- flame graphs ------------------------------------------------------------------------------------


def _walk(node, functions, out):
    out.add(functions[node["f"]]["function"] if node["f"] >= 0 else "<root>")
    for child in node["c"]:
        _walk(child, functions, out)
    return out


def test_profile_detail_flamegraph(data, base, get):
    profile = data.first()
    body = get(f"{base}/profiles/{profile.profile_id}")
    assert body["profileId"] == profile.profile_id
    assert body["thread"] == "14924"  # the transaction's active thread
    assert {t["id"] for t in body["threads"]} == {"14924", "2080", "19940"}
    assert next(t for t in body["threads"] if t["id"] == "19940")["sdk"] is True
    graph = body["flamegraph"]
    root = graph["root"]
    assert root["f"] == -1 and root["t"] == graph["totalNs"] > 0
    assert sum(c["t"] for c in root["c"]) == root["t"]
    names = _walk(root, graph["functions"], set())
    assert "compute_taxes" in names and not any("ThreadScheduler" in n for n in names)

    sampler = get(f"{base}/profiles/{profile.profile_id}?thread=19940")["flamegraph"]
    assert any("ThreadScheduler" in n for n in _walk(sampler["root"], sampler["functions"], set()))
    assert get(f"{base}/profiles/{profile.profile_id}?thread=all")["thread"] == "all"
    get(f"{base}/profiles/{profile.profile_id}?thread=999", 400)
    get(f"{base}/profiles/{'f' * 32}", 404)


def test_chunk_detail_defaults_to_main_thread(data, base, get):
    chunk = data.get(kind="chunk")
    body = get(f"{base}/profiles/{chunk.profile_id}")
    main = next(t for t in body["threads"] if t["name"] == "MainThread")
    assert body["thread"] == main["id"]


def test_missing_blob_is_404(data, base, get):
    profile = data.first()
    get_storage().delete(profile.blob_key)
    get(f"{base}/profiles/{profile.profile_id}", 404)
    get(f"{base}/profiles/{profile.profile_id}/raw", 404)


def test_raw_download(data, base, api, member):
    profile = data.first()
    response = api(member).get(f"{base}/profiles/{profile.profile_id}/raw")
    assert response.status_code == 200
    assert response["Content-Encoding"] == "gzip"
    doc = json.loads(gzip.decompress(response.content))
    assert doc["format"] == 1 and len(doc["samples"]["t"]) == profile.sample_count


def test_aggregated_flamegraph(data, base, get):
    body = get(f"{base}/flamegraph?transaction=POST%20/checkout")
    assert body["profilesTotal"] == body["profilesUsed"] == 2
    assert "compute_taxes" in _walk(body["root"], body["functions"], set())
    assert get(f"{base}/flamegraph?transaction=POST%20/checkout&environment=staging")["profilesUsed"] == 1
    get(f"{base}/flamegraph", 400)


# --- settings ----------------------------------------------------------------------------------------


def test_settings_read_by_members_changed_by_admins(data, base, get, api, member, admin_user):
    body = get(f"{base}/settings")
    assert body["quotaPerHour"] is None and body["storage"]["profiles"] == 4 and body["storage"]["bytes"] > 0
    assert body["currentHour"]["accepted"] == 4
    url = f"{base}/settings"
    assert api(member).put(url, {"quotaPerHour": 10}, format="json").status_code == 403
    response = api(admin_user).put(url, {"quotaPerHour": 10}, format="json")
    assert response.status_code == 200 and response.json()["effectiveQuotaPerHour"] == 10
    assert api(admin_user).put(url, {"quotaPerHour": -1}, format="json").status_code == 400
    assert api(admin_user).put(url, {"quotaPerHour": None}, format="json").json()["quotaPerHour"] is None
