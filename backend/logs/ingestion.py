"""Storage pipeline shared by the three ways in (Sentry `log` items, Loki push, OTLP).

Per batch of `LogRecord`s:
1. per-minute line rate limit (429 `LogRateLimited`);
2. timestamps: future ones clamped to now, ones older than the project's retention dropped (`dropped_invalid`);
3. daily volume quota (`dropped_quota`; the batch prefix that fits is kept);
4. privacy scrubbers (`ingest.hooks.run_payload_scrubbers(ctx, "log", ...)`) on body, attributes and labels, in
   chunks: a scrubber failure drops its chunk (`dropped_scrub`, fail closed); lines changed count as
   `scrubbed_lines`. Lines are pre-truncated before scrubbing and truncated to `max_line_bytes` after;
5. streams: resolved by label hash, created up to the project's stream limit (`dropped_cardinality` beyond);
6. `bulk_create` of the lines and the streams' first/last seen, in one transaction;
7. the daily counters.
Client IPs are never stored (the context's IP is not used here).
"""

import hashlib
import json
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Value
from django.db.models.functions import Greatest, Least
from django.utils import timezone

from ingest.hooks import DropEvent, run_payload_scrubbers

from . import conf
from .limits import Limits, add_stats, bytes_used_today, consume_rate
from .models import LogEntry, LogStream
from .normalize import LogRecord, label_problem, parse_sentry_logs

logger = logging.getLogger("warden.logs")

SCRUB_CHUNK = 200
INSERT_BATCH = 1000
# Characters kept before scrubbing (a little over the byte cap, so a value cut at the end is dropped anyway).
PRE_TRUNCATE_MARGIN = 1024


@dataclass
class IngestResult:
    accepted: int = 0
    dropped: Counter = field(default_factory=Counter)
    scrubbed: int = 0

    @property
    def rejected(self) -> int:
        return sum(self.dropped.values())


