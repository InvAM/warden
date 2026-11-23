"""Performance feature: web API (transactions, summary, traces, IA page, tags) and gen_ai extraction units."""

import time
import uuid

import pytest
from django.utils import timezone

from orgs.models import Organization
from orgs.services import create_project
from performance import genai
from performance.ingestion import link_error_event, store_transaction
from performance.normalize import normalize_transaction
from tests.conftest import exception_event
from tests.test_performance_ingest import gen_ai_spans, sid, transaction_payload

BASE = "/api/orgs/pattern/projects/backend/performance"


def store(project, payload):
    txn = store_transaction(project, payload)
    assert txn is not None
    return txn


@pytest.fixture
def traffic(project):
    """10 transactions of /api/orders (100..1000 ms, one failed) and 2 of /health."""
    for i in range(10):
        status = "internal_error" if i == 9 else "ok"
        payload = transaction_payload(name="/api/orders", duration=(i + 1) / 10, tags={"store_id": f"t{i % 2}"})
        payload["contexts"]["trace"]["status"] = status
        store(project, payload)
    for _ in range(2):
        store(project, transaction_payload(name="/health", duration=0.01))


def test_transaction_list_percentiles_throughput_and_failure_rate(api, owner, traffic):
    response = api(owner).get(f"{BASE}/transactions?period=24h")
    assert response.status_code == 200, response.content
    body = response.json()
    orders = next(r for r in body["results"] if r["name"] == "/api/orders")
    assert orders["count"] == 10
    assert orders["p50"] == pytest.approx(550, abs=1)
    assert orders["p75"] == pytest.approx(775, abs=1)
    assert orders["p95"] == pytest.approx(955, abs=1)
    assert orders["failureRate"] == 0.1
    assert orders["tpm"] == pytest.approx(10 / 1440, abs=1e-4)
    assert body["totals"]["count"] == 12

    filtered = api(owner).get(f"{BASE}/transactions", {"tag": "store_id:t1"}).json()
    assert [(r["name"], r["count"]) for r in filtered["results"]] == [("/api/orders", 5)]
    assert api(owner).get(f"{BASE}/transactions", {"tag": "nocolon"}).status_code == 400


def test_transaction_summary_and_samples(api, owner, traffic):
    summary = api(owner).get(f"{BASE}/summary", {"transaction": "/api/orders"}).json()
    assert summary["stats"]["count"] == 10
    assert summary["slowest"][0]["durationMs"] == pytest.approx(1000, abs=1)
    assert {s["status"] for s in summary["statuses"]} == {"ok", "internal_error"}
    assert any(t["key"] == "store_id" for t in summary["tags"])
    assert api(owner).get(f"{BASE}/summary", {"transaction": "/nope"}).status_code == 404
    samples = api(owner).get(f"{BASE}/events", {"transaction": "/api/orders", "sort": "-duration"}).json()
    assert samples["total"] == 10 and samples["results"][0]["isFailure"] is True


def test_trace_joins_projects_and_lists_errors_on_spans(api, owner, org, project, django_capture_on_commit_callbacks):
    frontend = create_project(org, "Frontend", "react")
    trace_id = uuid.uuid4().hex
    root = transaction_payload(
        trace_id=trace_id, name="/checkout", spans=[{"op": "http.client", "description": "POST"}]
    )
    http_span = root["spans"][0]["span_id"]
    store(frontend, root)
    child = transaction_payload(trace_id=trace_id, name="POST /api/pay", spans=[{"op": "db", "description": "x"}])
    child["contexts"]["trace"]["parent_span_id"] = http_span
    db_span = child["spans"][0]["span_id"]
    store(project, child)
    from ingest.processing import process_event

    with django_capture_on_commit_callbacks(execute=True):
        process_event(project, exception_event(contexts={"trace": {"trace_id": trace_id, "span_id": db_span}}))

    body = api(owner).get(f"/api/orgs/pattern/traces/{trace_id}").json()
    assert {t["projectSlug"] for t in body["transactions"]} == {"frontend", "backend"}
    child_txn = next(t for t in body["transactions"] if t["name"] == "POST /api/pay")
    assert child_txn["parentSpanId"] == http_span
    assert child_txn["profileId"] is None
    assert {s["spanId"] for s in body["spans"]} == {http_span, db_span}
    assert [(e["spanId"], e["projectSlug"]) for e in body["errors"]] == [(db_span, "backend")]

    meta = api(owner).get(f"/api/orgs/pattern/traces/{trace_id}/meta").json()
    assert meta["transactionCount"] == 2 and meta["errorCount"] == 1
    assert meta["root"]["name"] == "/checkout"


