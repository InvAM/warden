"""Session replays: ingestion of real browser-SDK envelopes (tests/fixtures/replays, @sentry/browser 11.7)."""

import json
import zlib
from pathlib import Path

import pytest

from ingest import hooks
from issues.models import Event
from replays.models import Replay, ReplayDropStat, ReplaySegment, ReplaySettings
from tests.conftest import make_envelope

FIXTURES = Path(__file__).parent / "fixtures" / "replays"
PLAIN_ID = "a5e2c50201c14b5ca63c3d7fb43ce04f"
PLAIN_ERROR = "b40914978d174c49a7cee28e4902b142"
COMPRESSED_ID = "276bf2ca1953458abad47bebd8a00878"
BUFFER_ID = "366f4f3fbe424ff8b60d53f6fa6a1545"
BUFFER_ERROR = "67a70d57a13b4015b0d3d77b64b8b690"


def fixture(kind: str) -> list[bytes]:
    return [p.read_bytes() for p in sorted((FIXTURES / kind).glob("*.envelope"))]


def parse(body: bytes) -> tuple[dict, list[tuple[dict, bytes]]]:
    """Split an envelope into (header, [(item_header, payload)])."""
    end = body.index(b"\n")
    header, pos, items = json.loads(body[:end]), end + 1, []
    while pos < len(body):
        line_end = body.index(b"\n", pos)
        item = json.loads(body[pos:line_end])
        pos = line_end + 1
        if "length" in item:
            payload = body[pos : pos + item["length"]]
            pos += item["length"] + 1
        else:
            nxt = body.find(b"\n", pos)
            nxt = len(body) if nxt < 0 else nxt
            payload, pos = body[pos:nxt], nxt + 1
        items.append((item, payload))
    return header, items


def recording(body: bytes) -> tuple[dict, list]:
    """(recording header, rrweb events) of a replay envelope."""
    _, items = parse(body)
    payload = next(p for h, p in items if h["type"] == "replay_recording")
    head, _, data = payload.partition(b"\n")
    if data[:1] != b"[":
        data = zlib.decompress(data)
    return json.loads(head), json.loads(data)


def rebuild(body: bytes, *, events=None, replay_event=None, compress=False) -> bytes:
    """The same envelope with a replaced recording and/or replay_event."""
    header, items = parse(body)
    out = []
    for item, payload in items:
        if item["type"] == "replay_event" and replay_event is not None:
            payload = json.dumps(replay_event).encode()
        if item["type"] == "replay_recording" and events is not None:
            head = payload.partition(b"\n")[0]
            data = json.dumps(events).encode()
            payload = head + b"\n" + (zlib.compress(data) if compress else data)
        out.append(({k: v for k, v in item.items() if k != "length"}, payload))
    return make_envelope(header=header, extra_items=out)


def replay_event(body: bytes) -> dict:
    _, items = parse(body)
    return json.loads(next(p for h, p in items if h["type"] == "replay_event"))


@pytest.fixture
def replays_on(project):
    return ReplaySettings.objects.create(project=project, enabled=True)


@pytest.fixture
def post(ingest):
    def _post(*bodies):
        for body in bodies:
            response = ingest(body)
            assert response.status_code == 200, response.content

    return _post


def drops(project) -> dict:
    return dict(ReplayDropStat.objects.filter(project=project).values_list("reason", "count"))


# --- privacy: off by default ------------------------------------------------------------------


def test_replays_are_dropped_and_counted_by_default(project, post):
    post(*fixture("plain"))
    assert not Replay.objects.exists()
    assert not ReplaySegment.objects.exists()
    assert drops(project) == {"disabled": 4}
    # The error event of the same session is still ingested, linked by id only.
    event = Event.objects.get(event_id=PLAIN_ERROR)
    assert event.data["contexts"]["replay"]["replay_id"] == PLAIN_ID


def test_disabled_setting_row_also_drops(project, post):
    ReplaySettings.objects.create(project=project, enabled=False)
    post(fixture("compressed")[0])
    assert not Replay.objects.exists()
    assert drops(project) == {"disabled": 1}


# --- the three SDK modes ----------------------------------------------------------------------


