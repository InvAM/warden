"""Log search: time range, LogQL subset, plain filters, cursor pagination, histogram, labels and context.

SQL does the heavy lifting (time range on the `(project, timestamp, id)` index, streams by id, severity, line
filters with the `logs_contains` / `logs_regex` / `icontains` lookups, trace id). Pipeline stages that need the
parsed line (`| json`, `| logfmt`, label filters) run in Python over at most `conf.scan_limit()` rows per request;
responses then say `partial: true` when the scan stopped before the end of the range.
"""

import contextlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from django.db import OperationalError, connection, transaction
from django.db.models import Count, Func, IntegerField, Max, Q
from django.utils import timezone
from rest_framework import exceptions

from warden.api import iso

from . import conf, logql
from .models import SEVERITIES, LogEntry, LogStream
from .normalize import LEVEL_MATCHERS, normalize_severity

PERIODS = {
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "6h": 6 * 3600,
    "24h": 86400,
    "7d": 7 * 86400,
    "14d": 14 * 86400,
    "30d": 30 * 86400,
}
DEFAULT_PERIOD = "1h"
MAX_RANGE = timedelta(days=90)
SCAN_BATCH = 500
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Histogram bucket sizes (seconds); the smallest giving at most MAX_BUCKETS buckets is used.
BUCKET_SIZES = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400]
MAX_BUCKETS = 90


class SearchError(exceptions.APIException):
    status_code = 400
    default_detail = "Consulta inválida."


def bad(message: str) -> SearchError:
    return SearchError(message)


# --- time range -------------------------------------------------------------------------------------------


def _parse_time(value: str, name: str) -> datetime:
    text = value.strip()
    try:
        if text.replace(".", "", 1).isdecimal():
            number = float(text)
            if number > 1e17:
                number /= 1e9  # nanoseconds (Loki style)
            elif number > 1e11:
                number /= 1e3
            return datetime.fromtimestamp(number, tz=UTC)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError):
        raise bad(f"Fecha inválida en `{name}` (usa ISO 8601).") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def time_range(params, now: datetime | None = None) -> tuple[datetime, datetime, str | None]:
    """`start`/`end` (ISO 8601 or epoch) or `period` (default 1h). Returns (start, end, period or None)."""
    now = now or timezone.now()
    start_raw, end_raw = params.get("start"), params.get("end")
    if start_raw:
        start = _parse_time(start_raw, "start")
        end = _parse_time(end_raw, "end") if end_raw else now
        if end <= start:
            raise bad("El fin del rango debe ser posterior al inicio.")
        if end - start > MAX_RANGE:
            raise bad("El rango máximo es de 90 días.")
        return start, end, None
    period = params.get("period") or DEFAULT_PERIOD
    if period not in PERIODS:
        raise bad("Periodo inválido (usa 5m, 15m, 1h, 6h, 24h, 7d, 14d o 30d).")
    return now - timedelta(seconds=PERIODS[period]), now, period


# --- cursors ----------------------------------------------------------------------------------------------


def encode_cursor(entry) -> str:
    micros = (entry.timestamp - EPOCH) // timedelta(microseconds=1)
    return f"{micros}-{entry.pk}"


def decode_cursor(value: str) -> tuple[datetime, int]:
    try:
        micros, _, pk = value.partition("-")
        return EPOCH + timedelta(microseconds=int(micros)), int(pk)
    except (ValueError, OverflowError):
        raise bad("Cursor inválido.") from None


# --- database guard ---------------------------------------------------------------------------------------


@contextlib.contextmanager
def guarded():
    """Bound searches: PostgreSQL `statement_timeout`; SQLite regex timeouts surface as OperationalError."""
    try:
        if connection.vendor == "postgresql":
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = %s", [conf.query_timeout_ms()])
                yield
        else:
            yield
    except OperationalError as exc:
        text = str(exc).lower()
        if "timeout" in text or "cancel" in text or "user-defined function" in text:
            raise bad(
                "La búsqueda tardó demasiado: acota el rango de tiempo o simplifica la expresión regular."
            ) from None
        raise


# --- search -----------------------------------------------------------------------------------------------


@dataclass
class Filters:
    query: logql.Query
    search: str = ""
    regex: str = ""
    severities: tuple[str, ...] = ()
    trace_id: str = ""
    environment: str = ""


