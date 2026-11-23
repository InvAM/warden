"""Minimal protobuf wire-format reader/writer for the few messages Warden accepts, plus snappy block framing.

No generated code: only the fields used are read, unknown fields are skipped (forward compatible).

Loki `logproto.PushRequest` (the protobuf flavour of the Loki push API that Loki-compatible shippers send, snappy block
compressed, `Content-Type: application/x-protobuf`):

    PushRequest      { repeated StreamAdapter streams = 1; }
    StreamAdapter    { string labels = 1; repeated EntryAdapter entries = 2; uint64 hash = 3; }
    EntryAdapter     { Timestamp timestamp = 1; string line = 2; repeated LabelPairAdapter structuredMetadata = 3; }
    LabelPairAdapter { string name = 1; string value = 2; }
    Timestamp        { int64 seconds = 1; int32 nanos = 2; }

OTLP `ExportLogsServiceRequest` (opentelemetry-proto, logs/v1):

    ExportLogsServiceRequest { repeated ResourceLogs resource_logs = 1; }
    ResourceLogs  { Resource resource = 1; repeated ScopeLogs scope_logs = 2; }
    Resource      { repeated KeyValue attributes = 1; }
    ScopeLogs     { InstrumentationScope scope = 1; repeated LogRecord log_records = 2; }
    InstrumentationScope { string name = 1; string version = 2; }
    LogRecord     { fixed64 time_unix_nano = 1; SeverityNumber severity_number = 2; string severity_text = 3;
                    AnyValue body = 5; repeated KeyValue attributes = 6; bytes trace_id = 9; bytes span_id = 10;
                    fixed64 observed_time_unix_nano = 11; }
    KeyValue      { string key = 1; AnyValue value = 2; }
    AnyValue      { oneof: string string_value = 1; bool bool_value = 2; int64 int_value = 3;
                    double double_value = 4; ArrayValue array_value = 5; KeyValueList kvlist_value = 6;
                    bytes bytes_value = 7; }
    ArrayValue / KeyValueList { repeated AnyValue|KeyValue values = 1; }
"""

import struct
from collections.abc import Iterator
from dataclasses import dataclass, field

import cramjam


class DecodeError(ValueError):
    pass


VARINT, FIXED64, LEN, FIXED32 = 0, 1, 2, 5


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(buf):
            raise DecodeError("varint truncado")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise DecodeError("varint demasiado largo")


def fields(buf: bytes) -> Iterator[tuple[int, int, int | bytes]]:
    """Yield `(field_number, wire_type, value)`; value is an int (varint/fixed) or bytes (length-delimited)."""
    pos = 0
    size = len(buf)
    while pos < size:
        tag, pos = _varint(buf, pos)
        number, wire = tag >> 3, tag & 7
        if number == 0:
            raise DecodeError("campo 0 inválido")
        if wire == VARINT:
            value, pos = _varint(buf, pos)
        elif wire == FIXED64:
            if pos + 8 > size:
                raise DecodeError("fixed64 truncado")
            value = int.from_bytes(buf[pos : pos + 8], "little")
            pos += 8
        elif wire == LEN:
            length, pos = _varint(buf, pos)
            if pos + length > size:
                raise DecodeError("campo truncado")
            value = buf[pos : pos + length]
            pos += length
        elif wire == FIXED32:
            if pos + 4 > size:
                raise DecodeError("fixed32 truncado")
            value = int.from_bytes(buf[pos : pos + 4], "little")
            pos += 4
        else:
            raise DecodeError(f"tipo de campo no soportado ({wire})")
        yield number, wire, value


def _str(value) -> str:
    if not isinstance(value, bytes):
        raise DecodeError("se esperaba un string")
    return value.decode("utf-8", "replace")


def _signed64(value: int) -> int:
    return value - (1 << 64) if value >= 1 << 63 else value


# --- Loki PushRequest ---------------------------------------------------------------------------------


@dataclass
class LokiEntry:
    timestamp_ns: int
    line: str
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass
class LokiStream:
    labels: str
    entries: list[LokiEntry] = field(default_factory=list)


def _timestamp_ns(buf: bytes) -> int:
    seconds = nanos = 0
    for number, wire, value in fields(buf):
        if number == 1 and wire == VARINT:
            seconds = _signed64(value)
        elif number == 2 and wire == VARINT:
            nanos = value & 0xFFFFFFFF
    return seconds * 1_000_000_000 + nanos


