"""Logs feature: ingestion through Sentry envelopes, the Loki push API (JSON, gzip, protobuf+snappy) and OTLP."""

import base64
import gzip
import json
import time
from datetime import timedelta

import pytest
from django.utils import timezone

from ingest import hooks
from logs import protobuf
from logs.models import LogDailyStat, LogEntry, LogSettings, LogStream
from orgs.models import ProjectKey
from orgs.services import create_project
from privacy.models import PrivacySettings

from .conftest import make_envelope

# --- helpers (logs feature) -------------------------------------------------------------------------------


def ns(offset_seconds: float = 0) -> str:
    return str(int((time.time() + offset_seconds) * 1e9))


def basic(project, key) -> str:
    return "Basic " + base64.b64encode(f"{project.pk}:{key.public_key}".encode()).decode()


@pytest.fixture
def push(client, project, project_key):
    """POST to /loki/api/v1/push with Basic auth (project id + public key) by default."""

    def _post(body, *, content_type="application/json", auth=True, encoding=None, path="/loki/api/v1/push", **headers):
        extra = dict(headers)
        if auth is True:
            extra["HTTP_AUTHORIZATION"] = basic(project, project_key)
        elif auth:
            extra["HTTP_AUTHORIZATION"] = auth
        if encoding:
            extra["HTTP_CONTENT_ENCODING"] = encoding
        if not isinstance(body, (bytes, str)):
            body = json.dumps(body)
        return client.post(path, data=body, content_type=content_type, **extra)

    return _post


def loki_body(lines, labels=None, metadata=None):
    values = [[ns(), line] + ([metadata] if metadata else []) for line in lines]
    return {"streams": [{"stream": labels or {"app": "api", "env": "qa"}, "values": values}]}


def sentry_log_item(logs):
    payload = json.dumps({"items": logs}).encode()
    return ({"type": "log", "item_count": len(logs), "content_type": "application/vnd.sentry.items.log+json"}, payload)


def stat(project):
    return LogDailyStat.objects.filter(project=project).first()


# --- Loki push --------------------------------------------------------------------------------------------


def test_loki_json_push_stores_lines_and_stream(push, project):
    response = push(loki_body(["GET /health 200", 'level=error msg="boom" trace_id=0123456789abcdef0123456789abcdef']))
    assert response.status_code == 204, response.content
    stream = LogStream.objects.get(project=project)
    assert stream.labels == {"app": "api", "env": "qa"}
    rows = list(LogEntry.objects.filter(project=project).order_by("id"))
    assert [r.body for r in rows][0] == "GET /health 200"
    assert rows[0].severity == "unknown"
    assert rows[1].severity == "error"
    assert rows[1].severity_number == 17
    assert rows[1].trace_id == "0123456789abcdef0123456789abcdef"
    assert rows[1].environment == "qa"
    assert rows[1].source == "loki"
    assert stat(project).accepted_lines == 2


def test_loki_structured_metadata_and_level_label(push, project):
    body = loki_body(
        ["hola"], labels={"app": "web", "level": "warning"}, metadata={"user_id": "7", "traceID": "a" * 32}
    )
    assert push(body).status_code == 204
    row = LogEntry.objects.get(project=project)
    assert row.severity == "warn"
    assert row.attributes == {"user_id": "7", "traceID": "a" * 32}
    assert row.trace_id == "a" * 32


def test_loki_gzip_json_push(push, project):
    raw = json.dumps(loki_body(["comprimido"])).encode()
    assert push(gzip.compress(raw), encoding="gzip").status_code == 204
    assert LogEntry.objects.get(project=project).body == "comprimido"