def test_trace_access_control(api, owner, outsider, make_user, org, project):
    trace_id = uuid.uuid4().hex
    store(project, transaction_payload(trace_id=trace_id))
    assert api(outsider).get(f"/api/orgs/pattern/traces/{trace_id}").status_code == 404
    assert api().get(f"/api/orgs/pattern/traces/{trace_id}").status_code in (401, 403)
    assert api(owner).get("/api/orgs/pattern/traces/not-a-trace").status_code == 404
    assert api(owner).get(f"/api/orgs/pattern/traces/{uuid.uuid4().hex}").status_code == 404

    # Another org's trace is invisible.
    other = Organization.objects.create(name="Otra")
    other_project = create_project(other, "Api", "python")
    other_trace = uuid.uuid4().hex
    store(other_project, transaction_payload(trace_id=other_trace))
    assert api(owner).get(f"/api/orgs/pattern/traces/{other_trace}").status_code == 404


def test_member_without_team_access_does_not_see_project_spans(api, member, org, project):
    org.open_membership = False
    org.save()
    trace_id = uuid.uuid4().hex
    store(project, transaction_payload(trace_id=trace_id))
    assert api(member).get(f"/api/orgs/pattern/traces/{trace_id}").status_code == 404
    assert api(member).get(f"{BASE}/transactions").status_code == 404


@pytest.fixture
def agent_traffic(project):
    payloads = []
    for store_id in ("tienda-1", "tienda-1", "tienda-2"):
        payload = transaction_payload(name="agent.run", spans=gen_ai_spans(), tags={"store_id": store_id})
        store(project, payload)
        payloads.append(payload)
    return payloads


def test_ai_overview_tokens_per_model_and_tool(api, owner, agent_traffic):
    body = api(owner).get(f"{BASE}/ai/overview").json()
    totals = body["totals"]
    assert totals["runs"] == 3
    assert totals["failedRuns"] == 3  # the tool span failed in every run
    assert totals["llmCalls"] == 6 and totals["toolCalls"] == 3
    assert (totals["inputTokens"], totals["outputTokens"], totals["cachedTokens"], totals["totalTokens"]) == (
        4500,
        300,
        3000,
        4800,
    )
    models = {m["model"]: m for m in body["models"]}
    assert models["claude-sonnet-20260101"]["totalTokens"] == 3840
    assert models["claude-haiku"]["calls"] == 3
    tool = body["tools"][0]
    assert (tool["tool"], tool["calls"], tool["failures"], tool["totalTokens"]) == ("buscar_pedido", 3, 3, 960)
    assert body["agents"][0]["name"] == "soporte" and body["agents"][0]["runs"] == 3

    one_store = api(owner).get(f"{BASE}/ai/overview", {"tag": "store_id:tienda-2"}).json()
    assert one_store["totals"]["runs"] == 1 and one_store["totals"]["totalTokens"] == 1600
    for unit in ("cost", "usd", "price"):
        assert unit not in str(body).lower()


