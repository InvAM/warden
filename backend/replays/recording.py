"""rrweb recording segments: parsing, scrubbing of the SDK's custom events, timeline extraction and storage.

A `replay_recording` item payload is `{"segment_id": N}\\n` followed by a JSON array of rrweb events, either
plain or zlib-compressed (`useCompression`, the browser SDK default since v8). Segments are stored
zlib-compressed; DOM snapshots are kept as sent (the SDK masks text and inputs and blocks media by default).
"""

import copy
import json
import zlib

from ingest.hooks import run_payload_scrubbers

# rrweb event types.
META = 4
CUSTOM = 5

MAX_TIMELINE_ITEMS = 1000
MAX_MESSAGE = 300
# Breadcrumb categories left out of the timeline (noise, or duplicated by another item).
SKIPPED_CRUMBS = frozenset(
    {
        "navigation",  # the `navigation.*` performance spans carry the full URL
        "replay.mutations",
        "sentry.event",
        "sentry.transaction",
        "ui.focus",
        "ui.blur",
        "ui.keyDown",
    }
)
CRUMB_KINDS = {
    "console": "console",
    "ui.click": "click",
    "ui.tap": "click",
    "ui.input": "input",
    "ui.multiClick": "multiClick",
    "ui.slowClickDetected": "slowClick",
}
NETWORK_OPS = frozenset({"resource.fetch", "resource.xhr"})


class InvalidRecording(Exception):
    pass


class RecordingTooLarge(Exception):
    pass


class Segment:
    """A decoded recording segment."""

    def __init__(self, header: dict, events: list, raw: bytes, zlib_body: bytes | None):
        self.header = header
        self.events = events
        self.raw = raw  # uncompressed JSON as received
        self.zlib_body = zlib_body  # the SDK's zlib stream, reusable as is when nothing was scrubbed
        self.changed = False

    @property
    def segment_id(self) -> int | None:
        value = self.header.get("segment_id")
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    def masking(self) -> dict:
        """The SDK masking options from the `options` custom event (segment 0), or {} when absent."""
        for event in self.events:
            data = event.get("data") if isinstance(event, dict) else None
            if event.get("type") == CUSTOM and isinstance(data, dict) and data.get("tag") == "options":
                options = data.get("payload")
                if isinstance(options, dict):
                    return {
                        key: bool(options[key])
                        for key in ("maskAllText", "maskAllInputs", "blockAllMedia")
                        if isinstance(options.get(key), bool)
                    }
        return {}

    def storage_bytes(self) -> bytes:
        """zlib-compressed JSON array to store (the SDK's own stream when untouched)."""
        if not self.changed and self.zlib_body is not None:
            return self.zlib_body
        raw = self.raw if not self.changed else json.dumps(self.events, separators=(",", ":")).encode()
        return zlib.compress(raw, 6)


def parse_segment(payload: bytes, max_size: int) -> Segment:
    end = payload.find(b"\n")
    if end < 0:
        raise InvalidRecording("missing recording header")
    try:
        header = json.loads(payload[:end])
    except (UnicodeDecodeError, ValueError) as exc:
        raise InvalidRecording("bad recording header") from exc
    if not isinstance(header, dict):
        raise InvalidRecording("bad recording header")
    body = payload[end + 1 :]
    zlib_body = None
    if body.lstrip()[:1] == b"[":
        raw = body
        if len(raw) > max_size:
            raise RecordingTooLarge()
    else:
        # zlib (what the SDK sends) or gzip: wbits=47 detects either header.
        decompressor = zlib.decompressobj(wbits=47)
        try:
            raw = decompressor.decompress(body, max_size + 1)
        except zlib.error as exc:
            raise InvalidRecording("recording is neither JSON nor zlib/gzip") from exc
        if len(raw) > max_size or decompressor.unconsumed_tail:
            raise RecordingTooLarge()
        if body[:1] == b"\x78" and decompressor.eof:
            zlib_body = body
    try:
        events = json.loads(raw)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise InvalidRecording("recording is not JSON") from exc
    if not isinstance(events, list):
        raise InvalidRecording("recording is not a list of rrweb events")
    return Segment(header, [e for e in events if isinstance(e, dict)], raw, zlib_body)


