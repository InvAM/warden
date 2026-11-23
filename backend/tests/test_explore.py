"""Trazabilidad (activity feed + scenario) and the code-quality suggestions of error events."""

import uuid

from django.core.cache import cache
from django.utils import timezone

from integrations.models import CodeMapping, Integration, Repository
from issues import quality
from tests.conftest import exception_event
from tests.test_performance_api import BASE, store
from tests.test_performance_ingest import gen_ai_spans, sid, transaction_payload


def frame(filename="app/orders.py", lineno=10, function="confirm", context="x = 1", **extra):
    return {
        "filename": filename,
        "lineno": lineno,
        "function": function,
        "context_line": context,
        "in_app": True,
        **extra,
    }


def event_with(frames, exc_type="ValueError", value="boom"):
    return {"exception": {"values": [{"type": exc_type, "value": value, "stacktrace": {"frames": frames}}]}}


def ids(items):
    return [i["id"] for i in items]


def test_quality_rules_from_the_stack_trace():
    data = event_with(
        [
            frame(lineno=1840, pre_context=["    try:", "        pay()"], post_context=["    except:", "        pass"]),
            frame(filename="app/cart.py", lineno=12, context="y = " + "a + " * 60 + "b  # TODO revisar"),
            frame(filename="lib/django.py", lineno=9000, in_app=False),
        ],
        exc_type="TypeError",
        value="'NoneType' object is not subscriptable",
    )
    found = quality.suggestions(data, "python", release="")
    assert ids(found) == ["exception_hint", "long_file", "long_line", "todo", "swallowed_error", "no_release"]
    long_file = found[1]
    assert (long_file["file"], long_file["lines"], long_file["exact"]) == ("app/orders.py", 1840, False)
    assert "al menos 1840 líneas" in long_file["detail"]
    # Library frames never produce suggestions.
    assert all(s.get("file") != "lib/django.py" for s in found)

    assert quality.suggestions(event_with([frame()]), "python", release="shop@1") == []


def test_quality_minified_and_recursion():
    minified = event_with([frame(filename="static/app.min.js", lineno=1, colno=48211, context="a" * 900)])
    assert ids(quality.suggestions(minified, "javascript", "web@1")) == ["minified"]
    loop = event_with([frame(function="walk", lineno=20 + i % 2) for i in range(8)])
    assert "recursion" in ids(quality.suggestions(loop, "python", "shop@1"))


def test_quality_rules_from_the_whole_file():
    body = "\n".join(
        ["def small():", "    return 1", "", "def big(order):"] + ["    x = 1"] * 80 + ["    return x", ""]
    )
    text = body + "\n".join(["# relleno"] * 500)
    found = quality.source_suggestions(text, "app/orders.py", 40)
    assert ids(found) == ["long_file", "long_function"]
    assert found[0]["exact"] is True and found[0]["lines"] == len(text.splitlines())
    assert (found[1]["function"], found[1]["line"], found[1]["lines"]) == ("big", 4, 82)

    js = "\n".join(["export function total(items) {"] + ["  if (a) {"] * 6 + ["  go();"] + ["  }"] * 6 + ["}"])
    assert ids(quality.source_suggestions(js, "src/cart.ts", 8)) == ["deep_nesting"]


def _error_in_trace(project, trace_id, span_id, callbacks):
    from ingest.processing import process_event

    payload = exception_event("TypeError", "'NoneType' object is not subscriptable")
    payload["contexts"] = {"trace": {"trace_id": trace_id, "span_id": span_id}}
    with callbacks(execute=True):
        return process_event(project, payload)