def test_ai_series_and_runs(api, owner, agent_traffic):
    series = api(owner).get(f"{BASE}/ai/series", {"groupBy": "model", "period": "1h"}).json()
    assert set(series["groups"]) == {"claude-sonnet-20260101", "claude-haiku"}
    assert len(series["points"]) == 60
    assert sum(sum(p["tokens"].values()) for p in series["points"]) == 4800
    tools = api(owner).get(f"{BASE}/ai/series", {"groupBy": "tool"}).json()
    assert tools["groups"] == ["buscar_pedido"]
    assert api(owner).get(f"{BASE}/ai/series", {"groupBy": "cost"}).status_code == 400

    runs = api(owner).get(f"{BASE}/ai/runs", {"sort": "tokens", "failed": "1"}).json()
    assert runs["total"] == 3
    first = runs["results"][0]
    assert first["name"] == "soporte" and first["llmCalls"] == 2 and first["toolCalls"] == 1
    assert ["store_id", "tienda-1"] in first["tags"] or ["store_id", "tienda-2"] in first["tags"]
    filtered = api(owner).get(f"{BASE}/ai/runs", {"tag": "store_id:tienda-1"}).json()
    assert filtered["total"] == 2

    detail = api(owner).get(f"{BASE}/ai/runs/{first['id']}").json()
    assert [c["kind"] for c in detail["calls"]] == ["agent", "llm", "tool", "llm"]
    assert "messages" not in str(detail) and "secreto" not in str(detail)


def test_run_detail_steps_form_a_tree_without_content(api, owner, project):
    spans = gen_ai_spans()
    tool_id = spans[2]["span_id"]
    spans[1]["data"].update(
        {"gen_ai.response.finish_reasons": ["tool_use"], "gen_ai.response.time_to_first_token": 0.12}
    )
    spans.append(
        {
            "parent_span_id": tool_id,
            "op": "http.client",
            "description": "GET https://pedidos.local/api",
            "_at": 0.23,
            "_end": 0.25,
        }
    )
    store(project, transaction_payload(name="agent.run", spans=spans))
    run = api(owner).get(f"{BASE}/ai/runs").json()["results"][0]
    detail = api(owner).get(f"{BASE}/ai/runs/{run['id']}").json()

    steps = {s["spanId"]: s for s in detail["steps"]}
    root = steps[detail["rootSpanId"]]
    assert root["kind"] == "agent" and root["parentSpanId"] is None and root["label"] == "soporte"
    kinds = [s["kind"] for s in detail["steps"]]
    assert kinds == ["agent", "llm", "tool", "llm", "http"]
    llm = detail["steps"][1]
    assert llm["parentSpanId"] == root["spanId"] and llm["label"] == "claude-sonnet-20260101"
    assert (llm["finishReason"], llm["ttftMs"], llm["inputTokens"]) == ("tool_use", 120.0, 1200)
    assert 5 <= llm["offsetMs"] <= 15
    tool = steps[tool_id]
    assert tool["isFailure"] and tool["label"] == "buscar_pedido"
    assert {s["parentSpanId"] for s in detail["steps"][3:]} == {tool_id}
    assert detail["stepsTruncated"] is False
    assert "secreto" not in str(detail) and "messages" not in str(detail)


def test_run_detail_steps_for_llm_calls_outside_an_agent(api, owner, project):
    spans = [s for s in gen_ai_spans() if s["op"] == "gen_ai.chat"]
    for s in spans:
        s.pop("parent_span_id", None)
    store(project, transaction_payload(name="/api/chat", spans=spans))
    run = api(owner).get(f"{BASE}/ai/runs").json()["results"][0]
    detail = api(owner).get(f"{BASE}/ai/runs/{run['id']}").json()
    root, *rest = detail["steps"]
    assert root["kind"] == "request" and root["label"] == "/api/chat" and root["spanId"] == detail["rootSpanId"]
    assert [s["kind"] for s in rest] == ["llm", "llm"]
    assert {s["parentSpanId"] for s in rest} == {root["spanId"]}


def test_tags_endpoint(api, owner, agent_traffic):
    keys = api(owner).get(f"{BASE}/tags").json()["keys"]
    assert keys == [{"key": "store_id", "count": 3}]
    values = api(owner).get(f"{BASE}/tags", {"key": "store_id"}).json()["values"]
    assert values == [{"value": "tienda-1", "count": 2}, {"value": "tienda-2", "count": 1}]