def parse_filters(params) -> Filters:
    try:
        query = logql.parse(params.get("query") or "")
    except logql.LogQLError as exc:
        raise bad(str(exc)) from None
    regex = (params.get("regex") or "").strip()[:500]
    if regex:
        try:
            logql.compiled(regex)
        except logql.LogQLError as exc:
            raise bad(str(exc)) from None
    severities = []
    for raw in (params.get("severity") or "").split(","):
        if raw.strip():
            name = normalize_severity(raw) or (raw.strip().lower() if raw.strip().lower() in SEVERITIES else "")
            if not name:
                raise bad(f"Severidad desconocida: {raw.strip()[:20]}.")
            severities.append(name)
    trace_id = (params.get("traceId") or "").replace("-", "").strip().lower()
    if trace_id and (len(trace_id) != 32 or any(c not in "0123456789abcdef" for c in trace_id)):
        raise bad("traceId inválido (32 caracteres hexadecimales).")
    return Filters(
        query=query,
        search=(params.get("search") or "").strip()[:500],
        regex=regex,
        severities=tuple(severities),
        trace_id=trace_id,
        environment=(params.get("environment") or "").strip()[:64],
    )


def _severity_matches(matcher: logql.Matcher) -> list[str]:
    try:
        return [
            s
            for s in SEVERITIES
            if logql.match_value(matcher.op, s, normalize_severity(matcher.value) or matcher.value)
        ]
    except logql.LogQLError as exc:
        raise bad(str(exc)) from None


def matching_stream_ids(project, matchers, start=None, end=None) -> list[int] | None:
    """Ids of the project's streams matching the label matchers (None = no label matcher: every stream)."""
    label_matchers = [m for m in matchers if m.name not in LEVEL_MATCHERS]
    if not label_matchers:
        return None
    streams = LogStream.objects.filter(project=project)
    if start is not None:
        streams = streams.filter(last_seen__gte=start)
    if end is not None:
        streams = streams.filter(first_seen__lte=end)
    ids = []
    try:
        for stream_id, labels in streams.values_list("id", "labels").iterator(chunk_size=2000):
            labels = labels or {}
            if all(logql.match_value(m.op, labels.get(m.name), m.value) for m in label_matchers):
                ids.append(stream_id)
    except logql.LogQLError as exc:
        raise bad(str(exc)) from None
    return ids


def _line_filter_q(flt: logql.LineFilter) -> Q:
    lookup = "body__logs_regex" if flt.op in ("|~", "!~") else "body__logs_contains"
    q = Q()
    for value in flt.values:
        q |= Q(**{lookup: value})
    return ~q if flt.op in ("!=", "!~") else q


def filtered(project, filters: Filters, start: datetime | None, end: datetime | None):
    """The SQL part of the search. `start`/`end` None = unbounded (live tail)."""
    qs = LogEntry.objects.filter(project=project)
    if start is not None:
        qs = qs.filter(timestamp__gte=start)
    if end is not None:
        qs = qs.filter(timestamp__lte=end)
    ids = matching_stream_ids(project, filters.query.matchers, start, end)
    if ids is not None:
        if not ids:
            return qs.none()
        qs = qs.filter(stream_id__in=ids)
    for matcher in filters.query.matchers:
        if matcher.name in LEVEL_MATCHERS:
            qs = qs.filter(severity__in=_severity_matches(matcher))
    if filters.severities:
        qs = qs.filter(severity__in=filters.severities)
    for flt in filters.query.line_filters:
        qs = qs.filter(_line_filter_q(flt))
    if filters.search:
        qs = qs.filter(body__icontains=filters.search)
    if filters.regex:
        qs = qs.filter(body__logs_regex=filters.regex)
    if filters.trace_id:
        qs = qs.filter(trace_id=filters.trace_id)
    if filters.environment:
        qs = qs.filter(environment=filters.environment)
    return qs


class StreamLabels:
    """Stream labels fetched once per request."""

    def __init__(self):
        self.cache: dict[int, dict] = {}

    def load(self, stream_ids) -> None:
        missing = {sid for sid in stream_ids if sid not in self.cache}
        if missing:
            for sid, labels in LogStream.objects.filter(id__in=missing).values_list("id", "labels"):
                self.cache[sid] = labels or {}

    def get(self, stream_id: int) -> dict:
        return self.cache.get(stream_id, {})