def _label_pair(buf: bytes) -> tuple[str, str]:
    name = value = ""
    for number, wire, raw in fields(buf):
        if number == 1 and wire == LEN:
            name = _str(raw)
        elif number == 2 and wire == LEN:
            value = _str(raw)
    return name, value


def _loki_entry(buf: bytes) -> LokiEntry:
    entry = LokiEntry(0, "")
    for number, wire, value in fields(buf):
        if number == 1 and wire == LEN:
            entry.timestamp_ns = _timestamp_ns(value)
        elif number == 2 and wire == LEN:
            entry.line = _str(value)
        elif number == 3 and wire == LEN:
            name, val = _label_pair(value)
            if name:
                entry.metadata[name] = val
    return entry


def decode_push_request(buf: bytes) -> list[LokiStream]:
    streams = []
    for number, wire, value in fields(buf):
        if number != 1 or wire != LEN:
            continue
        stream = LokiStream("")
        for n, w, v in fields(value):
            if n == 1 and w == LEN:
                stream.labels = _str(v)
            elif n == 2 and w == LEN:
                stream.entries.append(_loki_entry(v))
        streams.append(stream)
    return streams


# --- writer (tests, smoke scripts) ---------------------------------------------------------------------


def _enc_varint(value: int) -> bytes:
    value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _key(number: int, wire: int) -> bytes:
    return _enc_varint(number << 3 | wire)


def _len_field(number: int, data: bytes | str) -> bytes:
    if isinstance(data, str):
        data = data.encode()
    return _key(number, LEN) + _enc_varint(len(data)) + data


def _varint_field(number: int, value: int) -> bytes:
    return _key(number, VARINT) + _enc_varint(value)


