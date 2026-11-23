"""Performance feature: ingestion of transactions (scrubbing, spans, tags, gen_ai, rate limit, retention)."""

import json
import time
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from ingest import hooks
from ingest.hooks import DropEvent
from performance import jobs
from performance.models import (
    AgentRun,
    ErrorTraceLink,
    GenAiSpan,
    PerformanceSettings,
    Span,
    Transaction,
    TransactionRateWindow,
    TransactionTag,
)
from tests.conftest import exception_event, make_envelope
from warden.retention import project_data

PROMPT = "Hola, soy el cliente secreto-7731 y quiero devolver mi pedido"
ANSWER = "Claro, respuesta-confidencial-4410 para tu pedido"


def sid() -> str:
    return uuid.uuid4().hex[:16]


def transaction_payload(*, trace_id=None, name="/api/orders", spans=(), tags=None, start=None, duration=0.5, **extra):
    start = start or time.time() - 5
    root = sid()
    payload = {
        "type": "transaction",
        "event_id": uuid.uuid4().hex,
        "transaction": name,
        "transaction_info": {"source": "route"},
        "start_timestamp": start,
        "timestamp": start + duration,
        "platform": "python",
        "environment": "production",
        "release": "shop@1.0.0",
        "contexts": {"trace": {"trace_id": trace_id or uuid.uuid4().hex, "span_id": root, "op": "http.server"}},
        "spans": [
            dict(s, start_timestamp=start + s.get("_at", 0.01), timestamp=start + s.get("_end", 0.1)) for s in spans
        ],
        "tags": tags or {},
    }
    for span in payload["spans"]:
        span.setdefault("span_id", sid())
        span.setdefault("parent_span_id", root)
        span.setdefault("trace_id", payload["contexts"]["trace"]["trace_id"])
        span.pop("_at", None)
        span.pop("_end", None)
    payload.update(extra)
    return payload


def txn_envelope(payload) -> bytes:
    return make_envelope(
        header={"event_id": payload["event_id"]},
        extra_items=[({"type": "transaction"}, json.dumps(payload).encode())],
    )


@pytest.fixture
def send_txn(ingest):
    def _send(payload, status=200):
        response = ingest(txn_envelope(payload))
        assert response.status_code == status, response.content
        return response

    return _send


def test_transaction_with_span_tree_is_stored(send_txn, project):
    db_span = {"span_id": sid(), "op": "db", "description": "SELECT * FROM orders WHERE id = 42", "status": "ok"}
    child = {
        "op": "http.client",
        "description": "GET https://api.example.com/stock/42",
        "parent_span_id": db_span["span_id"],
        "data": {"http.response.status_code": 503},
        "_at": 0.02,
        "_end": 0.05,
    }
    payload = transaction_payload(spans=[db_span, child], tags={"store_id": "tienda-42"})
    send_txn(payload)

    txn = Transaction.objects.get(project=project)
    assert txn.event_id == payload["event_id"]
    assert txn.trace_id == payload["contexts"]["trace"]["trace_id"]
    assert txn.name == "/api/orders"
    assert txn.op == "http.server"
    assert txn.duration_ms == pytest.approx(500, abs=1)
    assert txn.span_count == 2
    spans = {s.op: s for s in Span.objects.filter(transaction=txn)}
    assert spans["db"].parent_span_id == txn.span_id
    assert spans["db"].normalized == "SELECT * FROM orders WHERE id = %s"
    assert spans["http.client"].parent_span_id == db_span["span_id"]
    assert spans["http.client"].status == "unavailable"
    assert list(TransactionTag.objects.filter(transaction=txn).values_list("key", "value")) == [
        ("store_id", "tienda-42")
    ]
    # Duplicate event ids are ignored.
    send_txn(payload)
    assert Transaction.objects.filter(project=project).count() == 1


def test_scrubbers_run_on_transactions_and_drop_event_skips_item(send_txn, project):
    seen = []

    def scrubber(ctx, kind, payload):
        seen.append(kind)
        if payload.get("transaction") == "/drop-me":
            raise RuntimeError("scrubber crashed")
        payload.setdefault("tags", {})["scrubbed"] = "yes"

    hooks.register_payload_scrubber(scrubber)
    try:
        send_txn(transaction_payload(name="/keep"))
        send_txn(transaction_payload(name="/drop-me"))  # still 200 for the SDK
    finally:
        hooks._payload_scrubbers.remove(scrubber)
    assert seen == ["transaction", "transaction"]
    assert list(Transaction.objects.values_list("name", flat=True)) == ["/keep"]
    assert ["scrubbed", "yes"] in Transaction.objects.get().tags