def labels_hash(labels: dict[str, str]) -> str:
    canonical = json.dumps(labels, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha1(canonical.encode()).hexdigest()


def record_size(record: LogRecord) -> int:
    size = len(record.body.encode("utf-8", "replace"))
    for key, value in record.attributes.items():
        size += len(key) + len(str(value))
    return size


def _truncate_bytes(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit // 4:
        return text, False  # cannot exceed `limit` bytes in UTF-8
    encoded = text.encode("utf-8", "replace")
    if len(encoded) <= limit:
        return text, False
    return encoded[:limit].decode("utf-8", "ignore"), True


def _scrub(ctx, records: list[LogRecord], result: IngestResult) -> list[LogRecord]:
    """Run the payload scrubbers over chunks of records. Returns the records that survived."""
    kept: list[LogRecord] = []
    for start in range(0, len(records), SCRUB_CHUNK):
        chunk = records[start : start + SCRUB_CHUNK]
        originals = [{"body": r.body, "attributes": r.attributes, "labels": r.labels} for r in chunk]
        payload = {"logs": list(originals)}
        try:
            run_payload_scrubbers(ctx, "log", payload)
        except DropEvent:
            result.dropped["scrub"] += len(chunk)
            continue
        scrubbed = payload.get("logs")
        if not isinstance(scrubbed, list) or len(scrubbed) != len(chunk):
            result.dropped["scrub"] += len(chunk)
            continue
        for record, before, after in zip(chunk, originals, scrubbed, strict=True):
            if not isinstance(after, dict):
                result.dropped["scrub"] += 1
                continue
            if after != before:
                result.scrubbed += 1
            body = after.get("body")
            record.body = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False, default=str)
            record.attributes = after.get("attributes") if isinstance(after.get("attributes"), dict) else {}
            labels = after.get("labels") if isinstance(after.get("labels"), dict) else {}
            record.labels = {str(k): str(v) for k, v in labels.items()}
            kept.append(record)
    return kept


def _resolve_streams(project, limits: Limits, records: list[LogRecord], now, result: IngestResult) -> dict:
    """{labels_hash: LogStream} for the records' label sets, creating new streams up to the limit."""
    by_hash: dict[str, dict] = {}
    for record in records:
        by_hash.setdefault(labels_hash(record.labels), record.labels)
    streams = {s.labels_hash: s for s in LogStream.objects.filter(project=project, labels_hash__in=list(by_hash))}
    missing = [h for h in by_hash if h not in streams]
    if missing:
        room = limits.max_streams - LogStream.objects.filter(project=project).count()
        for digest in missing:
            if room <= 0:
                break
            labels = by_hash[digest]
            if label_problem(labels):  # scrubbing may have changed a value
                continue
            try:
                with transaction.atomic():
                    stream = LogStream.objects.create(
                        project=project, labels=labels, labels_hash=digest, first_seen=now, last_seen=now
                    )
                room -= 1
            except IntegrityError:
                stream = LogStream.objects.filter(project=project, labels_hash=digest).first()
            if stream is not None:
                streams[digest] = stream
    return streams


def store(ctx, records: list[LogRecord], source: str, rejected: list[tuple[str, int]] | None = None) -> IngestResult:
    """Run the pipeline for one batch (see module docstring). Raises LogRateLimited."""
    project = ctx.project
    result = IngestResult()
    for _reason, lines in rejected or []:
        result.dropped["cardinality"] += lines
    if not records:
        _record_stats(project, result)
        return result
    limits = Limits(project)
    consume_rate(project, limits, len(records))

    now = timezone.now()
    oldest = now - timedelta(days=limits.retention_days)
    future = now + timedelta(seconds=conf.max_future_seconds())
    valid = []
    pre_limit = conf.max_line_bytes() + PRE_TRUNCATE_MARGIN
    for record in records:
        if len(record.body) > pre_limit:
            # Cut early: quota, scrubbing and storage only ever see about `max_line_bytes`.
            record.body = record.body[:pre_limit]
            record.truncated = True
        if record.timestamp < oldest:
            result.dropped["invalid"] += 1
            continue
        if record.timestamp > future:
            record.timestamp = now
        valid.append(record)

    if limits.daily_quota_bytes:
        remaining = limits.daily_quota_bytes - bytes_used_today(project)
        within = []
        for record in valid:
            size = record_size(record)
            if size > remaining:
                result.dropped["quota"] += 1
                continue
            remaining -= size
            within.append(record)
        valid = within

    valid = _scrub(ctx, valid, result)
    if not valid:
        _record_stats(project, result)
        return result

    streams = _resolve_streams(project, limits, valid, now, result)
    rows = []
    span: dict[int, list] = defaultdict(lambda: [None, None])
    total_bytes = 0
    max_bytes = conf.max_line_bytes()
    for record in valid:
        stream = streams.get(labels_hash(record.labels))
        if stream is None:
            result.dropped["cardinality"] += 1
            continue
        body, truncated = _truncate_bytes(record.body, max_bytes)
        record.body = body
        total_bytes += record_size(record)
        bounds = span[stream.pk]
        bounds[0] = record.timestamp if bounds[0] is None else min(bounds[0], record.timestamp)
        bounds[1] = record.timestamp if bounds[1] is None else max(bounds[1], record.timestamp)
        rows.append(
            LogEntry(
                project=project,
                stream=stream,
                timestamp=record.timestamp,
                received_at=now,
                severity=record.severity or "unknown",
                severity_number=record.severity_number,
                body=body,
                truncated=truncated or record.truncated,
                attributes=record.attributes,
                trace_id=record.trace_id,
                span_id=record.span_id,
                environment=record.environment,
                release=record.release,
                source=source,
            )
        )
    if rows:
        with transaction.atomic():
            LogEntry.objects.bulk_create(rows, batch_size=INSERT_BATCH)
            for stream_id, (first, last) in span.items():
                LogStream.objects.filter(pk=stream_id).update(
                    first_seen=Least("first_seen", Value(first)), last_seen=Greatest("last_seen", Value(last))
                )
    result.accepted = len(rows)
    _record_stats(project, result, accepted_bytes=total_bytes)
    return result


def _record_stats(project, result: IngestResult, accepted_bytes: int = 0) -> None:
    try:
        add_stats(
            project,
            accepted_lines=result.accepted,
            accepted_bytes=accepted_bytes,
            dropped_quota=result.dropped["quota"],
            dropped_cardinality=result.dropped["cardinality"],
            dropped_invalid=result.dropped["invalid"],
            dropped_scrub=result.dropped["scrub"],
            scrubbed_lines=result.scrubbed,
        )
    except Exception:  # counters never fail ingestion
        logger.exception("could not record log counters (project %s)", project.pk)


# --- Sentry envelope item handler ----------------------------------------------------------------------


def max_item_size() -> int:
    return 10 * 1024 * 1024


def handle_log_item(ctx, item) -> None:
    """Envelope item handler registered for `log` (Sentry SDKs with `enable_logs` / `enableLogs`)."""
    from ingest.errors import PayloadTooLarge

    if len(item.payload) > max_item_size():
        raise PayloadTooLarge("El item de logs supera el tamaño máximo permitido.")
    try:
        payload = json.loads(item.payload)
    except (UnicodeDecodeError, ValueError):
        logger.info("invalid log item dropped (project %s)", ctx.project.pk)
        return
    if not isinstance(payload, dict):
        return
    from ingest.errors import BadRequest

    try:
        records = parse_sentry_logs(payload, timezone.now())
    except BadRequest:
        logger.info("malformed log item dropped (project %s)", ctx.project.pk)
        return
    store(ctx, records, "sentry")