def stage_labels(entry, stream_labels: dict, query: logql.Query) -> dict | None:
    """Evaluate the Python stages for one entry: the resulting label set, or None when filtered out."""
    labels: dict = dict(stream_labels)
    for key, value in (entry.attributes or {}).items():
        labels.setdefault(str(key).replace(".", "_"), value)
    labels.setdefault("level", entry.severity)
    labels["detected_level"] = entry.severity
    for kind, filters in query.stages:
        if kind == "json":
            try:
                parsed = json.loads(entry.body)
            except ValueError:
                labels["__error__"] = "JSONParserErr"
                continue
            if not isinstance(parsed, dict):
                labels["__error__"] = "JSONParserErr"
                continue
            for key, value in logql.flatten_json(parsed).items():
                labels[f"{key}_extracted" if key in stream_labels else key] = value
        elif kind == "logfmt":
            for key, value in logql.parse_logfmt(entry.body).items():
                labels[f"{key}_extracted" if key in stream_labels else key] = value
        else:
            for flt in filters or []:
                if not logql.match_filter(flt, labels.get(flt.name)):
                    return None
    return labels


def _cursor_q(cursor: tuple[datetime, int], forward: bool) -> Q:
    ts, pk = cursor
    if forward:
        return Q(timestamp__gt=ts) | Q(timestamp=ts, id__gt=pk)
    return Q(timestamp__lt=ts) | Q(timestamp=ts, id__lt=pk)


@dataclass
class Page:
    rows: list
    next_cursor: str | None
    scanned: int
    partial: bool
    labels: StreamLabels
    extracted: dict


def search_page(qs, query: logql.Query, cursor: str | None, limit: int, forward: bool = False) -> Page:
    order = ("timestamp", "id") if forward else ("-timestamp", "-id")
    qs = qs.order_by(*order)
    position = decode_cursor(cursor) if cursor else None
    labels = StreamLabels()
    if not query.needs_python:
        rows = list((qs.filter(_cursor_q(position, forward)) if position else qs)[: limit + 1])
        more = len(rows) > limit
        rows = rows[:limit]
        labels.load({r.stream_id for r in rows})
        return Page(rows, encode_cursor(rows[-1]) if more and rows else None, len(rows), False, labels, {})
    out, extracted = [], {}
    scanned = 0
    exhausted = False
    last = None
    budget = conf.scan_limit()
    try:
        while len(out) < limit and scanned < budget:
            batch_qs = qs.filter(_cursor_q(position, forward)) if position else qs
            size = min(SCAN_BATCH, budget - scanned)
            batch = list(batch_qs[:size])
            if not batch:
                exhausted = True
                break
            labels.load({r.stream_id for r in batch})
            for row in batch:
                scanned += 1
                last = row
                result = stage_labels(row, labels.get(row.stream_id), query)
                if result is not None:
                    out.append(row)
                    extracted[row.pk] = result
                    if len(out) >= limit:
                        break
            position = (last.timestamp, last.pk)
            if len(batch) < size and last is batch[-1]:
                exhausted = True
                break
    except logql.LogQLError as exc:
        raise bad(str(exc)) from None
    if exhausted and len(out) < limit:
        next_cursor = None
    else:
        next_cursor = encode_cursor(last) if last is not None else None
    partial = not exhausted and len(out) < limit
    return Page(out, next_cursor, scanned, partial, labels, extracted)


# --- histogram --------------------------------------------------------------------------------------------


class EpochBucket(Func):
    """Integer bucket index: floor((epoch(timestamp) - start) / size)."""

    output_field = IntegerField()

    def __init__(self, expression, start: int, size: int):
        super().__init__(expression)
        self.start, self.size = start, size

    def as_sql(self, compiler, connection, **extra):
        sql, params = compiler.compile(self.source_expressions[0])
        return f"CAST(FLOOR((EXTRACT(EPOCH FROM {sql}) - %s) / %s) AS BIGINT)", [*params, self.start, self.size]

    def as_sqlite(self, compiler, connection, **extra):
        sql, params = compiler.compile(self.source_expressions[0])
        return f"((CAST(strftime('%%s', {sql}) AS INTEGER) - %s) / %s)", [*params, self.start, self.size]


def bucket_size(start: datetime, end: datetime) -> int:
    seconds = max(1.0, (end - start).total_seconds())
    for size in BUCKET_SIZES:
        if seconds / size <= MAX_BUCKETS:
            return size
    return BUCKET_SIZES[-1]