def test_drop_event_propagates_from_handler(project):
    from ingest.envelope import EnvelopeItem
    from ingest.hooks import IngestContext
    from performance.ingestion import handle_transaction_item

    def scrubber(ctx, kind, payload):
        raise DropEvent("nope")

    hooks.register_payload_scrubber(scrubber)
    try:
        item = EnvelopeItem(type="transaction", headers={}, payload=json.dumps(transaction_payload()).encode())
        with pytest.raises(DropEvent):
            handle_transaction_item(IngestContext(project=project), item)
    finally:
        hooks._payload_scrubbers.remove(scrubber)
    assert not Transaction.objects.exists()


def gen_ai_spans():
    agent = sid()
    tool = sid()
    return [
        {
            "span_id": agent,
            "op": "gen_ai.invoke_agent",
            "description": "invoke_agent soporte",
            "data": {"gen_ai.agent.name": "soporte", "gen_ai.operation.name": "invoke_agent"},
            "_at": 0.0,
            "_end": 0.45,
        },
        {
            "parent_span_id": agent,
            "op": "gen_ai.chat",
            "description": "chat claude-sonnet",
            "data": {
                "gen_ai.operation.name": "chat",
                "gen_ai.system": "anthropic",
                "gen_ai.request.model": "claude-sonnet",
                "gen_ai.response.model": "claude-sonnet-20260101",
                "gen_ai.usage.input_tokens": 1200,
                "gen_ai.usage.input_tokens.cached": 1000,
                "gen_ai.usage.output_tokens": 80,
                "gen_ai.usage.total_tokens": 1280,
                "gen_ai.request.messages": json.dumps([{"role": "user", "content": PROMPT}]),
                "gen_ai.response.text": json.dumps([ANSWER]),
                "gen_ai.system_instructions": "Eres un agente. " + PROMPT,
                "gen_ai.request.available_tools": json.dumps([{"name": "buscar_pedido"}]),
            },
            "_at": 0.01,
            "_end": 0.2,
        },
        {
            "span_id": tool,
            "parent_span_id": agent,
            "op": "gen_ai.execute_tool",
            "description": "execute_tool buscar_pedido",
            "status": "internal_error",
            "data": {
                "gen_ai.tool.name": "buscar_pedido",
                "gen_ai.tool.input": json.dumps({"q": PROMPT}),
                "gen_ai.tool.output": ANSWER,
            },
            "_at": 0.21,
            "_end": 0.3,
        },
        {
            "parent_span_id": tool,
            "op": "gen_ai.chat",
            "description": "chat claude-haiku",
            "data": {
                "gen_ai.request.model": "claude-haiku",
                "gen_ai.usage.input_tokens": 300,
                "gen_ai.usage.output_tokens": 20,
            },
            "_at": 0.22,
            "_end": 0.28,
        },
    ]


def test_gen_ai_spans_runs_and_tokens_without_content(send_txn, project, settings):
    PerformanceSettings.objects.create(project=project, store_ai_content=False)  # the project opted out
    send_txn(transaction_payload(name="agent.run", spans=gen_ai_spans(), tags={"store_id": "tienda-7"}))

    txn = Transaction.objects.get()
    calls = {
        c.op + ":" + (c.model or c.tool_name or c.agent_name): c for c in GenAiSpan.objects.filter(transaction=txn)
    }
    sonnet = calls["gen_ai.chat:claude-sonnet-20260101"]
    assert (sonnet.kind, sonnet.input_tokens, sonnet.cached_tokens, sonnet.output_tokens, sonnet.total_tokens) == (
        "llm",
        1200,
        1000,
        80,
        1280,
    )
    haiku = calls["gen_ai.chat:claude-haiku"]
    assert (haiku.within_tool, haiku.within_agent, haiku.total_tokens) == ("buscar_pedido", "soporte", 320)
    tool = calls["gen_ai.execute_tool:buscar_pedido"]
    assert tool.kind == "tool" and tool.is_failure
    agent = calls["gen_ai.invoke_agent:soporte"]
    assert agent.kind == "agent" and not agent.counts_tokens

    run = AgentRun.objects.get()
    assert (run.kind, run.name, run.llm_calls, run.tool_calls) == ("agent", "soporte", 2, 1)
    assert (run.input_tokens, run.output_tokens, run.cached_tokens, run.total_tokens) == (1500, 100, 1000, 1600)
    assert run.is_failure  # the tool failed
    assert sorted(run.llm_models) == ["claude-haiku", "claude-sonnet-20260101"]

    # No prompt, response, instructions or tool arguments anywhere.
    stored = json.dumps(list(Span.objects.values("description", "data"))) + json.dumps(txn.data)
    for secret in ("secreto-7731", "respuesta-confidencial-4410", "Eres un agente", "available_tools", "tool.input"):
        assert secret not in stored
    chat = Span.objects.get(op="gen_ai.chat", description="chat claude-sonnet")
    assert chat.data["gen_ai.usage.input_tokens"] == 1200  # not filtered by the "token" key scrubber
    assert not any(k in chat.data for k in ("gen_ai.request.messages", "gen_ai.response.text"))