def test_activity_feed_and_scenario(api, owner, project, django_capture_on_commit_callbacks):
    ok = transaction_payload(name="consultar_stock", duration=0.2)
    store(project, ok)
    ai = transaction_payload(name="agente.atender", spans=gen_ai_spans())
    store(project, ai)
    broken = transaction_payload(name="confirmar_pedido")
    store(project, broken)
    trace_id = broken["contexts"]["trace"]["trace_id"]
    _error_in_trace(project, trace_id, broken["contexts"]["trace"]["span_id"], django_capture_on_commit_callbacks)
    # An error with no transaction at all.
    from ingest.processing import process_event

    process_event(project, exception_event("KeyError", "'customer_id'"))

    feed = api(owner).get(f"{BASE}/activity").json()["results"]
    by_name = {i["name"]: i for i in feed}
    assert by_name["consultar_stock"]["status"] == "ok" and by_name["consultar_stock"]["kind"] == "normal"
    assert by_name["agente.atender"]["kind"] == "ai" and by_name["agente.atender"]["status"] == "error"  # tool failed
    assert by_name["confirmar_pedido"]["status"] == "error" and by_name["confirmar_pedido"]["errorCount"] == 1
    orphan = next(i for i in feed if i["type"] == "error")
    assert "KeyError" in orphan["name"]
    assert len(feed) == 4  # the error inside a stored trace is not listed twice

    assert [i["name"] for i in api(owner).get(f"{BASE}/activity", {"status": "ok"}).json()["results"]] == [
        "consultar_stock"
    ]
    assert [i["kind"] for i in api(owner).get(f"{BASE}/activity", {"kind": "ai"}).json()["results"]] == ["ai"]
    # AI operations say what their agent did; the others carry no AI summary.
    summary = by_name["agente.atender"]["ai"]
    assert summary["agents"] == ["soporte"] and summary["llmCalls"] >= 1 and summary["totalTokens"] > 0
    assert summary["negative"] is False and by_name["consultar_stock"]["ai"] is None
    from performance.models import RunScore

    now = timezone.now()
    RunScore.objects.create(
        project=project,
        trace_id=ai["contexts"]["trace"]["trace_id"],
        name="utilidad",
        value=0,
        source="app",
        created_at=now,
        updated_at=now,
    )
    disliked = api(owner).get(f"{BASE}/activity", {"feedback": "negative"}).json()["results"]
    assert [i["name"] for i in disliked] == ["agente.atender"] and disliked[0]["ai"]["negative"] is True
    assert [i["type"] for i in api(owner).get(f"{BASE}/activity", {"kind": "error"}).json()["results"]] == ["error"]
    assert ids(api(owner).get(f"{BASE}/activity", {"q": "stock"}).json()["results"]) == [
        by_name["consultar_stock"]["id"]
    ]
    page = api(owner).get(f"{BASE}/activity", {"limit": 2}).json()
    assert len(page["results"]) == 2 and page["next"]
    rest = api(owner).get(f"{BASE}/activity", {"limit": 10, "before": page["next"]}).json()["results"]
    assert len(rest) == 2 and not set(ids(rest)) & set(ids(page["results"]))
    assert api(owner).get(f"{BASE}/activity", {"status": "raro"}).status_code == 400

    scene = api(owner).get(f"{BASE}/activity/operations/{by_name['confirmar_pedido']['id']}").json()
    assert scene["focus"]["type"] == "operation" and scene["trace"]["traceId"] == trace_id
    error = scene["errors"][0]
    assert error["exception"]["values"][0]["type"] == "TypeError"
    assert error["suggestions"][0]["id"] == "exception_hint" and error["spanId"]
    assert scene["runs"] == [] and scene["logs"] == [] and scene["replays"] == []

    ai_scene = api(owner).get(f"{BASE}/activity/operations/{by_name['agente.atender']['id']}").json()
    assert ai_scene["runs"][0]["name"] == "soporte" and ai_scene["runs"][0]["isFailure"]

    lone = api(owner).get(f"{BASE}/activity/errors/{orphan['id']}").json()
    assert lone["trace"] is None and lone["errors"][0]["eventId"] == orphan["id"]
    assert api(owner).get(f"{BASE}/activity/operations/{uuid.uuid4().hex}").status_code == 404


def test_activity_access(api, outsider, project):
    assert api(outsider).get(f"{BASE}/activity").status_code in (403, 404)


def test_code_quality_reads_the_linked_repository(api, owner, org, project, monkeypatch):
    from ingest.processing import process_event
    from integrations import views

    cache.clear()
    payload = exception_event("ValueError", "boom", frames=[frame(filename="/srv/app/orders/services.py", lineno=40)])
    stored = process_event(project, payload)
    url = f"/api/orgs/{org.slug}/projects/{project.slug}/code-quality"
    assert api(owner).get(url, {"eventId": stored.event_id}).json()["reason"] == "no_mapping"

    integration = Integration.objects.create(organization=org, provider="github", name="gh")
    repo = Repository.objects.create(
        organization=org, integration=integration, full_name="pattern/shop", url="https://github.com/pattern/shop"
    )
    CodeMapping.objects.create(
        project=project, repository=repo, stack_root="/srv/app/", source_root="src/", branch="main"
    )
    text = "\n".join(["def confirm(order):"] + ["    x = 1"] * 700)
    calls = []

    class FakeClient:
        def get_file(self, full_name, path, ref):
            calls.append((full_name, path, ref))
            return text

    monkeypatch.setattr(views, "github_client", lambda integration: FakeClient())
    body = api(owner).get(url, {"eventId": stored.event_id}).json()
    assert body["available"] and body["files"] == [
        {
            "path": "src/orders/services.py",
            "repository": "pattern/shop",
            "lines": 701,
            "url": "https://github.com/pattern/shop/blob/main/src/orders/services.py#L40",
        }
    ]
    assert ids(body["suggestions"]) == ["long_file", "long_function"]
    api(owner).get(url, {"eventId": stored.event_id})
    assert calls == [("pattern/shop", "src/orders/services.py", "main")]  # second read comes from the cache
    assert sid()
