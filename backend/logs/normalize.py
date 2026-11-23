"""Parsing of the three ingestion formats into `LogRecord`s, severity normalization and label rules.

- Sentry SDK logs: envelope item `log`, `{"items": [{timestamp, level, body, attributes: {k: {value, type}},
  trace_id, span_id, severity_number}]}`.
- Loki push: JSON `{"streams": [{"stream": {labels}, "values": [["<ns>", "line", {metadata}?]]}]}` or the
  protobuf `PushRequest` (labels as a `{a="b"}` string, see `protobuf.py`).
- OTLP/HTTP logs: JSON (`resourceLogs[].scopeLogs[].logRecords[]`) or protobuf.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ingest.errors import BadRequest

from . import conf

SEVERITY_NUMBERS = {"trace": 1, "debug": 5, "info": 9, "warn": 13, "error": 17, "fatal": 21, "unknown": 0}
_ALIASES = {
    "trace": "trace",
    "trc": "trace",
    "debug": "debug",
    "dbg": "debug",
    "info": "info",
    "inf": "info",
    "information": "info",
    "informational": "info",
    "notice": "info",
    "log": "info",
    "warn": "warn",
    "wrn": "warn",
    "warning": "warn",
    "error": "error",
    "err": "error",
    "eror": "error",
    "fatal": "fatal",
    "critical": "fatal",
    "crit": "fatal",
    "panic": "fatal",
    "emerg": "fatal",
    "emergency": "fatal",
    "alert": "fatal",
}
# Labels / structured metadata that carry the level.
LEVEL_KEYS = ("level", "detected_level", "severity", "lvl", "loglevel", "log_level", "severity_text")
LEVEL_MATCHERS = frozenset({"level", "detected_level", "severity"})
ENV_KEYS = ("environment", "env", "deployment_environment", "deployment.environment")
TRACE_KEYS = ("trace_id", "traceid", "traceID", "traceId", "trace-id")
SPAN_KEYS = ("span_id", "spanid", "spanID", "spanId")

LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_HEX16 = re.compile(r"^[0-9a-f]{16}$")
# `level=error`, `"level":"error"`, `severity: WARN` in the first part of a line.
_LEVEL_IN_LINE = re.compile(
    r"""(?i)\b(?:level|lvl|severity|loglevel)["']?\s*[:=]\s*["']?([a-z]+)""",
)
_LEVEL_WORD = re.compile(r"\b(TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|ERR|FATAL|CRITICAL|CRIT|PANIC)\b")
_TRACE_IN_LINE = re.compile(r"""(?i)trace[_-]?id["']?\s*[:=]\s*["']?([0-9a-f]{32})\b""")
LEVEL_SNIFF_CHARS = 400


@dataclass
class LogRecord:
    labels: dict[str, str]
    timestamp: datetime
    body: str
    attributes: dict = field(default_factory=dict)
    severity: str = ""  # normalized name; "" = detect from the line
    severity_number: int = 0
    trace_id: str = ""
    span_id: str = ""
    environment: str = ""
    release: str = ""
    truncated: bool = False


def normalize_severity(value) -> str:
    if value is None:
        return ""
    key = str(value).strip().lower()
    return _ALIASES.get(key, "")


def severity_from_number(number) -> str:
    """OpenTelemetry SeverityNumber (1-24) to a name."""
    try:
        n = int(number)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    for name, lower in (("fatal", 21), ("error", 17), ("warn", 13), ("info", 9), ("debug", 5), ("trace", 1)):
        if n >= lower:
            return name
    return ""


def detect_severity(line: str) -> str:
    head = line[:LEVEL_SNIFF_CHARS]
    match = _LEVEL_IN_LINE.search(head)
    if match:
        found = normalize_severity(match.group(1))
        if found:
            return found
    match = _LEVEL_WORD.search(head)
    if match:
        return normalize_severity(match.group(1))
    return "unknown"


def first_value(mapping: dict, keys) -> str:
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def clean_hex(value, pattern: re.Pattern) -> str:
    text = str(value or "").replace("-", "").strip().lower()
    return text if pattern.match(text) else ""