def test_error_counted_on_run_when_error_arrives_first(
    send_txn, send_event, project, django_capture_on_commit_callbacks
):
    spans = gen_ai_spans()
    payload = transaction_payload(name="agent.run", spans=spans)
    trace_id = payload["contexts"]["trace"]["trace_id"]
    tool_span = spans[2]["span_id"]
    with django_capture_on_commit_callbacks(execute=True):
        send_event(exception_event(contexts={"trace": {"trace_id": trace_id, "span_id": tool_span}}))
    send_txn(payload)
    assert AgentRun.objects.get().error_count == 1
    # And when the error arrives afterwards.
    with django_capture_on_commit_callbacks(execute=True):
        send_event(exception_event(value="again", contexts={"trace": {"trace_id": trace_id, "span_id": tool_span}}))
    assert AgentRun.objects.get().error_count == 2
    assert ErrorTraceLink.objects.filter(trace_id=trace_id, span_id=tool_span).count() == 2


def test_transactions_have_their_own_rate_limit(ingest, send_txn, send_event, project, settings):
    settings.WARDEN_TRANSACTION_RATE_LIMIT = 2
    send_txn(transaction_payload())
    send_txn(transaction_payload())
    response = ingest(txn_envelope(transaction_payload()))
    assert response.status_code == 429
    assert response["X-Sentry-Rate-Limits"].split(":")[1] == "transaction;span"
    assert Transaction.objects.count() == 2
    # Errors keep their own quota.
    send_event(exception_event())
    # Per-project override (0 = unlimited).
    PerformanceSettings.objects.create(project=project, transaction_rate_limit_per_minute=0)
    send_txn(transaction_payload())
    assert Transaction.objects.count() == 3


def test_retention_job_and_project_data_registry(send_txn, project, settings):
    settings.EVENT_RETENTION_DAYS = 10
    old = transaction_payload(name="/old", spans=gen_ai_spans(), start=time.time() - 11 * 86400)
    send_txn(old)
    send_txn(transaction_payload(name="/new", spans=gen_ai_spans()))
    TransactionRateWindow.objects.create(project=project, window_start=timezone.now() - timedelta(hours=2))
    result = jobs.retention()
    assert result["transactions"] == 1
    assert list(Transaction.objects.values_list("name", flat=True)) == ["/new"]
    assert AgentRun.objects.count() == 1 and GenAiSpan.objects.filter(transaction__name="/old").count() == 0
    assert not TransactionRateWindow.objects.filter(window_start__lt=timezone.now() - timedelta(hours=1)).exists()

    names = {kind.name for kind in project_data()}
    assert {"performance.transactions", "performance.spans"} <= names

    settings.WARDEN_TRANSACTION_RETENTION_DAYS = 30  # never longer than EVENT_RETENTION_DAYS
    from performance import conf

    assert conf.retention_days() == 10


def test_periodic_job_registered():
    from warden.periodic import jobs as periodic_jobs

    assert "performance.retention" in {job.name for job in periodic_jobs()}


def test_privacy_default_denylist_scrubs_transaction_payload(project):
    """The privacy scrubber sees the transaction before storage (kind "transaction")."""
    from privacy.services import scrub_payload

    payload = transaction_payload(spans=gen_ai_spans())
    hooks_ctx = hooks.IngestContext(project=project)
    scrub_payload(hooks_ctx, "transaction", payload)
    chat = payload["spans"][1]["data"]
    assert chat["gen_ai.request.messages"] == "[filtrado]"
    assert chat["gen_ai.response.text"] == "[filtrado]"
    assert chat["gen_ai.usage.input_tokens"] == 1200


def v2_span_item(payload, spans) -> tuple[dict, bytes]:
    """The v2 `span` item sentry-python sends with the gen_ai spans of a transaction (same envelope)."""
    segment = payload["contexts"]["trace"]["span_id"]
    items = []
    for span in spans:
        attributes = {k: {"value": v, "type": "string"} for k, v in span.get("data", {}).items()}
        attributes["sentry.op"] = {"value": span["op"], "type": "string"}
        attributes["sentry.segment.id"] = {"value": segment, "type": "string"}
        items.append(
            {
                "trace_id": payload["contexts"]["trace"]["trace_id"],
                "span_id": span.get("span_id") or sid(),
                "parent_span_id": span.get("parent_span_id") or segment,
                "name": span.get("description", ""),
                "status": span.get("status", "ok"),
                "is_segment": False,
                "start_timestamp": payload["start_timestamp"] + 0.01,
                "end_timestamp": payload["start_timestamp"] + 0.2,
                "attributes": attributes,
            }
        )
    return {"type": "span", "item_count": len(items)}, json.dumps({"version": 2, "items": items}).encode()