def test_loki_protobuf_snappy_push(push, project):
    ts = int(time.time() * 1e9)
    proto = protobuf.encode_push_request(
        [
            (
                '{app="worker", env="qa", job="docker"}',
                [(ts, "INFO procesando lote 1", {}), (ts + 1, "ERROR fallo", {"pod": "w-1"})],
            ),
            ('{app="api"}', [(ts + 2, 'msg="con \\"comillas\\""', {})]),
        ]
    )
    body = protobuf.snappy_compress(proto)
    response = push(body, content_type="application/x-protobuf")
    assert response.status_code == 204, response.content
    streams = {json.dumps(s.labels, sort_keys=True) for s in LogStream.objects.filter(project=project)}
    assert streams == {'{"app": "worker", "env": "qa", "job": "docker"}', '{"app": "api"}'}
    rows = list(LogEntry.objects.filter(project=project).order_by("timestamp"))
    assert [r.body for r in rows] == ["INFO procesando lote 1", "ERROR fallo", 'msg="con \\"comillas\\""']
    assert [r.severity for r in rows[:2]] == ["info", "error"]
    assert rows[1].attributes == {"pod": "w-1"}
    assert abs((rows[0].timestamp.timestamp() * 1e9) - ts) < 2000


def test_label_string_parser_handles_escapes():
    from logs.normalize import parse_label_string

    assert parse_label_string('{a="x", b="say \\"hi\\"", c="back\\\\slash"}') == {
        "a": "x",
        "b": 'say "hi"',
        "c": "back\\slash",
    }
    assert parse_label_string("{}") == {}


