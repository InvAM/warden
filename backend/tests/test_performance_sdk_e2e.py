"""End-to-end: the official Sentry Python SDK (tracing + anthropic integration) against a live Warden server."""

import json

import pytest
import sentry_sdk
from rest_framework.test import APIClient

from accounts.models import User
from ingest import hooks
from issues.models import Event
from orgs.models import Membership, Organization, Role
from orgs.services import create_project
from performance.models import (
    AgentRun,
    ErrorTraceLink,
    GenAiSpan,
    PerformanceSettings,
    Span,
    Transaction,
    TransactionTag,
)
from privacy.models import PrivacySettings

PROMPT = "Soy la clienta secreta-9921, mi pedido 55 llego roto"  # ASCII: the SDK JSON-escapes span data
ANSWER = "Lamento lo ocurrido: respuesta-privada-3307"
SYSTEM = "Eres el agente de soporte de la tienda"


@pytest.fixture(autouse=True)
def _isolated_sentry_scope():
    """Tags and transaction names set here (also by the Django integration during API calls) must not leak."""
    with sentry_sdk.isolation_scope():
        yield


@pytest.fixture
def warden(live_server):
    org = Organization.objects.create(name="Pattern")
    project = create_project(org, "Agentes", "python")
    user = User.objects.create_user(email="owner@pattern.pe", name="Olga")
    Membership.objects.create(organization=org, user=user, role=Role.OWNER)
    key = project.keys.get()
    host = live_server.url.split("://", 1)[1]
    client = APIClient()
    client.force_login(user)
    return {"project": project, "dsn": f"http://{key.public_key}@{host}/{project.pk}", "api": client}


def _init(dsn, **options):
    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=1.0,
        default_integrations=False,
        auto_enabling_integrations=False,
        environment="e2e",
        release="tienda@2.0.0",
        **options,
    )


def _close():
    sentry_sdk.flush(timeout=10)
    sentry_sdk.get_client().close(timeout=10)
    sentry_sdk.init()


@pytest.mark.django_db(transaction=True)
def test_python_sdk_trace_tree_and_error_link(warden):
    _init(warden["dsn"])
    try:
        sentry_sdk.set_tag("store_id", "tienda-9")
        with sentry_sdk.start_transaction(op="task", name="procesar_pedido") as txn:
            with sentry_sdk.start_span(op="db", name="SELECT * FROM orders WHERE id = 55") as db_span:
                with sentry_sdk.start_span(op="http.client", name="GET https://stock.local/items/55") as http_span:
                    try:
                        raise ZeroDivisionError("stock vacío")
                    except ZeroDivisionError as exc:
                        sentry_sdk.capture_exception(exc)
            with sentry_sdk.start_span(op="serialize", name="render"):
                pass
            trace_id, root_span, db_id, http_id = txn.trace_id, txn.span_id, db_span.span_id, http_span.span_id
    finally:
        _close()

    stored = Transaction.objects.get(project=warden["project"])
    assert (stored.trace_id, stored.span_id, stored.name, stored.op) == (trace_id, root_span, "procesar_pedido", "task")
    assert (stored.environment, stored.release) == ("e2e", "tienda@2.0.0")
    tree = {s.span_id: (s.parent_span_id, s.op) for s in Span.objects.filter(transaction=stored)}
    assert tree[db_id] == (root_span, "db")
    assert tree[http_id] == (db_id, "http.client")
    assert len(tree) == 3
    assert TransactionTag.objects.filter(transaction=stored, key="store_id", value="tienda-9").exists()

    event = Event.objects.get(project=warden["project"])
    link = ErrorTraceLink.objects.get(event=event)
    assert (link.trace_id, link.span_id) == (trace_id, http_id)

    api = warden["api"]
    trace = api.get(f"/api/orgs/pattern/traces/{trace_id}").json()
    assert [t["eventId"] for t in trace["transactions"]] == [stored.event_id]
    assert {s["spanId"] for s in trace["spans"]} == set(tree)
    assert [(e["eventId"], e["spanId"], e["title"]) for e in trace["errors"]] == [
        (event.event_id, http_id, "ZeroDivisionError: stock vacío")
    ]
    meta = api.get(f"/api/orgs/pattern/traces/{trace_id}/meta").json()
    assert meta["transactionCount"] == 1 and meta["errorCount"] == 1