def encode_push_request(streams: list[tuple[str, list[tuple[int, str, dict[str, str]]]]]) -> bytes:
    """`[(labels_string, [(timestamp_ns, line, metadata), ...]), ...]` -> PushRequest bytes."""
    out = bytearray()
    for labels, entries in streams:
        stream = bytearray(_len_field(1, labels))
        for ts_ns, line, metadata in entries:
            ts = _varint_field(1, ts_ns // 1_000_000_000) + _varint_field(2, ts_ns % 1_000_000_000)
            entry = bytearray(_len_field(1, ts) + _len_field(2, line))
            for name, value in (metadata or {}).items():
                entry += _len_field(3, _len_field(1, name) + _len_field(2, value))
            stream += _len_field(2, bytes(entry))
        out += _len_field(1, bytes(stream))
    return bytes(out)


def _enc_any(value) -> bytes:
    if isinstance(value, bool):
        return _varint_field(2, int(value))
    if isinstance(value, int):
        return _varint_field(3, value)
    if isinstance(value, float):
        return _key(4, FIXED64) + struct.pack("<d", value)
    if isinstance(value, dict):
        return _len_field(6, b"".join(_len_field(1, _enc_kv(k, v)) for k, v in value.items()))
    if isinstance(value, list):
        return _len_field(5, b"".join(_len_field(1, _enc_any(v)) for v in value))
    return _len_field(1, str(value))


def _enc_kv(key: str, value) -> bytes:
    return _len_field(1, key) + _len_field(2, _enc_any(value))


def encode_otlp_logs(resource: dict, records: list[dict]) -> bytes:
    """One ResourceLogs with one ScopeLogs. Each record: time_unix_nano, severity_number, severity_text, body,
    attributes, trace_id (hex), span_id (hex)."""
    scope = bytearray()
    for record in records:
        rec = bytearray()
        rec += _key(1, FIXED64) + int(record.get("time_unix_nano", 0)).to_bytes(8, "little")
        if record.get("severity_number"):
            rec += _varint_field(2, record["severity_number"])
        if record.get("severity_text"):
            rec += _len_field(3, record["severity_text"])
        if "body" in record:
            rec += _len_field(5, _enc_any(record["body"]))
        for k, v in (record.get("attributes") or {}).items():
            rec += _len_field(6, _enc_kv(k, v))
        if record.get("trace_id"):
            rec += _len_field(9, bytes.fromhex(record["trace_id"]))
        if record.get("span_id"):
            rec += _len_field(10, bytes.fromhex(record["span_id"]))
        scope += _len_field(2, bytes(rec))
    res = b"".join(_len_field(1, _enc_kv(k, v)) for k, v in resource.items())
    resource_logs = _len_field(1, res) + _len_field(2, bytes(scope))
    return _len_field(1, resource_logs)


# --- OTLP ExportLogsServiceRequest -------------------------------------------------------------------


def _any_value(buf: bytes, depth: int = 0):
    if depth > 16:
        raise DecodeError("valor demasiado anidado")
    result = None
    for number, wire, value in fields(buf):
        if number == 1 and wire == LEN:
            result = _str(value)
        elif number == 2 and wire == VARINT:
            result = bool(value)
        elif number == 3 and wire == VARINT:
            result = _signed64(value)
        elif number == 4 and wire == FIXED64:
            result = struct.unpack("<d", value.to_bytes(8, "little"))[0]
        elif number == 5 and wire == LEN:
            result = [_any_value(v, depth + 1) for n, w, v in fields(value) if n == 1 and w == LEN]
        elif number == 6 and wire == LEN:
            result = dict(_key_value(v, depth + 1) for n, w, v in fields(value) if n == 1 and w == LEN)
        elif number == 7 and wire == LEN:
            result = value.hex()
    return result


def _key_value(buf: bytes, depth: int = 0) -> tuple[str, object]:
    key, value = "", None
    for number, wire, raw in fields(buf):
        if number == 1 and wire == LEN:
            key = _str(raw)
        elif number == 2 and wire == LEN:
            value = _any_value(raw, depth)
    return key, value


def _attributes(buf_list: list[bytes]) -> dict:
    return dict(_key_value(b) for b in buf_list)


def _log_record(buf: bytes) -> dict:
    record: dict = {}
    attributes = []
    for number, wire, value in fields(buf):
        if number == 1 and wire == FIXED64:
            record["timeUnixNano"] = value
        elif number == 11 and wire == FIXED64:
            record["observedTimeUnixNano"] = value
        elif number == 2 and wire == VARINT:
            record["severityNumber"] = value
        elif number == 3 and wire == LEN:
            record["severityText"] = _str(value)
        elif number == 5 and wire == LEN:
            record["body"] = _any_value(value)
        elif number == 6 and wire == LEN:
            attributes.append(value)
        elif number == 9 and wire == LEN:
            record["traceId"] = value.hex()
        elif number == 10 and wire == LEN:
            record["spanId"] = value.hex()
    record["attributes"] = _attributes(attributes)
    return record


def decode_otlp_logs(buf: bytes) -> list[tuple[dict, dict, list[dict]]]:
    """`[(resource_attributes, scope {name, version}, [record, ...]), ...]` with plain Python values."""
    out = []
    for number, wire, resource_logs in fields(buf):
        if number != 1 or wire != LEN:
            continue
        resource: dict = {}
        scopes = []
        for n, w, v in fields(resource_logs):
            if n == 1 and w == LEN:
                resource = _attributes([a for an, aw, a in fields(v) if an == 1 and aw == LEN])
            elif n == 2 and w == LEN:
                scope = {}
                records = []
                for sn, sw, sv in fields(v):
                    if sn == 1 and sw == LEN:
                        for fn, fw, fv in fields(sv):
                            if fn in (1, 2) and fw == LEN:
                                scope["name" if fn == 1 else "version"] = _str(fv)
                    elif sn == 2 and sw == LEN:
                        records.append(_log_record(sv))
                scopes.append((scope, records))
        for scope, records in scopes:
            out.append((resource, scope, records))
    return out


# --- snappy (block format, as Loki uses it) -------------------------------------------------------------


def snappy_uncompressed_length(data: bytes) -> int:
    """The block format starts with the uncompressed length as a varint: checked before decompressing."""
    length, _ = _varint(data, 0)
    return length


def snappy_decompress(data: bytes, limit: int) -> bytes:
    from ingest.errors import BadRequest, PayloadTooLarge

    try:
        length = snappy_uncompressed_length(data)
    except DecodeError as exc:
        raise BadRequest("Cuerpo snappy inválido.") from exc
    if length > limit:
        raise PayloadTooLarge("El cuerpo descomprimido es demasiado grande.")
    try:
        return bytes(cramjam.snappy.decompress_raw(data))
    except Exception as exc:  # cramjam raises its own DecompressionError
        raise BadRequest("Cuerpo snappy inválido.") from exc


def snappy_compress(data: bytes) -> bytes:
    return bytes(cramjam.snappy.compress_raw(data))