def finalize(record: LogRecord) -> LogRecord:
    """Fill severity / trace / environment from labels, attributes and the line when the source did not."""
    if not record.severity:
        record.severity = normalize_severity(first_value(record.labels, LEVEL_KEYS)) or normalize_severity(
            first_value(record.attributes, LEVEL_KEYS)
        )
    if not record.severity:
        record.severity = severity_from_number(record.severity_number) or detect_severity(record.body)
    if not record.severity_number:
        record.severity_number = SEVERITY_NUMBERS.get(record.severity, 0)
    if not record.trace_id:
        record.trace_id = clean_hex(first_value(record.attributes, TRACE_KEYS), _HEX32)
        if not record.trace_id and "race" in record.body[:2000]:
            match = _TRACE_IN_LINE.search(record.body[:2000])
            record.trace_id = match.group(1).lower() if match else ""
    if not record.span_id:
        record.span_id = clean_hex(first_value(record.attributes, SPAN_KEYS), _HEX16)
    if not record.environment:
        record.environment = first_value(record.labels, ENV_KEYS) or first_value(record.attributes, ENV_KEYS)
    record.environment = record.environment[:64]
    record.release = (record.release or str(record.attributes.get("release") or ""))[:200]
    return record


# --- timestamps ------------------------------------------------------------------------------------------


def from_ns(value) -> datetime:
    try:
        ns = int(value)
    except (TypeError, ValueError):
        raise BadRequest("Marca de tiempo inválida (se esperan nanosegundos).") from None
    try:
        return datetime.fromtimestamp(ns / 1e9, tz=UTC)
    except (OverflowError, OSError, ValueError):
        raise BadRequest("Marca de tiempo fuera de rango.") from None


def from_any(value, now: datetime) -> datetime:
    """Seconds (float), nanoseconds (int > 1e14) or ISO 8601; missing -> now."""
    if value in (None, ""):
        return now
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if number > 1e17:  # nanoseconds
            number /= 1e9
        elif number > 1e14:  # microseconds
            number /= 1e6
        elif number > 1e11:  # milliseconds
            number /= 1e3
        try:
            return datetime.fromtimestamp(number, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return now
    if isinstance(value, str):
        text = value.strip()
        if text.replace(".", "", 1).isdecimal():
            return from_any(float(text) if "." in text else int(text), now)
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return now
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return now


# --- labels ----------------------------------------------------------------------------------------------

_LABEL_PAIR = re.compile(r'\s*([a-zA-Z_][a-zA-Z0-9_.]*)\s*=\s*"((?:[^"\\]|\\.)*)"\s*(,|$)')
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


def _unescape(value: str) -> str:
    if "\\" not in value:
        return value
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), value)


def parse_label_string(text: str) -> dict[str, str]:
    """`{app="api", env="qa"}` (Prometheus/Loki label set syntax) -> dict."""
    text = (text or "").strip()
    if not (text.startswith("{") and text.endswith("}")):
        raise BadRequest('Etiquetas inválidas: se esperaba {nombre="valor", ...}.')
    inner = text[1:-1].strip()
    labels: dict[str, str] = {}
    pos = 0
    while pos < len(inner):
        match = _LABEL_PAIR.match(inner, pos)
        if not match:
            raise BadRequest(f"Etiquetas inválidas cerca de: {inner[pos : pos + 30]!r}")
        labels[match.group(1)] = _unescape(match.group(2))
        pos = match.end()
    return labels


def label_problem(labels: dict[str, str]) -> str | None:
    """Reason a label set is rejected (cardinality / format rules), or None."""
    if len(labels) > conf.max_labels():
        return "too_many_labels"
    name_max, value_max = conf.max_label_name_length(), conf.max_label_value_length()
    for name, value in labels.items():
        if not LABEL_NAME_RE.match(name) or len(name) > name_max:
            return "invalid_label_name"
        if len(value) > value_max:
            return "label_value_too_long"
    return None


def clean_labels(labels: dict) -> dict[str, str]:
    """String values, dots in names (OTel / Sentry style) as underscores, empty values removed (Loki semantics)."""
    out = {}
    for name, value in labels.items():
        if value in (None, ""):
            continue
        out[str(name).replace(".", "_").replace("-", "_")] = str(value)
    return out


def _attribute_value(value):
    max_len = conf.max_attribute_value_length()
    if isinstance(value, str):
        return value[:max_len]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    text = json.dumps(value, ensure_ascii=False, default=str)
    return value if len(text) <= max_len else text[:max_len]


def clean_attributes(attributes: dict) -> dict:
    out = {}
    for key, value in attributes.items():
        if len(out) >= conf.max_attributes():
            break
        out[str(key)[:128]] = _attribute_value(value)
    return out


# --- Sentry SDK `log` items ------------------------------------------------------------------------------


