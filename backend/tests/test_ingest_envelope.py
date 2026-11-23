import gzip
import json
import zlib

import brotli
import pytest

from ingest.envelope import parse_envelope
from ingest.errors import BadRequest, PayloadTooLarge
from issues.models import Event, Issue

from .conftest import exception_event, make_envelope

MB = 1024 * 1024


# --- parser unit tests ------------------------------------------------------------------------


def test_parse_with_length_allows_newlines_in_payload():
    payload = b'{"message": "line1\\nline2"}\n\n{"x": 1}'  # raw newlines inside the declared length
    body = b'{"event_id": "a"}\n' + json.dumps({"type": "attachment", "length": len(payload)}).encode()
    body += b"\n" + payload + b"\n" + b'{"type": "event"}\n{"message": "hi"}\n'
    envelope = parse_envelope(body, MB)
    assert envelope.headers == {"event_id": "a"}
    assert [i.type for i in envelope.items] == ["attachment", "event"]
    assert envelope.items[0].payload == payload
    assert json.loads(envelope.items[1].payload) == {"message": "hi"}


def test_parse_without_length_and_without_trailing_newline():
    body = b'{}\n{"type":"event"}\n{"message":"a"}\n{"type":"session"}\n{"sid":"x"}'
    envelope = parse_envelope(body, MB)
    assert [i.type for i in envelope.items] == ["event", "session"]
    assert envelope.items[1].payload == b'{"sid":"x"}'


def test_parse_header_only_envelope():
    envelope = parse_envelope(b'{"dsn": "https://k@h/1"}', MB)
    assert envelope.items == []


@pytest.mark.parametrize(
    "body",
    [b"", b"not json\n", b"[1,2]\n", b'{}\n{"type": "event", "length": 50}\n{"short": 1}', b"{}\nnot-json\n{}"],
)
def test_parse_malformed(body):
    with pytest.raises(BadRequest):
        parse_envelope(body, MB)


def test_parse_event_item_too_large():
    payload = b'{"message": "' + b"x" * 2000 + b'"}'
    body = make_envelope(extra_items=[({"type": "event"}, payload)])
    with pytest.raises(PayloadTooLarge):
        parse_envelope(body, 1000)
    # Other item types are not subject to the per-event limit.
    body = make_envelope(extra_items=[({"type": "attachment"}, payload)])
    assert len(parse_envelope(body, 1000).items) == 1


# --- endpoint tests ---------------------------------------------------------------------------


def test_envelope_with_length_creates_issue_and_event(ingest, project):
    event = exception_event()
    response = ingest(make_envelope([event], header={"event_id": event["event_id"]}))
    assert response.status_code == 200
    assert response.json() == {"id": event["event_id"]}
    assert response["Access-Control-Allow-Origin"] == "*"
    stored = Event.objects.get(project=project)
    assert stored.event_id == event["event_id"]
    assert stored.issue.title == "ValueError: boom"
    assert stored.data["exception"]["values"][0]["stacktrace"]["frames"][-1]["function"] == "helper"


def test_envelope_without_length(ingest, project):
    response = ingest(make_envelope([exception_event()], use_length=False))
    assert response.status_code == 200
    assert Event.objects.filter(project=project).count() == 1


def test_envelope_multiple_items_and_ignored_types(ingest, project):
    first, second = exception_event(value="one"), exception_event(exc_type="KeyError", value="two")
    body = make_envelope(
        [first, second],
        header={"event_id": first["event_id"]},
        extra_items=[
            ({"type": "transaction"}, b'{"type":"transaction","spans":[]}'),
            ({"type": "session"}, b'{"sid":"abc","status":"ok"}'),
            ({"type": "client_report"}, b'{"discarded_events":[]}'),
            ({"type": "attachment", "filename": "a.txt"}, b"\x00\x01binary\ndata"),
            ({"type": "replay_recording"}, b"\xff\xfe"),
            ({"type": "statsd"}, b"foo:1|c"),
            ({"type": "check_in"}, b'{"status":"ok"}'),
            ({"type": "brand_new_type"}, b"whatever"),
        ],
    )
    response = ingest(body)
    assert response.status_code == 200
    assert response.json()["id"] == first["event_id"]
    assert Event.objects.filter(project=project).count() == 2
    assert Issue.objects.filter(project=project).count() == 2


def test_envelope_with_only_ignored_items_returns_id(ingest, project):
    body = make_envelope(header={"event_id": "0" * 31 + "1"}, extra_items=[({"type": "session"}, b"{}")])
    response = ingest(body)
    assert response.status_code == 200
    assert response.json()["id"] == "0" * 31 + "1"
    assert not Event.objects.exists()