def test_v2_gen_ai_span_item_is_attached_to_its_transaction(ingest, project, settings):
    PerformanceSettings.objects.create(project=project, store_ai_content=False)  # the project opted out
    settings.WARDEN_TRANSACTION_RATE_LIMIT = 1  # the span item must not count as a second transaction
    spans = gen_ai_spans()
    payload = transaction_payload(name="agent.run", spans=[{"op": "db", "description": "SELECT 1"}])
    body = make_envelope(
        header={"event_id": payload["event_id"]},
        extra_items=[({"type": "transaction"}, json.dumps(payload).encode()), v2_span_item(payload, spans)],
    )
    assert ingest(body).status_code == 200
    txn = Transaction.objects.get()
    assert txn.span_count == 5
    assert Span.objects.filter(transaction=txn, op="gen_ai.chat").count() == 2
    assert not Span.objects.filter(transaction__isnull=True).exists()
    run = AgentRun.objects.get(transaction=txn)
    assert (run.name, run.llm_calls, run.total_tokens) == ("soporte", 2, 1600)
    assert txn.breakdown["gen_ai"] > 0
    stored = json.dumps(list(Span.objects.values("data")))
    assert "secreto-7731" not in stored and "sentry.segment.id" not in stored


def test_spans_arriving_before_their_transaction_are_adopted(ingest, send_txn, project):
    spans = gen_ai_spans()
    payload = transaction_payload(name="agent.run")
    early = make_envelope(extra_items=[v2_span_item(payload, spans)])
    assert ingest(early).status_code == 200
    assert Span.objects.filter(transaction__isnull=True).count() == 4
    send_txn(payload)
    txn = Transaction.objects.get()
    assert Span.objects.filter(transaction=txn).count() == 4 and txn.span_count == 4
    assert AgentRun.objects.get(transaction=txn).llm_calls == 2


def test_numeric_span_data_survives_privacy_scrubbing(ingest, send_txn, project):
    """The privacy scrubber rewrites numbers in span data (cards, phones); ids, tokens and sizes must survive."""
    from privacy.services import scrub_payload

    card_like = 378282246310005  # 15 digits, Luhn-valid
    phone_like = 987654321  # 9 digits starting with 9
    data = {
        "thread.id": card_like,
        "db.rows_affected": phone_like,
        "gen_ai.usage.input_tokens": 912345678,
        "gen_ai.usage.output_tokens": 42,
        "http.response.status_code": 200,
        "note": "llámame al 987654321",
    }
    # The scrubber alone does rewrite them (otherwise this test proves nothing).
    probe = transaction_payload(spans=[{"op": "gen_ai.chat", "data": dict(data)}])
    scrub_payload(hooks.IngestContext(project=project), "transaction", probe)
    assert probe["spans"][0]["data"]["thread.id"] != card_like

    payload = transaction_payload(spans=[{"op": "gen_ai.chat", "data": dict(data)}])
    payload["contexts"]["trace"]["data"] = {"thread.id": card_like}
    send_txn(payload)
    span = Span.objects.get(op="gen_ai.chat")
    assert span.data["thread.id"] == card_like
    assert span.data["db.rows_affected"] == phone_like
    assert span.data["gen_ai.usage.input_tokens"] == 912345678
    assert span.data["http.response.status_code"] == 200
    assert "987654321" not in span.data["note"]  # strings are still scrubbed
    assert GenAiSpan.objects.get().input_tokens == 912345678
    assert Transaction.objects.get().data["contexts"]["trace"]["data"]["thread.id"] == card_like

    # Same for the v2 span item sentry-python sends with gen_ai spans.
    other = transaction_payload(name="other")
    item = v2_span_item(other, [{"op": "gen_ai.chat", "data": {}}])
    body = json.loads(item[1])
    body["items"][0]["attributes"]["thread.id"] = {"value": card_like, "type": "integer"}
    body["items"][0]["attributes"]["gen_ai.usage.output_tokens"] = {"value": phone_like, "type": "integer"}
    assert ingest(make_envelope(extra_items=[(item[0], json.dumps(body).encode())])).status_code == 200
    standalone = Span.objects.get(transaction__isnull=True)
    assert standalone.data["thread.id"] == card_like
    assert standalone.data["gen_ai.usage.output_tokens"] == phone_like


def test_denylisted_numeric_values_stay_filtered(send_txn, project):
    from privacy.models import PrivacySettings

    PrivacySettings.objects.create(project=project, denylist=["numero_pedido"])
    send_txn(transaction_payload(spans=[{"op": "db", "data": {"numero_pedido": 4242, "rows": 3}}]))
    data = Span.objects.get().data
    assert data["rows"] == 3 and data["numero_pedido"] == "[filtrado]"
