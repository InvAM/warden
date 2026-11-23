"""Privacy feature: scrubbing through the real ingestion endpoints, counters and the Python SDK end to end."""

import json
from datetime import timedelta

import pytest
import sentry_sdk
from django.utils import timezone

from issues.models import Event, Issue
from orgs.models import Organization
from orgs.services import create_project
from privacy.models import PrivacySettings, ScrubStat

from .conftest import exception_event, make_envelope


def stored(project):
    return Event.objects.get(project=project)


def test_event_is_scrubbed_before_storage(send_event, project):
    event = exception_event(value="cliente ana@pattern.pe")
    event["user"] = {"id": "42", "email": "ana@pattern.pe", "ip_address": "{{auto}}"}
    event["extra"] = {"prompt": "dame los datos de Ana", "telefono": "+51 987 654 321"}
    event["breadcrumbs"] = [{"message": "login ana@pattern.pe", "category": "auth"}]
    event["tags"] = {"cliente": "ana@pattern.pe"}
    send_event(event, REMOTE_ADDR="200.48.1.2")

    row = stored(project)
    dumped = json.dumps(row.data) + row.message + row.title + json.dumps(row.tags) + row.user_key
    assert "ana@pattern.pe" not in dumped
    assert "200.48.1.2" not in dumped
    assert "987 654 321" not in dumped
    assert "Ana" not in dumped
    assert row.data["user"] == {"id": "42"}
    assert row.user_key == "id:42"
    assert row.data["extra"] == {"prompt": "[filtrado]", "telefono": "[telefono]"}
    assert row.data["breadcrumbs"][0]["message"] == "login [email]"
    assert ["cliente", "[email]"] in row.tags
    assert row.title == "ValueError: cliente [email]"


def test_ip_is_not_stored_by_default_and_can_be_kept(send_event, project):
    event = exception_event()
    event["user"] = {"id": "1", "ip_address": "{{auto}}"}
    event["request"] = {"url": "https://x.pe/", "env": {"REMOTE_ADDR": "200.48.1.2"}}
    send_event(event, REMOTE_ADDR="200.48.1.2")
    data = stored(project).data
    assert "ip_address" not in data["user"]
    assert "REMOTE_ADDR" not in (data["request"].get("env") or {})

    PrivacySettings.objects.create(project=project, scrub_ip_addresses=False)
    event = exception_event()
    event["user"] = {"id": "1", "ip_address": "{{auto}}"}
    send_event(event, REMOTE_ADDR="200.48.1.2")
    latest = Event.objects.filter(project=project).order_by("-id").first()
    assert latest.data["user"]["ip_address"] == "200.48.1.2"


def test_same_exception_with_and_without_pii_lands_in_the_same_issue(send_event, project):
    clean = exception_event(value="saldo insuficiente")
    with_pii = exception_event(value="saldo insuficiente")
    with_pii["extra"] = {"email": "ana@pattern.pe", "messages": [{"role": "user", "content": "hola"}]}
    with_pii["user"] = {"id": "7", "email": "ana@pattern.pe"}
    with_pii["exception"]["values"][0]["stacktrace"]["frames"][-1]["vars"] = {"card": "4111111111111111"}
    send_event(clean)
    send_event(with_pii)
    assert Issue.objects.filter(project=project).count() == 1
    assert Event.objects.filter(project=project).values("issue").distinct().count() == 1

    # Message events: the PII in the message is replaced, so different customers group together.
    send_event({"message": "pago rechazado para ana@pattern.pe"})
    send_event({"message": "pago rechazado para luis@pattern.pe"})
    assert Issue.objects.filter(project=project, title="pago rechazado para [email]").count() == 1


def test_legacy_store_endpoint_is_scrubbed(ingest, project):
    body = json.dumps({"message": "hola ana@pattern.pe", "extra": {"input": "x"}}).encode()
    response = ingest(body, endpoint="store")
    assert response.status_code == 200
    data = stored(project).data
    assert data["message"] == "hola [email]"
    assert data["extra"] == {"input": "[filtrado]"}


def test_counters_are_recorded_per_day_and_rule(send_event, project):
    send_event({"message": "a@pattern.pe y b@pattern.pe", "extra": {"prompt": "x"}})
    send_event({"message": "c@pattern.pe"})
    send_event({"message": "nada personal"})
    today = timezone.now().date()
    stats = dict(ScrubStat.objects.filter(project=project, date=today).values_list("rule", "count"))
    assert stats == {"email": 3, "denylist": 1}


def test_settings_change_is_applied_on_next_event(send_event, project):
    send_event({"message": "DNI 12345678"})
    assert stored(project).message == "DNI 12345678"
    config = PrivacySettings.objects.create(project=project, scrub_dni=True)
    send_event({"message": "DNI 87654321"})
    assert Event.objects.filter(project=project).order_by("-id").first().message == "DNI [dni]"
    config.scrub_dni = False
    config.custom_rules = [{"id": "abcdef01", "name": "Pedido", "pattern": r"ORD-\d+", "replacement": "[pedido]"}]
    config.save()
    send_event({"message": "ORD-99 DNI 11223344"})
    assert Event.objects.filter(project=project).order_by("-id").first().message == "[pedido] DNI 11223344"


