"""Token API of the IA page: `/api/0/projects/{org}/{project}/ai/*` (usage per day, overview, runs)."""

from datetime import UTC, datetime, time, timedelta

import pytest
from django.utils import timezone

from tests.test_performance_api import store
from tests.test_performance_ingest import gen_ai_spans, transaction_payload

WEB = "/api/orgs/pattern/projects/backend/performance/ai"
V0 = "/api/0/projects/pattern/backend/ai"


def _at(day, hour=12) -> float:
    return datetime.combine(day, time(hour), tzinfo=UTC).timestamp()


@pytest.fixture
def days():
    today = timezone.now().astimezone(UTC).date()
    return today - timedelta(days=3), today - timedelta(days=1)


@pytest.fixture
def agent_traffic(project, days):
    """One agent run three days ago and two yesterday (each: sonnet 1200 in / 1000 cached / 80 out + haiku 300/20)."""
    old, recent = days
    for day, hour in ((old, 10), (recent, 9), (recent, 15)):
        store(project, transaction_payload(name="agent.run", spans=gen_ai_spans(), start=_at(day, hour)))


@pytest.fixture
def reader(owner, make_token, bearer):
    return bearer(make_token(user=owner))


def test_auth_rules(api, bearer, make_token, org, owner, member, outsider, project):
    assert api().get(f"{V0}/usage").status_code == 401
    assert api(owner).get(f"{V0}/usage").status_code == 401  # session cookies are not enough here
    org_token = bearer(make_token(org=org))
    response = org_token.get(f"{V0}/usage")
    assert response.status_code == 403 and "token personal" in response.json()["detail"]
    no_scope = bearer(make_token(user=owner, scopes=["org:read"]))
    assert no_scope.get(f"{V0}/overview").status_code == 403
    assert bearer(make_token(user=outsider)).get(f"{V0}/runs").status_code == 404
    assert bearer(make_token(user=owner)).get("/api/0/projects/pattern/nope/ai/usage").status_code == 404
    org.open_membership = False
    org.save(update_fields=["open_membership"])
    assert bearer(make_token(user=member)).get(f"{V0}/overview").status_code == 404


def test_usage_groups_by_utc_day_with_cached_tokens(reader, agent_traffic, days):
    old, recent = days
    body = reader.get(f"{V0}/usage", {"start": old.isoformat(), "end": recent.isoformat()}).json()
    assert body["project"] == {"slug": "backend", "name": "Backend", "platform": "django"}
    assert body["webUrl"].endswith("/pattern/backend/ai")
    assert (body["start"], body["end"], body["retentionDays"]) == (old.isoformat(), recent.isoformat(), 30)
    assert [d["date"] for d in body["days"]] == [old.isoformat(), recent.isoformat()]
    first, second = body["days"]
    assert (second["runs"], second["failedRuns"], second["llmCalls"], second["toolCalls"]) == (2, 2, 4, 2)
    assert second["failedCalls"] == 2  # the tool span fails in every run
    assert second["p95DurationMs"] is not None and second["avgDurationMs"] is not None
    models = {m["model"]: m for m in second["models"]}
    sonnet = models["claude-sonnet-20260101"]
    assert (sonnet["calls"], sonnet["inputTokens"], sonnet["cachedTokens"], sonnet["outputTokens"]) == (
        2,
        2400,
        2000,
        160,
    )
    assert sonnet["cacheWriteTokens"] == 0 and sonnet["reasoningTokens"] == 0 and sonnet["totalTokens"] == 2560
    assert models["claude-haiku"]["inputTokens"] == 600 and models["claude-haiku"]["totalTokens"] == 640
    assert second["agents"] == [{"name": "soporte", "kind": "agent", "runs": 2, "failures": 2}]
    assert first["runs"] == 1 and sum(m["totalTokens"] for m in first["models"]) == 1600


def test_usage_defaults_filters_and_validation(reader, agent_traffic, days):
    today = timezone.now().astimezone(UTC).date()
    body = reader.get(f"{V0}/usage").json()
    assert body["end"] == today.isoformat() and body["start"] == (today - timedelta(days=13)).isoformat()
    assert len(body["days"]) == 2
    assert reader.get(f"{V0}/usage", {"environment": "staging"}).json()["days"] == []
    only_old = reader.get(f"{V0}/usage", {"start": days[0].isoformat(), "end": days[0].isoformat()}).json()
    assert [d["date"] for d in only_old["days"]] == [days[0].isoformat()]
    for params in (
        {"start": "2026-13-01"},
        {"start": "20261001"},
        {"start": "2026-10-10", "end": "2026-10-01"},
        {"start": "2026-01-01", "end": "2026-06-01"},
    ):
        assert reader.get(f"{V0}/usage", params).status_code == 400, params


def test_overview_and_runs_match_the_web_api(api, owner, reader, agent_traffic):
    params = {"period": "7d"}
    web = api(owner).get(f"{WEB}/overview", params).json()
    token = reader.get(f"{V0}/overview", params).json()
    assert token.pop("webUrl").endswith("/pattern/backend/ai")
    assert token == web and token["totals"]["runs"] == 3

    web_runs = api(owner).get(f"{WEB}/runs", {**params, "sort": "tokens"}).json()
    token_runs = reader.get(f"{V0}/runs/", {**params, "sort": "tokens"}).json()
    assert token_runs.pop("webUrl").endswith("/pattern/backend/ai")
    for run in token_runs["results"]:
        assert run.pop("webUrl").endswith(f"/pattern/traces/{run['traceId']}?span={run['spanId']}")
    assert token_runs == web_runs and token_runs["total"] == 3

    run_id = web_runs["results"][0]["id"]
    web_detail = api(owner).get(f"{WEB}/runs/{run_id}").json()
    token_detail = reader.get(f"{V0}/runs/{run_id}").json()
    assert "/pattern/traces/" in token_detail.pop("webUrl")
    assert token_detail == web_detail
    assert [c["kind"] for c in token_detail["calls"]] == ["agent", "llm", "tool", "llm"]
    assert reader.get(f"{V0}/runs/999999").status_code == 404
    assert reader.post(f"{V0}/usage").status_code == 405