def test_settings_and_issue_endpoints(api, owner, member, project):
    assert api(member).put(f"{BASE}/settings", {"apdexThreshold": 500}, format="json").status_code == 403
    body = api(owner).put(f"{BASE}/settings", {"transactionRateLimitPerMinute": 50}, format="json").json()
    assert body["transactionRateLimitPerMinute"] == 50
    # N+1 detector (from the WIP): 6 sequential identical queries under one parent.
    parent = sid()
    spans = [{"span_id": parent, "op": "function", "description": "loop", "_at": 0, "_end": 0.5}]
    spans += [
        {
            "parent_span_id": parent,
            "op": "db",
            "description": f"SELECT * FROM items WHERE id = {i}",
            "_at": 0.01 + i * 0.02,
            "_end": 0.02 + i * 0.02,
        }
        for i in range(6)
    ]
    store(project, transaction_payload(spans=spans))
    issues = api(owner).get(f"{BASE}/issues").json()
    assert issues["total"] == 1 and issues["results"][0]["repeats"] == 6


# --- gen_ai extraction units --------------------------------------------------------------------


def _normalized(spans, **extra):
    payload = transaction_payload(spans=spans, **extra)
    return normalize_transaction(payload, now=timezone.now(), max_spans=100)


def test_agent_usage_counts_only_without_llm_children():
    agent = sid()
    spans = [
        {
            "span_id": agent,
            "op": "gen_ai.invoke_agent",
            "data": {"gen_ai.agent.name": "a", "gen_ai.usage.input_tokens": 99, "gen_ai.usage.output_tokens": 1},
        }
    ]
    calls, runs = genai.extract(_normalized(spans))
    assert calls[0].counts_tokens is True and runs[0].usage.total == 100
    assert runs[0].llm_calls == 0


def test_nested_agents_make_one_run_and_orphan_llm_calls_make_a_transaction_run():
    outer, inner = sid(), sid()
    spans = [
        {"span_id": outer, "op": "gen_ai.invoke_agent", "data": {"gen_ai.agent.name": "orquestador"}},
        {"span_id": inner, "parent_span_id": outer, "op": "gen_ai.invoke_agent", "data": {"gen_ai.agent.name": "sub"}},
        {"parent_span_id": inner, "op": "gen_ai.chat", "data": {"gen_ai.usage.input_tokens": 10}},
        {"op": "gen_ai.chat", "data": {"gen_ai.request.model": "m", "gen_ai.usage.output_tokens": 5}},
    ]
    calls, runs = genai.extract(_normalized(spans, name="job"))
    assert [(r.kind, r.name, r.llm_calls, r.usage.total) for r in runs] == [
        ("agent", "orquestador", 1, 10),
        ("transaction", "job", 1, 5),
    ]
    inner_chat = next(c for c in calls if c.usage.input == 10)
    assert inner_chat.within_agent == "sub"


def test_legacy_ai_keys_and_no_gen_ai_spans():
    calls, runs = genai.extract(_normalized([{"op": "db", "description": "SELECT 1"}]))
    assert calls == [] and runs == []
    legacy = [{"op": "ai.chat_completions.create.openai", "data": {"ai.model_id": "x", "ai.total_tokens.used": 7}}]
    calls, runs = genai.extract(_normalized(legacy))
    assert calls[0].kind == "llm" and calls[0].model == "x" and runs[0].usage.total == 7


def test_link_error_event_ignores_events_without_trace(project):
    from ingest.processing import process_event

    process_event(project, exception_event())
    from performance.models import ErrorTraceLink

    assert not ErrorTraceLink.objects.exists()
    assert link_error_event  # imported hook


def test_future_timestamps_are_clamped(project):
    payload = transaction_payload(start=time.time() + 3600)
    txn = store(project, payload)
    assert txn.timestamp <= timezone.now()
