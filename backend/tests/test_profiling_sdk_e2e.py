"""End-to-end: the official Sentry Python SDK profilers (transaction and continuous) against a live Warden."""

import time

import pytest
import sentry_sdk
from sentry_sdk.profiler import start_profiler, stop_profiler

from accounts.models import User
from orgs.models import Membership, Organization, Role
from orgs.services import create_project
from profiling.models import Profile
from tests.profiling_support import profile_storage  # noqa: F401 (fixture)

pytestmark = pytest.mark.usefixtures("profile_storage")


def agent_step(seconds: float) -> int:
    """CPU-bound in-app work the sampler (~101 Hz) can catch."""
    deadline = time.perf_counter() + seconds
    total = 0
    while time.perf_counter() < deadline:
        total += plan_tool_call(200)
    return total


def plan_tool_call(n: int) -> int:
    return sum(i * i for i in range(n))


def _setup(live_server, **options):
    org = Organization.objects.create(name="Pattern")
    project = create_project(org, "Agent", "python")
    user = User.objects.create_user(email="dev@pattern.pe", name="Dev")
    Membership.objects.create(organization=org, user=user, role=Role.MEMBER)
    key = project.keys.get()
    host = live_server.url.split("://", 1)[1]
    sentry_sdk.init(
        dsn=f"http://{key.public_key}@{host}/{project.pk}",
        default_integrations=False,
        auto_enabling_integrations=False,
        environment="e2e",
        release="agent@1.4.0",
        traces_sample_rate=1.0,
        **options,
    )
    return org, project, user


def _teardown():
    sentry_sdk.flush(timeout=10)
    sentry_sdk.get_client().close(timeout=10)
    # A bare `init()` would enable the Django integration, whose request hooks would then name the shared scope's
    # transaction after the API calls below and leak it into later SDK tests.
    sentry_sdk.init(default_integrations=False, auto_enabling_integrations=False)
    for scope in (sentry_sdk.get_global_scope(), sentry_sdk.get_isolation_scope(), sentry_sdk.get_current_scope()):
        scope.clear()


def _wait_for(queryset, timeout: float = 15.0):
    """Chunks are sent from the profiler thread when it stops: poll until they are stored."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if queryset.exists():
            return list(queryset)
        time.sleep(0.2)
    return list(queryset)


def _api(client, user, path):
    client.force_login(user)
    response = client.get(path)
    assert response.status_code == 200, response.content
    return response.json()


def _function_names(flamegraph: dict) -> set[str]:
    return {f["function"] for f in flamegraph["functions"]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.filterwarnings("ignore:Transaction-based profiling is deprecated:DeprecationWarning")
def test_python_sdk_transaction_profile(live_server, client):
    org, project, user = _setup(live_server, profiles_sample_rate=1.0)
    try:
        with sentry_sdk.start_transaction(name="agent.run", op="task") as txn:
            agent_step(0.5)
        trace_id, txn_id = txn.trace_id, txn.span_id
    finally:
        _teardown()

    profile = Profile.objects.get(project=project)
    assert profile.kind == "transaction"
    assert profile.platform == "python"
    assert (profile.transaction_name, profile.trace_id) == ("agent.run", trace_id)
    assert len(profile.transaction_id) == 32 and profile.transaction_id != txn_id
    assert (profile.environment, profile.release) == ("e2e", "agent@1.4.0")
    assert profile.sample_count >= 10
    assert 300_000_000 <= profile.duration_ns <= 5_000_000_000
    assert profile.runtime.startswith("CPython")  # sentry-python sends no client_sdk in transaction profiles

    base = f"/api/orgs/{org.slug}/projects/{project.slug}/profiling"
    detail = _api(client, user, f"{base}/profiles/{profile.profile_id}")
    assert {"agent_step", "plan_tool_call"} <= _function_names(detail["flamegraph"])
    in_app = {f["function"] for f in detail["flamegraph"]["functions"] if f["inApp"]}
    assert "agent_step" in in_app

    by_trace = _api(client, user, f"{base}/profiles?traceId={trace_id}")
    assert [p["profileId"] for p in by_trace["results"]] == [profile.profile_id]
    by_name = _api(client, user, f"{base}/profiles?transaction=agent.run")
    assert by_name["total"] == 1

    functions = _api(client, user, f"{base}/functions?transaction=agent.run&environment=e2e&release=agent@1.4.0")
    names = [f["function"] for f in functions["results"]]
    assert "plan_tool_call" in names or "agent_step" in names
    assert _api(client, user, f"{base}/functions?environment=staging")["results"] == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("lifecycle", ["trace", "manual", "auto_start"])
def test_python_sdk_continuous_profiling(live_server, client, lifecycle):
    if lifecycle == "auto_start":
        options = {"_experiments": {"continuous_profiling_auto_start": True}, "profile_session_sample_rate": 1.0}
    else:
        options = {"profile_session_sample_rate": 1.0, "profile_lifecycle": lifecycle}
    org, project, user = _setup(live_server, **options)
    try:
        if lifecycle == "manual":
            start_profiler()
            agent_step(0.5)
            stop_profiler()
        else:
            # "trace": the profiler runs while a root span is open; auto start: it starts with the first one.
            with sentry_sdk.start_transaction(name="agent.run", op="task"):
                agent_step(0.5)
            if lifecycle == "auto_start":
                stop_profiler()
        chunks = _wait_for(Profile.objects.filter(project=project, kind="chunk"))
    finally:
        _teardown()

    assert chunks, "no profile_chunk stored"
    chunk = chunks[0]
    assert chunk.platform == "python"
    assert len(chunk.profiler_id) == 32
    assert chunk.transaction_name == "" and chunk.sample_count > 0
    assert (chunk.environment, chunk.release) == ("e2e", "agent@1.4.0")

    base = f"/api/orgs/{org.slug}/projects/{project.slug}/profiling"
    names = set()
    for c in chunks:
        detail = _api(client, user, f"{base}/profiles/{c.profile_id}?thread=all")
        names |= _function_names(detail["flamegraph"])
    assert "agent_step" in names
    by_profiler = _api(client, user, f"{base}/profiles?profilerId={chunk.profiler_id}")
    assert by_profiler["total"] == len(chunks)