@pytest.mark.parametrize("kind,replay_id", [("plain", PLAIN_ID), ("compressed", COMPRESSED_ID)])
def test_session_replay_multi_segment(project, replays_on, post, kind, replay_id):
    bodies = fixture(kind)
    post(*bodies)
    replay = Replay.objects.get(project=project, replay_id=replay_id)
    assert replay.replay_type == "session"
    assert replay.segment_count == 4
    assert list(replay.segments.order_by("segment_id").values_list("segment_id", flat=True)) == [0, 1, 2, 3]
    assert replay.environment == "qa"
    assert replay.release == "tienda@1.4.0"
    assert replay.platform == "javascript"
    # The privacy defaults also scrub IP addresses inside URLs.
    assert replay.url.startswith("http://[ip]:8108/tienda/")
    assert (replay.browser_name, replay.os_name) == ("Chrome", "Windows")
    assert replay.sdk_name == "sentry.javascript.browser"
    assert replay.error_count == 1
    assert 27 < replay.duration_ms / 1000 < 30
    assert replay.masking == {"maskAllText": True, "maskAllInputs": True, "blockAllMedia": True}
    assert drops(project) == {}

    # Every segment is stored zlib-compressed and decodes to the events the SDK sent.
    sent = [recording(b)[1] for b in bodies if b"replay_recording" in b]
    for segment, events in zip(replay.segments.order_by("segment_id"), sent, strict=True):
        stored = json.loads(zlib.decompress(bytes(segment.data)))
        assert len(stored) == len(events)
        assert [e for e in stored if e["type"] in (2, 3)] == [e for e in events if e["type"] in (2, 3)]
        assert segment.size_bytes == len(segment.data) < segment.raw_size_bytes
    assert replay.size_bytes == sum(s.size_bytes for s in replay.segments.all())


def test_compressed_segments_are_stored_as_sent(project, replays_on, post):
    bodies = fixture("compressed")
    post(*bodies)
    _, items = parse(bodies[-1])  # segment 3: web vitals only, nothing to scrub
    sdk_stream = next(p for h, p in items if h["type"] == "replay_recording").partition(b"\n")[2]
    assert bytes(ReplaySegment.objects.get(segment_id=3).data) == sdk_stream  # the SDK's zlib stream, as is
    # Segment 0 has IP addresses in its URLs: scrubbed by the privacy defaults and recompressed.
    seg0 = json.loads(zlib.decompress(bytes(ReplaySegment.objects.get(segment_id=0).data)))
    meta = next(e for e in seg0 if e["type"] == 4)
    assert meta["data"]["href"].startswith("http://[ip]:8108/")


def test_buffer_mode_replay_linked_to_error(project, replays_on, post):
    error, *segments = fixture("buffer")
    post(error, *segments)
    replay = Replay.objects.get(replay_id=BUFFER_ID)
    assert replay.replay_type == "buffer"
    assert replay.segment_count == 3
    assert replay.error_ids == [BUFFER_ERROR]
    event = Event.objects.get(event_id=BUFFER_ERROR)
    # Buffer-mode errors only carry the `replayId` tag; Warden exposes it as contexts.replay like Sentry.
    assert event.data["contexts"]["replay"] == {"type": "replay", "replay_id": BUFFER_ID}


def test_error_after_its_segment_is_linked(project, replays_on, post, send_event, django_capture_on_commit_callbacks):
    post(*fixture("plain"))
    replay = Replay.objects.get(replay_id=PLAIN_ID)
    assert replay.error_ids == [PLAIN_ERROR]
    with django_capture_on_commit_callbacks(execute=True):
        later = send_event({"message": "otro error", "contexts": {"replay": {"replay_id": PLAIN_ID}}})
    replay.refresh_from_db()
    assert replay.error_ids == [PLAIN_ERROR, later]
    assert replay.error_count == 2


def test_duplicate_segment_is_ignored(project, replays_on, post):
    first = fixture("plain")[0]
    post(first, first)
    replay = Replay.objects.get()
    assert replay.segment_count == 1
    assert ReplaySegment.objects.count() == 1


# --- privacy: scrubbing ------------------------------------------------------------------------


def test_replay_event_is_scrubbed(project, replays_on, post):
    post(fixture("plain")[0])
    replay = Replay.objects.get()
    # user.email/username are dropped by the privacy defaults; only the opaque id is kept.
    assert replay.user == {"id": "u-42"}
    assert "ana@pattern.pe" not in json.dumps(replay.urls)


def test_recording_custom_events_are_scrubbed(project, replays_on, post):
    body = fixture("plain")[0]
    _, events = recording(body)
    events.append(
        {
            "type": 5,
            "timestamp": 1792122357500,
            "data": {
                "tag": "breadcrumb",
                "payload": {
                    "timestamp": 1792122357.5,
                    "type": "default",
                    "category": "console",
                    "level": "log",
                    "message": "cliente ana@pattern.pe tarjeta 4111 1111 1111 1111",
                    "data": {"arguments": ["cliente ana@pattern.pe"], "logger": "console"},
                },
            },
        }
    )
    post(rebuild(body, events=events))
    segment = ReplaySegment.objects.get()
    stored = zlib.decompress(bytes(segment.data)).decode()
    assert "ana@pattern.pe" not in stored
    assert "4111 1111 1111 1111" not in stored
    assert "[email]" in stored and "[tarjeta]" in stored
    console = [i for i in segment.timeline if i["kind"] == "console"]
    assert console[-1]["message"] == "cliente [email] tarjeta [tarjeta]"
    # The DOM snapshot itself is untouched (masked by the SDK).
    assert json.loads(stored)[2] == events[2]