def scrub_segment(ctx, segment: Segment) -> None:
    """Run the payload scrubbers over the SDK's own data in the recording (raises `DropEvent` on failure).

    Breadcrumbs (console messages, clicks), performance spans (URLs, request/response bodies when captured)
    and page URLs of meta events are scrubbed like an error event's breadcrumbs and spans. The DOM itself
    (snapshots and mutations) relies on the SDK masking: `maskAllText`, `maskAllInputs`, `blockAllMedia`.
    """
    slots: dict[str, list[tuple[dict, str]]] = {"breadcrumbs": [], "spans": [], "custom": [], "meta": []}
    for event in segment.events:
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        if event.get("type") == CUSTOM and isinstance(data.get("payload"), (dict, list)):
            tag = data.get("tag")
            group = "breadcrumbs" if tag == "breadcrumb" else "spans" if tag == "performanceSpan" else "custom"
            slots[group].append((data, "payload"))
        elif event.get("type") == META:
            slots["meta"].append((event, "data"))
    if not any(slots.values()):
        return
    originals = {name: [holder[key] for holder, key in refs] for name, refs in slots.items() if refs}
    # Scrubbers may return new objects or edit in place: give them a copy and compare.
    payload = copy.deepcopy(originals)
    run_payload_scrubbers(ctx, "replay_recording", payload)
    for name, values in originals.items():
        scrubbed = payload.get(name)
        if not isinstance(scrubbed, list) or len(scrubbed) != len(values):
            raise InvalidRecording("scrubber changed the recording shape")
        for (holder, key), before, after in zip(slots[name], values, scrubbed, strict=True):
            if after != before:
                holder[key] = after
                segment.changed = True


def _text(value, limit: int = MAX_MESSAGE) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _seconds(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        # rrweb timestamps are milliseconds; breadcrumb/span payloads use seconds.
        return value / 1000 if value > 1e11 else float(value)
    return None


def _crumb_item(payload: dict, event_ts) -> dict | None:
    category = payload.get("category") if isinstance(payload.get("category"), str) else ""
    if category in SKIPPED_CRUMBS:
        return None
    ts = _seconds(payload.get("timestamp")) or _seconds(event_ts)
    if ts is None:
        return None
    item = {
        "ts": ts,
        "kind": CRUMB_KINDS.get(category, "breadcrumb"),
        "category": category[:64],
        "message": _text(payload.get("message")),
    }
    if category == "console":
        item["level"] = _text(payload.get("level"), 16) or "log"
    data = payload.get("data")
    if category == "ui.multiClick" and isinstance(data, dict) and isinstance(data.get("clickCount"), int):
        item["data"] = {"clickCount": data["clickCount"]}
    return item


def _span_item(payload: dict) -> dict | None:
    op = payload.get("op") if isinstance(payload.get("op"), str) else ""
    start = _seconds(payload.get("startTimestamp"))
    if start is None:
        return None
    if op.startswith("navigation."):
        return {"ts": start, "kind": "navigation", "category": op[:64], "message": _text(payload.get("description"))}
    if op not in NETWORK_OPS:
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    method = data.get("method") if isinstance(data.get("method"), str) else ""
    end = _seconds(payload.get("endTimestamp"))
    details = {"method": method[:16]}
    if isinstance(data.get("statusCode"), int):
        details["statusCode"] = data["statusCode"]
    if end is not None and end >= start:
        details["durationMs"] = round((end - start) * 1000)
    return {
        "ts": start,
        "kind": "network",
        "category": op,
        "message": _text(f"{method} {payload.get('description') or ''}".strip()),
        "data": details,
    }


def extract_timeline(events: list) -> list[dict]:
    """Breadcrumbs, console messages, navigations and network requests of a (scrubbed) segment."""
    items = []
    for event in events:
        data = event.get("data")
        if event.get("type") != CUSTOM or not isinstance(data, dict) or not isinstance(data.get("payload"), dict):
            continue
        if data.get("tag") == "breadcrumb":
            item = _crumb_item(data["payload"], event.get("timestamp"))
        elif data.get("tag") == "performanceSpan":
            item = _span_item(data["payload"])
        else:
            item = None
        if item is not None:
            items.append(item)
            if len(items) >= MAX_TIMELINE_ITEMS:
                break
    items.sort(key=lambda i: i["ts"])
    return items