def test_catastrophic_rule_drops_the_event_instead_of_storing_it(ingest, project, settings):
    settings.PRIVACY_SCRUB_BUDGET_MS = 200
    # Saved directly (the API would reject it): the ingest path must still fail closed.
    PrivacySettings.objects.create(
        project=project, custom_rules=[{"id": "abcdef01", "name": "mala", "pattern": r"(a|aa)+$"}]
    )
    response = ingest(make_envelope([exception_event(value="a" * 5000 + "!")]))
    assert response.status_code == 200
    assert not Event.objects.filter(project=project).exists()
    ingest(make_envelope([exception_event(value="corto")]))
    assert Event.objects.filter(project=project).count() == 1


def test_scrubbing_is_per_project(send_event, project, org, client):
    other = create_project(org, "Otro", "python")
    PrivacySettings.objects.create(project=other, scrub_emails=False)
    key = other.keys.get()
    body = make_envelope([{"message": "ana@pattern.pe"}])
    client.post(
        f"/api/{other.pk}/envelope/",
        data=body,
        content_type="application/x-sentry-envelope",
        HTTP_X_SENTRY_AUTH=f"Sentry sentry_key={key.public_key}, sentry_version=7",
    )
    send_event({"message": "ana@pattern.pe"})
    assert Event.objects.get(project=other).message == "ana@pattern.pe"
    assert stored(project).message == "[email]"


def test_registered_data_kinds():
    from warden.retention import project_data

    names = {kind.name for kind in project_data()}
    assert {"issues.events", "feedback.user_feedback", "monitors.checkins", "monitors.uptime_checks"} <= names


def _remember(customer_email, prompt):
    raise RuntimeError(f"no se pudo responder a {customer_email}")


@pytest.mark.django_db(transaction=True)
@pytest.mark.filterwarnings("ignore:The send_default_pii option is deprecated:DeprecationWarning")
def test_sentry_python_sdk_misconfigured_still_stores_no_personal_data(live_server):
    """A misconfigured SDK (send_default_pii=True, local variables on) must not leak PII into Warden."""
    org = Organization.objects.create(name="Pattern")
    project = create_project(org, "Agente", "python")
    key = project.keys.get()
    host = live_server.url.split("://", 1)[1]
    sentry_sdk.init(
        dsn=f"http://{key.public_key}@{host}/{project.pk}",
        default_integrations=False,
        auto_enabling_integrations=False,
        send_default_pii=True,
        include_local_variables=True,
        environment="e2e",
    )
    # Built at runtime so the test's own source code (sent as frame context lines) does not contain them.
    email = "@".join(["cliente.final", "tienda.pe"])
    name = " ".join(["Cliente", "Final"])
    phone = " ".join(["+51", "987", "654", "321"])
    card = " ".join(["4111"] + ["1111"] * 3)
    try:
        with sentry_sdk.isolation_scope() as scope:
            scope.set_user({"id": "store-9", "email": email, "username": name, "ip_address": "{{auto}}"})
            scope.set_tag("cliente", email)
            scope.set_extra("contacto", f"escribir a {email} o al {phone}")
            scope.set_extra("gen_ai.request.messages", [{"role": "user", "content": f"Soy {name}"}])
            sentry_sdk.add_breadcrumb(category="agent", message=f"respuesta enviada a {email}")
            message_id = sentry_sdk.capture_message(f"conversación con {email} falló")
            try:
                _remember(email, f"mi tarjeta es {card}")
            except RuntimeError as exc:
                exception_id = sentry_sdk.capture_exception(exc)
        sentry_sdk.flush(timeout=10)
    finally:
        sentry_sdk.get_client().close(timeout=10)
        sentry_sdk.init()

    events = list(Event.objects.filter(project=project))
    assert {e.event_id for e in events} == {message_id, exception_id}
    for event in events:
        dumped = json.dumps([event.data, event.tags, event.message, event.title, event.user_key], ensure_ascii=False)
        for secret in (email, phone, "987 654 321", card, "127.0.0.1"):
            assert secret not in dumped, (secret, event.event_id)
        # Free-text names cannot be detected by patterns: they are dropped from user fields and denylisted keys,
        # but a local variable holding one is only avoided client-side (include_local_variables=False).
        without_vars = json.dumps({k: v for k, v in event.data.items() if k != "exception"}, ensure_ascii=False)
        assert name not in without_vars
        assert event.data["user"] == {"id": "store-9"}

    message_event = next(e for e in events if e.event_id == message_id)
    assert message_event.message == "conversación con [email] falló"
    assert ["cliente", "[email]"] in message_event.tags
    assert message_event.data["breadcrumbs"][-1]["message"] == "respuesta enviada a [email]"
    assert message_event.data["extra"]["gen_ai.request.messages"] == "[filtrado]"
    assert "[email]" in message_event.data["extra"]["contacto"]

    exception_event_row = next(e for e in events if e.event_id == exception_id)
    frames = exception_event_row.data["exception"]["values"][-1]["stacktrace"]["frames"]
    assert frames[-1]["function"] == "_remember"
    assert frames[-1]["vars"]["customer_email"] != email
    assert ScrubStat.objects.filter(project=project, rule="email").exists()


def test_old_counters_are_cleaned(project):
    from privacy.jobs import cleanup_stats

    today = timezone.now().date()
    ScrubStat.objects.create(project=project, date=today - timedelta(days=100), rule="email", count=1)
    ScrubStat.objects.create(project=project, date=today, rule="email", count=1)
    assert cleanup_stats() == 1