def test_protobuf_with_invalid_snappy_is_400(push):
    response = push(b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff", content_type="application/x-protobuf")
    assert response.status_code in (400, 413)


def test_loki_malformed_json_is_400(push):
    assert push(b"{nope").status_code == 400
    assert push({"foo": 1}).status_code == 400


# --- auth -------------------------------------------------------------------------------------------------


def test_push_auth_variants(push, project, project_key):
    body = loki_body(["x"])
    assert push(body, auth=f"Bearer {project_key.public_key}").status_code == 204
    assert push(body, auth=False, HTTP_X_WARDEN_KEY=project_key.public_key).status_code == 204
    assert LogEntry.objects.filter(project=project).count() == 2


def test_push_auth_failures(push, project, project_key, org):
    body = loki_body(["x"])
    missing = push(body, auth=False)
    assert missing.status_code == 401
    assert missing["WWW-Authenticate"].startswith("Basic")
    assert "detail" in missing.json()
    assert push(body, auth="Bearer " + "0" * 32).status_code == 401
    other = create_project(org, "Otro", "python")
    wrong_project = "Basic " + base64.b64encode(f"{other.pk}:{project_key.public_key}".encode()).decode()
    assert push(body, auth=wrong_project).status_code == 401
    unknown_project = "Basic " + base64.b64encode(f"999999:{project_key.public_key}".encode()).decode()
    assert push(body, auth=unknown_project).status_code == 401
    assert push(body, auth="Basic !!!").status_code == 401
    ProjectKey.objects.filter(pk=project_key.pk).update(active=False)
    assert push(body).status_code == 401
    assert LogEntry.objects.count() == 0


def test_push_scope_org_id_must_match(push, project):
    assert push(loki_body(["x"]), HTTP_X_SCOPE_ORGID="424242").status_code == 401
    assert push(loki_body(["x"]), HTTP_X_SCOPE_ORGID=str(project.pk)).status_code == 204


def test_get_is_not_allowed(client):
    assert client.get("/loki/api/v1/push").status_code == 405
    assert client.get("/loki/ready").status_code == 200


# --- privacy ----------------------------------------------------------------------------------------------


def test_scrubbers_apply_to_body_attributes_and_labels(push, project):
    body = loki_body(
        ["login de ana@pattern.pe desde 200.48.1.2 tarjeta 4111 1111 1111 1111"],
        labels={"app": "api", "owner": "ana@pattern.pe"},
        metadata={"email": "ana@pattern.pe", "prompt": "mis datos"},
    )
    assert push(body).status_code == 204
    row = LogEntry.objects.get(project=project)
    assert row.body == "login de [email] desde [ip] tarjeta [tarjeta]"
    assert row.attributes == {"email": "[email]", "prompt": "[filtrado]"}
    stream = LogStream.objects.get(project=project)
    assert stream.labels == {"app": "api", "owner": "[email]"}
    dumped = json.dumps([row.body, row.attributes, stream.labels])
    assert "ana@pattern.pe" not in dumped and "200.48.1.2" not in dumped
    assert stat(project).scrubbed_lines == 1


def test_numbers_in_attributes_are_kept(push, project, ingest):
    log = {
        "timestamp": time.time(),
        "level": "info",
        "body": "ok",
        "attributes": {"thread.id": {"value": 4111111111111111, "type": "integer"}},
    }
    assert ingest(make_envelope(extra_items=[sentry_log_item([log])])).status_code == 200
    assert LogEntry.objects.get(project=project).attributes["thread.id"] == 4111111111111111


def test_scrubber_failure_drops_lines(push, project):
    def broken(ctx, kind, payload):
        if kind == "log":
            raise RuntimeError("boom")

    hooks.register_payload_scrubber(broken)
    try:
        assert push(loki_body(["secreto ana@pattern.pe"])).status_code == 204
    finally:
        hooks._payload_scrubbers.remove(broken)
    assert LogEntry.objects.count() == 0
    assert stat(project).dropped_scrub == 1


def test_scrubbing_can_be_disabled_per_project(push, project):
    PrivacySettings.objects.create(project=project, scrub_emails=False)
    assert push(loki_body(["mail ana@pattern.pe"])).status_code == 204
    assert LogEntry.objects.get(project=project).body == "mail ana@pattern.pe"


# --- limits -----------------------------------------------------------------------------------------------


def test_stream_cardinality_limit(push, project):
    LogSettings.objects.create(project=project, max_streams=2)
    body = {"streams": [{"stream": {"app": "api", "req": str(i)}, "values": [[ns(), f"l{i}"]]} for i in range(4)]}
    response = push(body)
    assert response.status_code == 204
    assert response["X-Warden-Rejected-Lines"] == "2"
    assert LogStream.objects.filter(project=project).count() == 2
    assert LogEntry.objects.filter(project=project).count() == 2
    assert stat(project).dropped_cardinality == 2


def test_invalid_labels_are_rejected(push, project, settings):
    settings.WARDEN_LOG_MAX_LABELS = 3
    settings.WARDEN_LOG_MAX_LABEL_VALUE_LENGTH = 10
    body = {
        "streams": [
            {"stream": {"a": "1", "b": "2", "c": "3", "d": "4"}, "values": [[ns(), "muchas etiquetas"]]},
            {"stream": {"bad-name": "x"}, "values": [[ns(), "nombre inválido"]]},
            {"stream": {"app": "x" * 11}, "values": [[ns(), "valor largo"]]},
            {"stream": {"app": "ok"}, "values": [[ns(), "bien"]]},
        ]
    }
    assert push(body).status_code == 204
    assert list(LogEntry.objects.values_list("body", flat=True)) == ["bien"]
    assert stat(project).dropped_cardinality == 3


def test_daily_quota(push, project):
    LogSettings.objects.create(project=project, daily_quota_mb=1)
    line = "x" * 15_000
    assert push(loki_body([line] * 80)).status_code == 204
    assert LogEntry.objects.count() == 69
    assert stat(project).dropped_quota == 11
    assert 69 * 15_000 <= stat(project).accepted_bytes <= 1024 * 1024
    assert push(loki_body([line])).status_code == 204
    assert stat(project).dropped_quota == 12


def test_rate_limit_returns_429(push, project):
    LogSettings.objects.create(project=project, rate_limit_per_minute=3)
    assert push(loki_body(["a", "b"])).status_code == 204
    response = push(loki_body(["c", "d"]))
    assert response.status_code == 429
    assert int(response["Retry-After"]) >= 1
    assert "log_item" in response["X-Sentry-Rate-Limits"]
    assert LogEntry.objects.count() == 2
    assert stat(project).dropped_rate == 2


def test_long_lines_are_truncated(push, project, settings):
    settings.WARDEN_LOG_MAX_LINE_BYTES = 1000
    assert push(loki_body(["ñ" * 2000])).status_code == 204
    row = LogEntry.objects.get()
    assert row.truncated is True
    assert len(row.body.encode()) <= 1000


def test_old_lines_dropped_and_future_clamped(push, project):
    old = str(int((time.time() - 40 * 86400) * 1e9))
    future = str(int((time.time() + 86400) * 1e9))
    body = {"streams": [{"stream": {"app": "x"}, "values": [[old, "viejo"], [future, "futuro"]]}]}
    assert push(body).status_code == 204
    row = LogEntry.objects.get()
    assert row.body == "futuro"
    assert row.timestamp <= timezone.now()
    assert stat(project).dropped_invalid == 1


def test_too_many_lines_is_413(push, settings):
    settings.WARDEN_LOG_MAX_LINES_PER_REQUEST = 3
    assert push(loki_body(["1", "2", "3", "4"])).status_code == 413


# --- Sentry envelopes -------------------------------------------------------------------------------------


def test_sentry_envelope_log_items(ingest, project):
    now = time.time()
    logs = [
        {
            "timestamp": now,
            "trace_id": "b" * 32,
            "span_id": "c" * 16,
            "level": "warn",
            "body": "Pago rechazado para pedido 55",
            "attributes": {
                "sentry.environment": {"value": "qa", "type": "string"},
                "sentry.release": {"value": "tienda@1.2.0", "type": "string"},
                "sentry.sdk.name": {"value": "sentry.python", "type": "string"},
                "sentry.severity_number": {"value": 13, "type": "integer"},
                "order.id": {"value": 55, "type": "integer"},
                "amount": {"value": 12.5, "type": "double"},
                "retry": {"value": True, "type": "boolean"},
                "customer": {"value": "ana@pattern.pe", "type": "string"},
            },
        },
        {"timestamp": now, "level": "error", "body": "otro", "attributes": {}},
    ]
    response = ingest(make_envelope(extra_items=[sentry_log_item(logs)]))
    assert response.status_code == 200, response.content
    rows = list(LogEntry.objects.filter(project=project).order_by("id"))
    assert len(rows) == 2
    first = rows[0]
    assert (first.severity, first.severity_number) == ("warn", 13)
    assert (first.trace_id, first.span_id) == ("b" * 32, "c" * 16)
    assert (first.environment, first.release, first.source) == ("qa", "tienda@1.2.0", "sentry")
    assert first.attributes["order.id"] == 55
    assert first.attributes["amount"] == 12.5
    assert first.attributes["retry"] is True
    assert first.attributes["customer"] == "[email]"
    assert "sentry.environment" not in first.attributes
    stream = LogStream.objects.get(pk=first.stream_id)
    assert stream.labels == {"source": "sentry", "environment": "qa", "sdk": "sentry.python"}
    assert rows[1].environment == "production"
    assert LogStream.objects.get(pk=rows[1].stream_id).labels == {"source": "sentry", "environment": "production"}


def test_sentry_log_rate_limit_is_429_for_log_category(ingest, project):
    LogSettings.objects.create(project=project, rate_limit_per_minute=1)
    logs = [{"timestamp": time.time(), "level": "info", "body": str(i), "attributes": {}} for i in range(2)]
    response = ingest(make_envelope(extra_items=[sentry_log_item(logs)]))
    assert response.status_code == 429
    assert response["X-Sentry-Rate-Limits"].split(":")[1] == "log_item;log_byte"


def test_malformed_sentry_log_item_is_ignored(ingest, project):
    response = ingest(make_envelope(extra_items=[({"type": "log"}, b"{not json")]))
    assert response.status_code == 200
    assert LogEntry.objects.count() == 0


# --- OTLP -------------------------------------------------------------------------------------------------


def otlp_json(body="hola desde otel", **record):
    return {
        "resourceLogs": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "checkout"}},
                        {"key": "deployment.environment", "value": {"stringValue": "qa"}},
                        {"key": "service.version", "value": {"stringValue": "1.0.0"}},
                        {"key": "process.pid", "value": {"intValue": "42"}},
                    ]
                },
                "scopeLogs": [
                    {
                        "scope": {"name": "app.logger"},
                        "logRecords": [
                            {
                                "timeUnixNano": ns(),
                                "severityNumber": 17,
                                "severityText": "ERROR",
                                "body": {"stringValue": body},
                                "attributes": [{"key": "http.status", "value": {"intValue": "500"}}],
                                "traceId": "d" * 32,
                                "spanId": "e" * 16,
                                **record,
                            }
                        ],
                    }
                ],
            }
        ]
    }