def test_event_id_generated_when_missing(ingest, project):
    event = exception_event()
    del event["event_id"]
    response = ingest(make_envelope([event]))
    event_id = response.json()["id"]
    assert len(event_id) == 32
    assert Event.objects.get(project=project).event_id == event_id


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "deflate-raw", "br"])
def test_compressed_bodies(ingest, project, encoding):
    body = make_envelope([exception_event()])
    if encoding == "gzip":
        data = gzip.compress(body)
    elif encoding == "deflate":
        data = zlib.compress(body)
    elif encoding == "deflate-raw":
        compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        data = compressor.compress(body) + compressor.flush()
        encoding = "deflate"
    else:
        data = brotli.compress(body)
    response = ingest(data, encoding=encoding)
    assert response.status_code == 200, response.content
    assert Event.objects.filter(project=project).count() == 1


def test_unsupported_encoding(ingest):
    response = ingest(b"xx", encoding="compress")
    assert response.status_code == 415


def test_corrupt_gzip_is_400(ingest):
    response = ingest(b"\x1f\x8b\x08\x00garbage", encoding="gzip")
    assert response.status_code == 400


def test_malformed_envelope_is_400(ingest):
    response = ingest(b"{not json}\n")
    assert response.status_code == 400
    assert "detail" in response.json()


def test_malformed_event_payload_is_400(ingest):
    body = make_envelope(extra_items=[({"type": "event"}, b"{broken")])
    assert ingest(body).status_code == 400


def test_oversized_body_rejected_before_reading(ingest, settings):
    settings.WARDEN_MAX_BODY_SIZE = 1000
    response = ingest(b"x" * 2000)
    assert response.status_code == 413


def test_oversized_event_item(ingest, settings):
    settings.WARDEN_MAX_EVENT_SIZE = 500
    response = ingest(make_envelope([exception_event(value="x" * 1000)]))
    assert response.status_code == 413


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "br"])
def test_decompression_bomb_is_rejected(ingest, settings, encoding):
    settings.WARDEN_MAX_DECOMPRESSED_SIZE = 1 * MB
    bomb_plain = b"{}\n" + b" " * (50 * MB)
    if encoding == "gzip":
        bomb = gzip.compress(bomb_plain, compresslevel=9)
    elif encoding == "deflate":
        bomb = zlib.compress(bomb_plain, 9)
    else:
        bomb = brotli.compress(bomb_plain)
    assert len(bomb) < 200 * 1024
    response = ingest(bomb, encoding=encoding)
    assert response.status_code == 413
    assert not Event.objects.exists()


def test_get_not_allowed(client, project):
    response = client.get(f"/api/{project.pk}/envelope/")
    assert response.status_code == 405
    assert response["Access-Control-Allow-Origin"] == "*"


def test_store_endpoint(ingest, project):
    event = exception_event()
    response = ingest(json.dumps(event).encode(), endpoint="store")
    assert response.status_code == 200
    assert response.json() == {"id": event["event_id"]}
    assert Event.objects.filter(project=project, event_id=event["event_id"]).exists()


def test_store_endpoint_legacy_base64_zlib(ingest, project):
    import base64

    event = exception_event()
    body = base64.b64encode(zlib.compress(json.dumps(event).encode()))
    response = ingest(body, endpoint="store")
    assert response.status_code == 200
    assert Event.objects.filter(project=project).count() == 1


def test_store_endpoint_too_large(ingest, settings):
    settings.WARDEN_MAX_EVENT_SIZE = 200
    response = ingest(json.dumps(exception_event(value="y" * 500)).encode(), endpoint="store")
    assert response.status_code == 413


def test_route_without_trailing_slash(client, project, project_key):
    response = client.post(
        f"/api/{project.pk}/envelope?sentry_key={project_key.public_key}",
        data=make_envelope([exception_event()]),
        content_type="text/plain;charset=UTF-8",
    )
    assert response.status_code == 200


# --- chunked bodies (no Content-Length) --------------------------------------------------------


def _chunked_request(rf, body: bytes):
    import io

    request = rf.post("/api/1/envelope/", data=b"", content_type="application/x-sentry-envelope")
    request.META.pop("CONTENT_LENGTH", None)
    request.META["HTTP_TRANSFER_ENCODING"] = "chunked"
    request.META["wsgi.input"] = io.BytesIO(body)  # the WSGI server has already de-chunked it
    return request


def test_chunked_body_is_read_from_wsgi_input(rf):
    from ingest.body import read_body

    body = make_envelope([exception_event()])
    assert read_body(_chunked_request(rf, body), MB) == body


def test_chunked_body_over_the_limit_is_rejected(rf):
    from ingest.body import read_body

    with pytest.raises(PayloadTooLarge):
        read_body(_chunked_request(rf, b"x" * (MB + 1)), MB)