def test_scrub_failure_drops_the_segment(project, replays_on, post, monkeypatch):
    def failing(ctx, kind, payload):
        if kind == "replay_event":
            raise RuntimeError("boom")

    monkeypatch.setattr(hooks, "_payload_scrubbers", [*hooks._payload_scrubbers, failing])
    post(fixture("plain")[0])
    assert not Replay.objects.exists()
    assert drops(project) == {"scrub_failed": 1}


def test_recording_scrub_failure_drops_the_segment(project, replays_on, post, monkeypatch):
    def failing(ctx, kind, payload):
        if kind == "replay_recording":
            raise RuntimeError("boom")

    monkeypatch.setattr(hooks, "_payload_scrubbers", [*hooks._payload_scrubbers, failing])
    post(fixture("plain")[0])
    assert not Replay.objects.exists()
    assert drops(project) == {"scrub_failed": 1}


def _unmasked(body: bytes) -> bytes:
    _, events = recording(body)
    for event in events:
        if event["type"] == 5 and event["data"]["tag"] == "options":
            event["data"]["payload"]["maskAllText"] = False
    return rebuild(body, events=events, compress=True)


def test_unmasked_recordings_are_rejected(project, replays_on, post):
    seg0, seg1, *_ = [b for b in fixture("compressed") if b"replay_recording" in b]
    post(_unmasked(seg0), seg1)
    assert not Replay.objects.exists()
    # Later segments have no segment 0 to attach to.
    assert drops(project) == {"unmasked": 1, "orphan": 1}


def test_unmasked_recordings_accepted_when_allowed(project, replays_on, post):
    replays_on.require_masking = False
    replays_on.save()
    post(_unmasked(fixture("compressed")[0]))
    assert Replay.objects.get().masking["maskAllText"] is False


# --- limits and malformed input ---------------------------------------------------------------


def test_segment_without_segment_zero_is_orphan(project, replays_on, post):
    post(fixture("plain")[1])
    assert not Replay.objects.exists()
    assert drops(project) == {"orphan": 1}


def test_too_large_segment(project, replays_on, post, settings):
    settings.REPLAYS_MAX_SEGMENT_SIZE = 4096
    plain, compressed = fixture("plain")[0], fixture("compressed")[0]
    post(plain, compressed)
    assert not Replay.objects.exists()
    assert drops(project) == {"too_large": 2}


def test_too_many_segments(project, replays_on, post, settings):
    settings.REPLAYS_MAX_SEGMENTS = 2
    post(*fixture("plain"))
    assert Replay.objects.get().segment_count == 2
    assert drops(project) == {"too_many_segments": 2}


def test_invalid_recordings(project, replays_on, post):
    seg0 = fixture("plain")[0]
    header, items = parse(seg0)
    event_item = next((h, p) for h, p in items if h["type"] == "replay_event")
    bad = [
        make_envelope(header=header, extra_items=[event_item, ({"type": "replay_recording"}, b"no header")]),
        make_envelope(header=header, extra_items=[event_item, ({"type": "replay_recording"}, b'{"segment_id":0}\n{}')]),
        make_envelope(header=header, extra_items=[event_item, ({"type": "replay_recording"}, b'{"segment_id":0}\nxx')]),
        # A recording without its replay_event.
        make_envelope(header=header, extra_items=[({"type": "replay_recording"}, b'{"segment_id":0}\n[]')]),
    ]
    post(*bad)
    assert not Replay.objects.exists()
    assert drops(project) == {"invalid": 4}


def test_replay_video_is_not_supported(project, replays_on, post):
    header = {"event_id": PLAIN_ID}
    post(make_envelope(header=header, extra_items=[({"type": "replay_video"}, b"\x00\x01")]))
    assert drops(project) == {"unsupported": 1}


def test_handlers_never_break_error_ingestion(project, replays_on, ingest):
    """A broken replay item in an envelope with an error event still stores the error."""
    body = fixture("plain")[2]  # the error envelope
    header, items = parse(body)
    items.append(({"type": "replay_recording"}, b"garbage"))
    response = ingest(make_envelope(header=header, extra_items=items))
    assert response.status_code == 200
    assert Event.objects.filter(event_id=PLAIN_ERROR).exists()