def test_otlp_json_logs(push, project):
    response = push(otlp_json(), path="/otlp/v1/logs")
    assert response.status_code == 200, response.content
    row = LogEntry.objects.get(project=project)
    assert (row.body, row.severity, row.trace_id, row.span_id) == ("hola desde otel", "error", "d" * 32, "e" * 16)
    assert (row.environment, row.release, row.source) == ("qa", "1.0.0", "otlp")
    assert row.attributes["http.status"] == 500
    assert row.attributes["resource.process.pid"] == 42
    assert LogStream.objects.get().labels == {"source": "otlp", "service_name": "checkout", "environment": "qa"}


def test_otlp_protobuf_logs(push, project):
    body = protobuf.encode_otlp_logs(
        {"service.name": "billing", "host.name": "srv-1"},
        [
            {
                "time_unix_nano": int(time.time() * 1e9),
                "severity_number": 9,
                "severity_text": "INFO",
                "body": "factura emitida",
                "attributes": {"count": 3, "ok": True, "ratio": 0.5, "tags": ["a", "b"]},
                "trace_id": "f" * 32,
                "span_id": "1" * 16,
            }
        ],
    )
    response = push(body, path="/otlp/v1/logs", content_type="application/x-protobuf")
    assert response.status_code == 200, response.content
    row = LogEntry.objects.get(project=project)
    assert (row.body, row.severity, row.trace_id) == ("factura emitida", "info", "f" * 32)
    assert row.attributes["count"] == 3 and row.attributes["ok"] is True and row.attributes["ratio"] == 0.5
    assert row.attributes["tags"] == ["a", "b"]
    assert LogStream.objects.get().labels == {"source": "otlp", "service_name": "billing", "host": "srv-1"}


def test_sentry_style_otlp_endpoint(client, project, project_key):
    response = client.post(
        f"/api/{project.pk}/integration/otlp/v1/logs",
        data=json.dumps(otlp_json()),
        content_type="application/json",
        HTTP_X_SENTRY_AUTH=f"Sentry sentry_key={project_key.public_key}",
    )
    assert response.status_code == 200, response.content
    assert LogEntry.objects.filter(project=project).count() == 1


def test_stream_first_last_seen_are_updated(push, project):
    early = str(int((time.time() - 3600) * 1e9))
    assert push({"streams": [{"stream": {"app": "x"}, "values": [[ns(), "now"]]}]}).status_code == 204
    stream = LogStream.objects.get()
    last = stream.last_seen
    assert push({"streams": [{"stream": {"app": "x"}, "values": [[early, "antes"]]}]}).status_code == 204
    stream.refresh_from_db()
    assert stream.first_seen < last - timedelta(minutes=50)
    assert stream.last_seen == last