def histogram(qs, query: logql.Query, start: datetime, end: datetime, size: int | None = None) -> dict:
    size = size or bucket_size(start, end)
    if (end - start).total_seconds() / size > 11_000:
        raise bad("Demasiados intervalos: aumenta el paso (step).")
    # Align buckets to the size so consecutive refreshes keep the same edges.
    origin = int(start.timestamp()) // size * size
    count = int((end.timestamp() - origin) // size) + 1
    counts: dict[int, Counter] = defaultdict(Counter)
    partial = False
    if not query.needs_python:
        rows = (
            qs.order_by()
            .annotate(bucket=EpochBucket("timestamp", origin, size))
            .values("bucket", "severity")
            .annotate(n=Count("id"))
        )
        for row in rows:
            counts[row["bucket"]][row["severity"]] += row["n"]
    else:
        labels = StreamLabels()
        scanned = 0
        budget = conf.scan_limit()
        try:
            for chunk_start in range(0, budget, SCAN_BATCH):
                batch = list(qs.order_by("-timestamp", "-id")[chunk_start : chunk_start + SCAN_BATCH])
                if not batch:
                    break
                labels.load({r.stream_id for r in batch})
                for row in batch:
                    scanned += 1
                    if stage_labels(row, labels.get(row.stream_id), query) is not None:
                        index = int((row.timestamp.timestamp() - origin) // size)
                        counts[index][row.severity] += 1
                if len(batch) < SCAN_BATCH:
                    break
            else:
                partial = True
        except logql.LogQLError as exc:
            raise bad(str(exc)) from None
    buckets = []
    total = 0
    for index in range(count):
        by_severity = counts.get(index, Counter())
        bucket_total = sum(by_severity.values())
        total += bucket_total
        buckets.append(
            {
                "t": iso(datetime.fromtimestamp(origin + index * size, tz=UTC)),
                "total": bucket_total,
                "counts": {k: v for k, v in sorted(by_severity.items()) if v},
            }
        )
    return {"bucketSeconds": size, "buckets": buckets, "total": total, "partial": partial}


# --- labels -----------------------------------------------------------------------------------------------


def label_summary(project, start: datetime, end: datetime, top: int = 20) -> dict:
    streams = dict(
        LogStream.objects.filter(project=project, last_seen__gte=start, first_seen__lte=end).values_list("id", "labels")
    )
    per_stream = (
        dict(
            LogEntry.objects.filter(
                project=project, timestamp__gte=start, timestamp__lte=end, stream_id__in=list(streams)
            )
            .order_by()
            .values("stream_id")
            .annotate(n=Count("id"))
            .values_list("stream_id", "n")
        )
        if streams
        else {}
    )
    values: dict[str, Counter] = defaultdict(Counter)
    for stream_id, labels in streams.items():
        lines = per_stream.get(stream_id, 0)
        if not lines:
            continue
        for name, value in (labels or {}).items():
            values[name][str(value)] += lines
    labels_out = [
        {
            "name": name,
            "valueCount": len(counter),
            "values": [{"value": v, "count": n} for v, n in counter.most_common(top)],
        }
        for name, counter in sorted(values.items())
    ]
    severities = (
        LogEntry.objects.filter(project=project, timestamp__gte=start, timestamp__lte=end)
        .order_by()
        .values("severity")
        .annotate(n=Count("id"))
    )
    return {
        "labels": labels_out,
        "severities": sorted(
            ({"severity": row["severity"], "count": row["n"]} for row in severities),
            key=lambda r: SEVERITIES.index(r["severity"]) if r["severity"] in SEVERITIES else 99,
        ),
        "streamCount": sum(1 for sid in streams if per_stream.get(sid)),
    }


def label_values(project, name: str, start: datetime, end: datetime) -> list[str]:
    values = set()
    for labels in LogStream.objects.filter(project=project, last_seen__gte=start, first_seen__lte=end).values_list(
        "labels", flat=True
    ):
        value = (labels or {}).get(name)
        if value not in (None, ""):
            values.add(str(value))
    return sorted(values)


# --- serialization ----------------------------------------------------------------------------------------


def entry_dict(entry, labels: dict, extracted: dict | None = None) -> dict:
    data = {
        "id": str(entry.pk),
        "cursor": encode_cursor(entry),
        "timestamp": iso(entry.timestamp),
        "receivedAt": iso(entry.received_at),
        "severity": entry.severity,
        "severityNumber": entry.severity_number,
        "body": entry.body,
        "truncated": entry.truncated,
        "labels": labels,
        "attributes": entry.attributes or {},
        "traceId": entry.trace_id or None,
        "spanId": entry.span_id or None,
        "environment": entry.environment or None,
        "release": entry.release or None,
        "source": entry.source,
        "streamId": entry.stream_id,
    }
    if extracted is not None:
        attributes = entry.attributes or {}
        data["extracted"] = {
            k: v
            for k, v in extracted.items()
            if k not in labels
            and k not in attributes
            and k != "detected_level"
            and not (k == "level" and v == entry.severity)
        }
    return data


def latest_id() -> int:
    """Highest line id of any project (primary-key index): live tail starts after it."""
    return LogEntry.objects.aggregate(m=Max("id"))["m"] or 0
