import pytest

from ingest import hooks
from issues.models import Event

from .conftest import exception_event, make_envelope


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    monkeypatch.setattr(hooks, "_item_handlers", {})
    monkeypatch.setattr(hooks, "_event_filters", [])
    monkeypatch.setattr(hooks, "_payload_scrubbers", [])
    monkeypatch.setattr(hooks, "_event_enrichers", [])
    monkeypatch.setattr(hooks, "_event_stored", [])


def test_item_handler_receives_non_event_items(ingest, project):
    seen = []
    hooks.register_item_handler("check_in", lambda ctx, item: seen.append((ctx.project.pk, item.payload)))
    body = make_envelope(extra_items=[({"type": "check_in"}, b'{"status": "ok"}'), ({"type": "session"}, b"{}")])
    assert ingest(body).status_code == 200
    assert seen == [(project.pk, b'{"status": "ok"}')]


def test_filter_drops_event_without_counting_it(ingest, project):
    def no_localhost(ctx, raw):
        if raw.get("server_name") == "localhost":
            raise hooks.DropEvent("localhost")

    hooks.register_event_filter(no_localhost)
    project.rate_limit_per_minute = 1
    project.save()
    for _ in range(3):
        assert ingest(make_envelope([exception_event(server_name="localhost")])).status_code == 200
    assert ingest(make_envelope([exception_event()])).status_code == 200
    assert Event.objects.filter(project=project).count() == 1


def test_enricher_runs_before_grouping(send_event, project):
    def rename(ctx, event):
        for value in event.data["exception"]["values"]:
            value["type"] = "Renamed"

    hooks.register_event_enricher(rename)
    send_event(exception_event("ValueError"))
    assert Event.objects.get(project=project).title.startswith("Renamed")


def test_enricher_errors_do_not_break_ingestion(send_event, project):
    hooks.register_event_enricher(lambda ctx, event: 1 / 0)
    send_event(exception_event())
    assert Event.objects.filter(project=project).count() == 1


def test_stored_hook_runs_after_commit(send_event, django_capture_on_commit_callbacks):
    stored = []
    hooks.register_event_stored(lambda ctx, s: stored.append((s.outcome, s.issue.pk, s.event.event_id)))
    with django_capture_on_commit_callbacks(execute=True):
        event_id = send_event(exception_event())
    with django_capture_on_commit_callbacks(execute=True):
        send_event(exception_event())
    assert [s[0] for s in stored] == ["new", "existing"]
    assert stored[0][2] == event_id
    assert stored[0][1] == stored[1][1]


def test_scrubber_runs_before_storing_and_can_clear_ip(ingest, project):
    def scrub(ctx, kind, payload):
        assert kind == "event"
        payload["message"] = payload.get("message", "").replace("ana@example.com", "[email]")
        ctx.client_ip = None

    hooks.register_payload_scrubber(scrub)
    event = exception_event()
    event["message"] = "cliente ana@example.com"
    event["user"] = {"id": "42", "ip_address": "{{auto}}"}
    assert ingest(make_envelope([event])).status_code == 200
    stored = Event.objects.get(project=project)
    assert "ana@example.com" not in str(stored.data)
    assert "[email]" in str(stored.data)
    assert "ip_address" not in stored.data["user"]


def test_failing_scrubber_drops_event(ingest, project):
    hooks.register_payload_scrubber(lambda ctx, kind, payload: 1 / 0)
    assert ingest(make_envelope([exception_event()])).status_code == 200
    assert not Event.objects.filter(project=project).exists()


def test_item_handler_can_drop_via_scrubber(ingest, project):
    stored = []

    def handler(ctx, item):
        hooks.run_payload_scrubbers(ctx, item.type, {"raw": item.payload})
        stored.append(item.type)

    hooks.register_item_handler("transaction", handler)
    hooks.register_payload_scrubber(lambda ctx, kind, payload: 1 / 0 if kind == "transaction" else None)
    body = make_envelope([exception_event()], extra_items=[({"type": "transaction"}, b"{}")])
    assert ingest(body).status_code == 200
    assert stored == []
    assert Event.objects.filter(project=project).count() == 1
