"""End-to-end: the official Sentry Python SDK (`enable_logs=True`, `sentry_sdk.logger` and the logging integration)
against a live Warden server, then read back through the web API."""

import logging

import pytest
import sentry_sdk
from rest_framework.test import APIClient
from sentry_sdk.integrations.logging import LoggingIntegration

from accounts.models import User
from logs.models import LogEntry, LogStream
from orgs.models import Membership, Organization, Role
from orgs.services import create_project


@pytest.fixture(autouse=True)
def _isolated_sentry_scope():
    with sentry_sdk.isolation_scope():
        yield


@pytest.fixture
def warden(live_server):
    org = Organization.objects.create(name="Pattern")
    project = create_project(org, "Tienda", "python")
    user = User.objects.create_user(email="owner@pattern.pe", name="Olga")
    Membership.objects.create(organization=org, user=user, role=Role.OWNER)
    key = project.keys.get()
    host = live_server.url.split("://", 1)[1]
    client = APIClient()
    client.force_login(user)
    return {"project": project, "org": org, "dsn": f"http://{key.public_key}@{host}/{project.pk}", "api": client}


def _close():
    sentry_sdk.flush(timeout=10)
    sentry_sdk.get_client().close(timeout=10)
    sentry_sdk.init()


@pytest.mark.django_db(transaction=True)
def test_python_sdk_logs_end_to_end(warden):
    sentry_sdk.init(
        dsn=warden["dsn"],
        enable_logs=True,
        traces_sample_rate=1.0,
        default_integrations=False,
        auto_enabling_integrations=False,
        integrations=[LoggingIntegration(sentry_logs_level=logging.INFO, event_level=None)],
        environment="e2e",
        release="tienda@3.1.0",
        server_name="srv-qa-1",
    )
    stdlib = logging.getLogger("tienda.pagos")
    stdlib.setLevel(logging.DEBUG)
    try:
        with sentry_sdk.start_transaction(op="task", name="cobrar") as txn:
            sentry_sdk.logger.info("Cobro iniciado para pedido {order_id}", order_id=55)
            sentry_sdk.logger.error("Tarjeta rechazada para ana@pattern.pe", attributes={"intento": 2})
            trace_id = txn.trace_id
        stdlib.warning("Reintento %s de %s", 1, 3)
        stdlib.debug("no se envía (debajo de sentry_logs_level)")
    finally:
        _close()

    rows = list(LogEntry.objects.filter(project=warden["project"]).order_by("timestamp", "id"))
    assert [r.body for r in rows] == [
        "Cobro iniciado para pedido 55",
        "Tarjeta rechazada para [email]",
        "Reintento 1 de 3",
    ]
    info, error, warning = rows
    assert (info.severity, error.severity, warning.severity) == ("info", "error", "warn")
    assert (info.environment, info.release, info.source) == ("e2e", "tienda@3.1.0", "sentry")
    assert info.trace_id == trace_id and error.trace_id == trace_id
    assert info.attributes["sentry.message.template"] == "Cobro iniciado para pedido {order_id}"
    assert info.attributes["sentry.message.parameter.order_id"] == 55
    assert error.attributes["intento"] == 2
    assert warning.attributes["logger.name"] == "tienda.pagos"
    labels = LogStream.objects.get(pk=info.stream_id).labels
    assert labels["source"] == "sentry" and labels["environment"] == "e2e" and labels["host"] == "srv-qa-1"
    assert labels["sdk"].startswith("sentry.python")

    base = f"/api/orgs/{warden['org'].slug}/projects/{warden['project'].slug}/logs"
    found = warden["api"].get(base, {"traceId": trace_id}).json()["results"]
    assert {r["body"] for r in found} == {"Cobro iniciado para pedido 55", "Tarjeta rechazada para [email]"}
    errors = warden["api"].get(base, {"query": '{source="sentry", level="error"}'}).json()["results"]
    assert [r["body"] for r in errors] == ["Tarjeta rechazada para [email]"]