def _anthropic_response(request):
    import httpx2

    body = json.loads(request.content)
    assert body["messages"][0]["content"] == PROMPT  # the SDK sent the real prompt to the (mocked) API
    return httpx2.Response(
        200,
        json={
            "id": "msg_01",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-4-5-20250929",
            "content": [{"type": "text", "text": ANSWER}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {
                "input_tokens": 120,
                "output_tokens": 30,
                "cache_read_input_tokens": 400,
                "cache_creation_input_tokens": 0,
            },
        },
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.filterwarnings("ignore::DeprecationWarning:sentry_sdk.*")  # send_default_pii / model deprecation notices
def test_anthropic_integration_tokens_stored_prompt_dropped_when_opted_out(warden):
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    from sentry_sdk.integrations.anthropic import AnthropicIntegration

    # The project opted out of storing conversations. The privacy denylist is disabled too: the performance app
    # must drop prompt/response content on its own.
    PerformanceSettings.objects.create(project=warden["project"], store_ai_content=False)
    PrivacySettings.objects.create(project=warden["project"], scrub_denylist=False)
    raw_payloads = []
    hooks.register_payload_scrubber(
        lambda ctx, kind, payload: raw_payloads.append(json.dumps(payload, ensure_ascii=False))
    )

    _init(warden["dsn"], send_default_pii=True, integrations=[AnthropicIntegration(include_prompts=True)])
    try:
        client = anthropic.Anthropic(
            api_key="sk-test-not-a-real-key",
            base_url="http://anthropic.mock",
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(_anthropic_response)),
        )
        sentry_sdk.set_tag("store_id", "tienda-3")
        with sentry_sdk.start_transaction(op="function", name="atender_cliente") as txn:
            with sentry_sdk.start_span(op="gen_ai.invoke_agent", name="invoke_agent soporte") as agent:
                agent.set_data("gen_ai.agent.name", "soporte")
                agent.set_data("gen_ai.operation.name", "invoke_agent")
                reply = client.messages.create(
                    model="claude-sonnet-4-5",
                    max_tokens=256,
                    system=SYSTEM,
                    messages=[{"role": "user", "content": PROMPT}],
                )
                assert reply.content[0].text == ANSWER
                with sentry_sdk.start_span(op="gen_ai.execute_tool", name="execute_tool buscar_pedido") as tool:
                    tool.set_data("gen_ai.tool.name", "buscar_pedido")
                    tool.set_data("gen_ai.tool.input", json.dumps({"consulta": PROMPT}))
                    tool.set_data("gen_ai.tool.output", ANSWER)
            trace_id = txn.trace_id
    finally:
        _close()
        hooks._payload_scrubbers.pop()

    # The SDK really sent the content (the test would be meaningless otherwise)...
    sent = "".join(raw_payloads)
    assert PROMPT in sent and ANSWER in sent

    # ...and the gen_ai spans and tokens are stored.
    stored = Transaction.objects.get(project=warden["project"], trace_id=trace_id)
    chat = GenAiSpan.objects.get(transaction=stored, kind="llm")
    assert chat.op == "gen_ai.chat"
    assert chat.model == "claude-sonnet-4-5-20250929"
    # sentry-sdk reports input tokens including the cached ones (120 + 400).
    assert (chat.input_tokens, chat.output_tokens, chat.cached_tokens, chat.total_tokens) == (520, 30, 400, 550)
    run = AgentRun.objects.get(transaction=stored)
    assert (run.name, run.llm_calls, run.tool_calls, run.total_tokens, run.is_failure) == ("soporte", 1, 1, 550, False)

    # Nothing of the prompt, the system prompt, the answer or the tool arguments is stored anywhere.
    everything = json.dumps(
        [
            list(Span.objects.filter(transaction=stored).values("description", "data")),
            stored.data,
            stored.tags,
            list(GenAiSpan.objects.values()),
        ],
        default=str,
    )
    for secret in ("secreta-9921", "respuesta-privada-3307", SYSTEM, "consulta"):
        assert secret not in everything

    # The IA endpoints report the tokens (never money).
    api = warden["api"]
    overview = api.get(
        "/api/orgs/pattern/projects/agentes/performance/ai/overview", {"tag": "store_id:tienda-3"}
    ).json()
    assert overview["totals"]["totalTokens"] == 550 and overview["totals"]["llmCalls"] == 1
    assert overview["models"][0]["model"] == "claude-sonnet-4-5-20250929"
    trace = api.get(f"/api/orgs/pattern/traces/{trace_id}").json()
    assert "secreta-9921" not in json.dumps(trace)