def _typed_value(value):
    """Sentry attributes are `{"value": x, "type": "string|integer|double|boolean|array"}` (or plain values)."""
    if isinstance(value, dict) and "value" in value:
        kind = value.get("type")
        raw = value["value"]
        if kind == "integer":
            try:
                return int(raw)
            except (TypeError, ValueError):
                return raw
        if kind == "double":
            try:
                return float(raw)
            except (TypeError, ValueError):
                return raw
        if kind == "boolean":
            return raw if isinstance(raw, bool) else str(raw).lower() == "true"
        return raw
    return value


def parse_sentry_logs(payload: dict, now: datetime) -> list[LogRecord]:
    items = payload.get("items")
    if not isinstance(items, list):
        raise BadRequest("Item `log` inválido: falta `items`.")
    if len(items) > conf.max_lines_per_request():
        from ingest.errors import PayloadTooLarge

        raise PayloadTooLarge("Demasiadas líneas de log en una sola solicitud.")
    records = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        attributes = {str(k): _typed_value(v) for k, v in raw_attrs.items()}
        environment = str(attributes.pop("sentry.environment", "") or "")
        release = str(attributes.pop("sentry.release", "") or "")
        severity_number = attributes.pop("sentry.severity_number", None) or item.get("severity_number")
        severity_text = attributes.pop("sentry.severity_text", None)
        labels = {"source": "sentry", "environment": environment or "production"}
        sdk = attributes.get("sentry.sdk.name")
        if sdk:
            labels["sdk"] = str(sdk)
        host = attributes.get("server.address")
        if host:
            labels["host"] = str(host)
        body = item.get("body")
        records.append(
            finalize(
                LogRecord(
                    labels=clean_labels(labels),
                    timestamp=from_any(item.get("timestamp"), now),
                    body=body_text(body),
                    attributes=clean_attributes(attributes),
                    severity=normalize_severity(item.get("level") or severity_text),
                    severity_number=_int(severity_number),
                    trace_id=clean_hex(item.get("trace_id"), _HEX32),
                    span_id=clean_hex(item.get("span_id"), _HEX16),
                    environment=environment,
                    release=release,
                )
            )
        )
    return records


def body_text(body) -> str:
    if body is None:
        return ""
    return body if isinstance(body, str) else json.dumps(body, ensure_ascii=False, default=str)


def _int(value) -> int:
    try:
        return max(0, min(24, int(value)))
    except (TypeError, ValueError):
        return 0


# --- Loki push -------------------------------------------------------------------------------------------


def _loki_record(labels: dict[str, str], ts: datetime, line: str, metadata: dict) -> LogRecord:
    return finalize(
        LogRecord(
            labels=labels,
            timestamp=ts,
            body=line,
            attributes=clean_attributes(metadata or {}),
        )
    )


def _check_count(count: int) -> None:
    if count > conf.max_lines_per_request():
        from ingest.errors import PayloadTooLarge

        raise PayloadTooLarge("Demasiadas líneas de log en una sola solicitud.")


def parse_loki_json(data) -> tuple[list[LogRecord], list[tuple[str, int]]]:
    """Returns (records, rejected) where rejected = [(reason, lines)] for streams with invalid labels."""
    if not isinstance(data, dict) or not isinstance(data.get("streams"), list):
        raise BadRequest("Push de Loki inválido: falta `streams`.")
    _check_count(sum(len(s.get("values") or []) for s in data["streams"] if isinstance(s, dict)))
    records: list[LogRecord] = []
    rejected: list[tuple[str, int]] = []
    for stream in data["streams"]:
        if not isinstance(stream, dict):
            continue
        values = stream.get("values") or []
        raw_labels = stream.get("stream") if isinstance(stream.get("stream"), dict) else {}
        labels = {str(k): str(v) for k, v in raw_labels.items() if v not in (None, "")}
        problem = label_problem(labels)
        if problem:
            rejected.append((problem, len(values)))
            continue
        for value in values:
            if not isinstance(value, list) or len(value) < 2:
                raise BadRequest('Entrada de Loki inválida: se esperaba ["<ns>", "línea"].')
            metadata = value[2] if len(value) > 2 and isinstance(value[2], dict) else {}
            line = value[1] if isinstance(value[1], str) else json.dumps(value[1], ensure_ascii=False)
            records.append(_loki_record(labels, from_ns(value[0]), line, metadata))
    return records, rejected


def parse_loki_proto(streams) -> tuple[list[LogRecord], list[tuple[str, int]]]:
    _check_count(sum(len(s.entries) for s in streams))
    records: list[LogRecord] = []
    rejected: list[tuple[str, int]] = []
    for stream in streams:
        try:
            labels = parse_label_string(stream.labels)
        except BadRequest:
            rejected.append(("invalid_label_name", len(stream.entries)))
            continue
        problem = label_problem(labels)
        if problem:
            rejected.append((problem, len(stream.entries)))
            continue
        for entry in stream.entries:
            records.append(_loki_record(labels, from_ns(entry.timestamp_ns), entry.line, entry.metadata))
    return records, rejected


