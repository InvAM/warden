"""Sentry envelope parsing.

Format: a JSON header line, then repeated items made of a JSON item header line followed by a
payload. The payload is exactly `length` bytes when the item header has `length` (optionally
followed by a newline) or runs until the next newline otherwise.
"""

import json
from dataclasses import dataclass

from .errors import BadRequest, PayloadTooLarge


@dataclass
class EnvelopeItem:
    type: str
    headers: dict
    payload: bytes


@dataclass
class Envelope:
    headers: dict
    items: list[EnvelopeItem]


def _loads_object(raw: bytes, what: str) -> dict:
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise BadRequest(f"JSON inválido en {what}.") from exc
    if not isinstance(value, dict):
        raise BadRequest(f"{what.capitalize()} debe ser un objeto JSON.")
    return value


def parse_envelope_header(body: bytes) -> dict:
    end = body.find(b"\n")
    line = body if end < 0 else body[:end]
    if not line.strip():
        raise BadRequest("Envelope vacío o sin cabecera.")
    return _loads_object(line, "la cabecera del envelope")


def parse_envelope(body: bytes, max_event_size: int) -> Envelope:
    end = body.find(b"\n")
    headers = parse_envelope_header(body)
    items: list[EnvelopeItem] = []
    pos = len(body) if end < 0 else end + 1
    size = len(body)

    while pos < size:
        line_end = body.find(b"\n", pos)
        if line_end < 0:
            line_end = size
        header_line = body[pos:line_end]
        pos = line_end + 1
        if not header_line.strip():
            continue  # tolerate blank lines / trailing newline
        item_headers = _loads_object(header_line, "la cabecera de un item")
        item_type = str(item_headers.get("type") or "")

        length = item_headers.get("length")
        if length is not None:
            if not isinstance(length, int) or isinstance(length, bool) or length < 0:
                raise BadRequest("Longitud de item inválida.")
            if pos + length > size:
                raise BadRequest("Item truncado: el envelope es más corto que su `length`.")
            payload = body[pos : pos + length]
            pos += length
            if pos < size and body[pos : pos + 1] == b"\n":
                pos += 1
        else:
            payload_end = body.find(b"\n", pos)
            if payload_end < 0:
                payload_end = size
            payload = body[pos:payload_end]
            pos = payload_end + 1

        if item_type == "event" and len(payload) > max_event_size:
            raise PayloadTooLarge("El evento supera el tamaño máximo permitido (1 MB).")
        items.append(EnvelopeItem(type=item_type, headers=item_headers, payload=payload))

    return Envelope(headers=headers, items=items)


def load_event_payload(payload: bytes) -> dict:
    return _loads_object(payload, "el evento")
