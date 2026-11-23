"""AI conversation content (stored unless the project turns it off) and the HTTP-method filters."""

import json

from ingest.processing import process_event
from performance.models import PerformanceSettings, Span
from tests.conftest import exception_event
from tests.test_performance_api import BASE, store
from tests.test_performance_ingest import ANSWER, PROMPT, gen_ai_spans, transaction_payload


def test_content_is_stored_by_default_and_served_on_demand(api, owner, outsider, project):
    payload = transaction_payload(name="agent.run", spans=gen_ai_spans())
    txn = store(project, payload)
    chat = Span.objects.get(transaction=txn, op="gen_ai.chat", description="chat claude-sonnet")
    content = chat.data["_ai"]
    # The SDK sends JSON strings: they are decoded so each message can be drawn.
    assert content["input"] == [{"role": "user", "content": PROMPT}]
    assert content["output"] == [ANSWER] and content["system"].startswith("Eres un agente")
    assert content["tools"] == [{"name": "buscar_pedido"}]
    tool = Span.objects.get(transaction=txn, op="gen_ai.execute_tool")
    assert tool.data["_ai"] == {"toolInput": {"q": PROMPT}, "toolOutput": ANSWER}
    # The raw keys are still not kept, and spans without content get no field.
    assert "gen_ai.request.messages" not in chat.data
    assert "_ai" not in Span.objects.get(transaction=txn, op="gen_ai.invoke_agent").data

    url = f"{BASE}/ai/content"
    body = api(owner).get(url, {"trace": txn.trace_id, "span": chat.span_id}).json()
    assert body == {"stored": True, "content": content}
    assert api(owner).get(url, {"trace": txn.trace_id, "span": "0" * 16}).status_code == 404
    assert api(owner).get(url, {"trace": txn.trace_id}).status_code == 400
    assert api(outsider).get(url, {"trace": txn.trace_id, "span": chat.span_id}).status_code in (403, 404)
    # The trace response does not carry conversations: they are fetched one step at a time.
    trace = api(owner).get(f"/api/orgs/pattern/traces/{txn.trace_id}").json()
    assert PROMPT not in json.dumps(trace) and '"_ai"' not in json.dumps(trace)


def test_content_is_dropped_when_the_project_turns_it_off(api, owner, project):
    saved = api(owner).put(f"{BASE}/settings", {"storeAiContent": False}, format="json")
    assert saved.status_code == 200 and saved.json()["storeAiContent"] is False
    assert PerformanceSettings.objects.get(project=project).store_ai_content is False
    txn = store(project, transaction_payload(name="agent.run", spans=gen_ai_spans()))
    stored = json.dumps(list(Span.objects.filter(transaction=txn).values("data")))
    assert "secreto-7731" not in stored and '"_ai"' not in stored
    chat = Span.objects.filter(transaction=txn, op="gen_ai.chat").first()
    body = api(owner).get(f"{BASE}/ai/content", {"trace": txn.trace_id, "span": chat.span_id}).json()
    assert body == {"stored": False, "content": None}


def test_large_content_is_capped(project):
    spans = gen_ai_spans()
    messages = [{"role": "user", "content": f"mensaje {i} " + "x" * 9000} for i in range(40)]
    spans[1]["data"]["gen_ai.request.messages"] = json.dumps(messages)
    txn = store(project, transaction_payload(name="agent.run", spans=spans))
    content = Span.objects.get(transaction=txn, description="chat claude-sonnet").data["_ai"]
    assert content["truncated"] is True and len(json.dumps(content)) < 80_000
    assert len(content["input"][-1]["content"]) <= 8001  # each text is cut…
    assert content["input"][-1]["content"].startswith("mensaje 39")  # …and the most recent messages are the ones kept


def test_activity_filters_by_http_method(api, owner, project):
    store(project, transaction_payload(name="POST /api/checkout"))
    store(project, transaction_payload(name="/api/orders", request={"method": "GET", "url": "https://x.pe/api/orders"}))
    store(project, transaction_payload(name="generar_factura"))
    event = exception_event("KeyError", "'customer_id'")
    event["request"] = {"method": "delete", "url": "https://x.pe/api/orders/7"}
    process_event(project, event)

    def names(**params):
        return sorted(i["name"].split(":")[0] for i in api(owner).get(f"{BASE}/activity", params).json()["results"])

    assert names(method="POST") == ["POST /api/checkout"]
    assert names(method="get") == ["/api/orders"]
    assert names(method="DELETE") == ["KeyError"]
    assert len(names()) == 4
    feed = {i["name"].split(":")[0]: i for i in api(owner).get(f"{BASE}/activity").json()["results"]}
    assert feed["POST /api/checkout"]["method"] == "POST" and feed["/api/orders"]["method"] == "GET"
    assert feed["generar_factura"]["method"] is None and feed["KeyError"]["method"] == "DELETE"
    assert api(owner).get(f"{BASE}/activity", {"method": "BORRAR"}).status_code == 400


def test_issue_search_by_http_method(api, owner, project):
    for etype, method in (("ValueError", "POST"), ("KeyError", "GET"), ("TypeError", None)):
        event = exception_event(etype, "boom")
        if method:
            event["request"] = {"method": method, "url": "https://x.pe/api"}
        process_event(project, event)
    url = f"/api/orgs/pattern/projects/{project.slug}/issues"

    def titles(query):
        response = api(owner).get(url, {"query": query})
        assert response.status_code == 200, response.content
        return sorted(i["title"].split(":")[0] for i in response.json()["results"])

    assert titles("http.method:POST") == ["ValueError"]
    assert titles("method:get") == ["KeyError"]
    assert titles("!http.method:POST") == ["KeyError", "TypeError"]


def test_content_through_the_envelope_skips_the_denylist_but_not_the_pattern_rules(ingest, project):
    """End to end: the default privacy denylist names the prompt keys; a project that stores conversations keeps
    the text, with e-mails and the like still masked."""
    from tests.conftest import make_envelope

    spans = gen_ai_spans()
    spans[1]["data"]["gen_ai.request.messages"] = json.dumps(
        [{"role": "user", "content": "Soy ana@example.com, mi clave es x", "prompt": "interno-551"}]
    )
    payload = transaction_payload(name="agent.run", spans=spans)
    body = make_envelope(
        header={"event_id": payload["event_id"]},
        extra_items=[({"type": "transaction"}, json.dumps(payload).encode())],
    )
    assert ingest(body).status_code == 200
    content = Span.objects.get(description="chat claude-sonnet").data["_ai"]
    message = content["input"][0]
    assert message["content"].startswith("Soy ") and "ana@example.com" not in json.dumps(content)
    assert message["prompt"] == "[filtrado]"  # other denylisted keys inside the conversation are still filtered
    assert content["output"] == [ANSWER]

    PerformanceSettings.objects.create(project=project, store_ai_content=False)
    again = transaction_payload(name="agent.run", spans=gen_ai_spans())
    body = make_envelope(
        header={"event_id": again["event_id"]},
        extra_items=[({"type": "transaction"}, json.dumps(again).encode())],
    )
    assert ingest(body).status_code == 200
    assert not Span.objects.filter(trace_id=again["contexts"]["trace"]["trace_id"], data__has_key="_ai").exists()