# --- OTLP ------------------------------------------------------------------------------------------------

# Resource attributes promoted to stream labels (like Loki's default OTLP index labels).
OTLP_LABELS = {
    "service.name": "service_name",
    "service.namespace": "service_namespace",
    "deployment.environment": "environment",
    "deployment.environment.name": "environment",
    "host.name": "host",
    "container.name": "container",
    "k8s.namespace.name": "k8s_namespace_name",
    "k8s.deployment.name": "k8s_deployment_name",
}


def _otlp_any(value):
    """OTLP/JSON AnyValue -> Python value."""
    if not isinstance(value, dict):
        return value
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in value:
            return value[key]
    if "intValue" in value:
        try:
            return int(value["intValue"])
        except (TypeError, ValueError):
            return value["intValue"]
    if "arrayValue" in value:
        return [_otlp_any(v) for v in (value["arrayValue"] or {}).get("values") or []]
    if "kvlistValue" in value:
        return _otlp_kv((value["kvlistValue"] or {}).get("values") or [])
    if "bytesValue" in value:
        return value["bytesValue"]
    return None


def _otlp_kv(items) -> dict:
    out = {}
    for item in items or []:
        if isinstance(item, dict) and "key" in item:
            out[str(item["key"])] = _otlp_any(item.get("value"))
    return out


def otlp_json_to_batches(data) -> list[tuple[dict, dict, list[dict]]]:
    if not isinstance(data, dict) or not isinstance(data.get("resourceLogs"), list):
        raise BadRequest("Solicitud OTLP inválida: falta `resourceLogs`.")
    batches = []
    for resource_logs in data["resourceLogs"]:
        if not isinstance(resource_logs, dict):
            continue
        resource = _otlp_kv(((resource_logs.get("resource") or {}).get("attributes")) or [])
        for scope_logs in resource_logs.get("scopeLogs") or []:
            if not isinstance(scope_logs, dict):
                continue
            scope = scope_logs.get("scope") or {}
            records = []
            for rec in scope_logs.get("logRecords") or []:
                if not isinstance(rec, dict):
                    continue
                records.append(
                    {
                        "timeUnixNano": rec.get("timeUnixNano"),
                        "observedTimeUnixNano": rec.get("observedTimeUnixNano"),
                        "severityNumber": rec.get("severityNumber"),
                        "severityText": rec.get("severityText"),
                        "body": _otlp_any(rec.get("body")),
                        "attributes": _otlp_kv(rec.get("attributes")),
                        "traceId": rec.get("traceId"),
                        "spanId": rec.get("spanId"),
                    }
                )
            batches.append((resource, {"name": scope.get("name"), "version": scope.get("version")}, records))
    return batches


def parse_otlp(batches, now: datetime) -> list[LogRecord]:
    _check_count(sum(len(records) for _, _, records in batches))
    out = []
    for resource, scope, records in batches:
        labels = {"source": "otlp"}
        extra_resource = {}
        for key, value in resource.items():
            if key in OTLP_LABELS and value not in (None, ""):
                labels[OTLP_LABELS[key]] = str(value)
            else:
                extra_resource[f"resource.{key}"] = value
        labels = clean_labels(labels)
        for rec in records:
            ts_raw = rec.get("timeUnixNano") or rec.get("observedTimeUnixNano")
            ts = from_ns(ts_raw) if ts_raw not in (None, "", 0, "0") else now
            body = rec.get("body")
            attributes = dict(rec.get("attributes") or {})
            if scope.get("name"):
                attributes.setdefault("otel.scope.name", scope["name"])
            attributes.update(extra_resource)
            severity_number = rec.get("severityNumber")
            if isinstance(severity_number, str) and not severity_number.isdigit():
                severity_number = 0  # enum name in some JSON encoders: rely on severityText
            out.append(
                finalize(
                    LogRecord(
                        labels=labels,
                        timestamp=ts,
                        body=body_text(body),
                        attributes=clean_attributes(attributes),
                        severity=normalize_severity(rec.get("severityText")) or severity_from_number(severity_number),
                        severity_number=_int(severity_number),
                        trace_id=clean_hex(rec.get("traceId"), _HEX32),
                        span_id=clean_hex(rec.get("spanId"), _HEX16),
                        environment=labels.get("environment", ""),
                        release=str(resource.get("service.version") or ""),
                    )
                )
            )
    return out
