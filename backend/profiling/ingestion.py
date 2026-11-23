"""Envelope item handlers for `profile` (transaction profiling) and `profile_chunk` (continuous profiling).

Profiles never fail the envelope: invalid, oversized, duplicated or over-quota profiles are logged and
dropped while the SDK still gets 200 (the handler cannot change the response of a shared envelope).
"""

import json
import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from ingest.hooks import DropEvent, run_payload_scrubbers
from orgs.models import Project

from . import conf
from .aggregate import function_stats, hist_add, hist_merge, top_functions
from .models import FunctionStat, Profile, ProfileQuotaWindow, ProfilingSettings, TransactionStat
from .normalize import InvalidProfile, NormalizedProfile, parse_profile_chunk, parse_transaction_profile
from .storage import blob_key, get_storage, save_document

logger = logging.getLogger("warden.profiling")


class ProfileDropped(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# --- quota -------------------------------------------------------------------------------------------


def effective_quota(project: Project) -> int:
    """Profiles per hour accepted for the project; 0 = unlimited."""
    override = ProfilingSettings.objects.filter(project=project).values_list("quota_per_hour", flat=True).first()
    return override if override is not None else conf.default_quota_per_hour()


def consume_quota(project: Project, now=None) -> bool:
    """Count one profile against the current hour. Returns False (and counts a drop) when over quota."""
    quota = effective_quota(project)
    now = now or timezone.now()
    window = now.replace(minute=0, second=0, microsecond=0)
    windows = ProfileQuotaWindow.objects.filter(project=project, window_start=window)
    limited = windows.filter(count__lt=quota) if quota else windows
    if limited.update(count=F("count") + 1):
        return True
    try:
        with transaction.atomic():
            ProfileQuotaWindow.objects.create(project=project, window_start=window, count=1)
        return True
    except IntegrityError:
        pass  # another worker created the window first
    if limited.update(count=F("count") + 1):
        return True
    windows.update(dropped=F("dropped") + 1)
    return False


# --- personal data -----------------------------------------------------------------------------------

# Sampled body of a profile: code locations (frames) and integers / ids (stacks, samples). Not scrubbed.
PROFILE_BODY_KEYS = ("frames", "stacks", "samples")
# Identifiers and offsets of the metadata: never personal data, but digit runs that the scrubber's patterns
# may rewrite (a Luhn-valid 15-digit thread id reads as a card number, a 9-digit offset as a phone).
TOP_ID_KEYS = ("event_id", "profile_id", "chunk_id", "profiler_id", "timestamp", "version")
TRANSACTION_ID_KEYS = ("id", "trace_id", "segment_id", "active_thread_id", "relative_start_ns", "relative_end_ns")


def _transactions(payload: dict) -> list[dict]:
    items = payload.get("transactions")
    items = items if isinstance(items, list) else []
    if isinstance(payload.get("transaction"), dict):
        items = [*items, payload["transaction"]]
    return [t for t in items if isinstance(t, dict)]


def scrub_profile_payload(ctx, item_type: str, payload: dict) -> None:
    """Run the privacy scrubbers on a profile / chunk payload, except its sampled body and identifiers.

    Everything Warden stores from the metadata (transaction name, environment, release, sdk, runtime, os,
    device, thread names, ...) goes through `run_payload_scrubbers`. Set aside first and put back after:
    `profile.frames` (they only keep fields the scrubber protects anyway: function, module, filename,
    abs_path, lineno, in_app), `profile.stacks` (integers), `profile.samples` (offsets, stack indexes and
    thread ids) and the ids / offsets listed above. Walking a large body costs up to ~0.7 s per profile and
    rewrites numeric thread ids and offsets, which breaks the profile (see docs/features/profiling.md).
    `DropEvent` (a failed scrubber) propagates: the profile is never stored unscrubbed.
    """
    body = payload.get("profile")
    kept_body = {}
    if isinstance(body, dict):
        kept_body = {key: body[key] for key in PROFILE_BODY_KEYS if key in body}
        payload["profile"] = {key: value for key, value in body.items() if key not in PROFILE_BODY_KEYS}
    kept_top = {key: payload[key] for key in TOP_ID_KEYS if key in payload}
    transactions = _transactions(payload)
    kept_txn = [{key: txn[key] for key in TRANSACTION_ID_KEYS if key in txn} for txn in transactions]

    run_payload_scrubbers(ctx, item_type, payload)

    payload.update(kept_top)
    # The scrubber rebuilds nested dicts: restore the ids into the (possibly new) transaction objects.
    for txn, ids in zip(_transactions(payload), kept_txn, strict=False):
        txn.update(ids)
    if isinstance(body, dict):
        scrubbed = payload.get("profile")
        scrubbed = scrubbed if isinstance(scrubbed, dict) else {}
        scrubbed.update(kept_body)
        payload["profile"] = scrubbed


# --- handlers ----------------------------------------------------------------------------------------


def handle_profile_item(ctx, item) -> None:
    _handle(ctx, item, parse_transaction_profile)


def handle_profile_chunk_item(ctx, item) -> None:
    _handle(ctx, item, parse_profile_chunk)


def _handle(ctx, item, parser) -> None:
    project = ctx.project
    try:
        if len(item.payload) > conf.max_profile_size():
            raise ProfileDropped("too_large")
        try:
            payload = json.loads(item.payload)
        except (UnicodeDecodeError, ValueError):
            raise ProfileDropped("invalid_json") from None
        if not isinstance(payload, dict):
            raise ProfileDropped("invalid_json")
        scrub_profile_payload(ctx, item.type, payload)
        now = ctx.now or timezone.now()
        profile = parser(payload, now, item.headers)
        if not profile.sdk_name:
            # sentry-python transaction profiles carry no `client_sdk`: use the envelope header's `sdk`.
            sdk = (getattr(ctx, "envelope_headers", None) or {}).get("sdk")
            if isinstance(sdk, dict):
                profile.sdk_name = str(sdk.get("name") or "")[:64]
                profile.sdk_version = str(sdk.get("version") or "")[:64]
        ingest_profile(project, profile, now=now)
    except DropEvent:
        raise
    except InvalidProfile as exc:
        logger.info("profile dropped (project %s): %s", project.pk, exc.reason)
    except ProfileDropped as exc:
        logger.info("profile dropped (project %s): %s", project.pk, exc.reason)
    except Exception:
        logger.exception("unexpected failure storing a profile for project %s", project.pk)


def ingest_profile(project: Project, profile: NormalizedProfile, now=None) -> Profile | None:
    """Store a normalized profile (blob + row + pre-aggregated stats). Raises ProfileDropped."""
    now = now or timezone.now()
    if profile.timestamp < now - timedelta(days=conf.retention_days()):
        raise ProfileDropped("too_old")
    if Profile.objects.filter(project=project, profile_id=profile.profile_id).exists():
        return None  # duplicate: already stored, does not count against the quota
    if not consume_quota(project, now):
        raise ProfileDropped("quota")

    document = profile.document()
    stats = top_functions(function_stats(document), conf.MAX_FUNCTIONS_PER_PROFILE)
    key = blob_key(project.pk, profile.timestamp, profile.profile_id)
    size = save_document(key, document)
    for attempt in range(3):
        try:
            with transaction.atomic():
                row = _create_row(project, profile, key, size, now)
                record_stats(row, stats)
            return row
        except IntegrityError:
            if Profile.objects.filter(project=project, profile_id=profile.profile_id).exists():
                # Stored concurrently by another request: its blob has the same key and content, keep it.
                return None
            if attempt == 2:
                get_storage().delete(key)
                raise
            # Another request created the same hourly stat row first: retry with the row now existing.
        except BaseException:
            get_storage().delete(key)
            raise
    return None


def _create_row(project: Project, profile: NormalizedProfile, key: str, size: int, now) -> Profile:
    return Profile.objects.create(
        project=project,
        profile_id=profile.profile_id,
        kind=profile.kind,
        platform=profile.platform,
        environment=profile.environment,
        release=profile.release,
        transaction_name=profile.transaction_name,
        transaction_id=profile.transaction_id,
        trace_id=profile.trace_id,
        profiler_id=profile.profiler_id,
        timestamp=profile.timestamp,
        duration_ns=profile.duration_ns,
        sample_count=profile.sample_count,
        thread_count=len(profile.threads),
        active_thread_id=profile.active_thread_id,
        truncated=profile.truncated,
        sdk_name=profile.sdk_name,
        sdk_version=profile.sdk_version,
        runtime=profile.runtime,
        os=profile.os,
        device_arch=profile.device_arch,
        blob_key=key,
        blob_size=size,
        received_at=now,
    )


# --- pre-aggregated stats ----------------------------------------------------------------------------


def _bucket(dt):
    return dt.replace(minute=0, second=0, microsecond=0)


def record_stats(profile: Profile, stats: dict) -> None:
    """Add one profile to TransactionStat / FunctionStat (call inside a transaction)."""
    dims = {
        "project": profile.project,
        "bucket": _bucket(profile.timestamp),
        "transaction_name": profile.transaction_name,
        "environment": profile.environment,
        "release": profile.release,
    }
    txn = TransactionStat.objects.select_for_update().filter(**dims).first()
    if txn is None:
        txn = TransactionStat(**dims, last_seen=profile.timestamp)
    txn.count += 1
    txn.duration_sum_ns += profile.duration_ns
    txn.duration_hist = hist_add(dict(txn.duration_hist or {}), profile.duration_ns)
    txn.last_seen = max(txn.last_seen, profile.timestamp)
    txn.save()

    if not stats:
        return
    existing = {
        row.fingerprint: row
        for row in FunctionStat.objects.select_for_update().filter(**dims, fingerprint__in=list(stats))
    }
    to_create, to_update = [], []
    for fp, totals in stats.items():
        row = existing.get(fp)
        if row is None:
            row = FunctionStat(
                **dims,
                fingerprint=fp,
                function=totals.function[:256],
                package=totals.package[:256],
                in_app=totals.in_app,
            )
            to_create.append(row)
        else:
            to_update.append(row)
        row.self_ns += totals.self_ns
        row.total_ns += totals.total_ns
        row.self_samples += totals.self_samples
        row.total_samples += totals.total_samples
        row.occurrences += 1
        row.duration_hist = hist_merge(dict(row.duration_hist or {}), hist_add({}, totals.total_ns))
        row.in_app = row.in_app or totals.in_app
    if to_update:
        FunctionStat.objects.bulk_update(
            to_update,
            ["self_ns", "total_ns", "self_samples", "total_samples", "occurrences", "duration_hist", "in_app"],
            batch_size=200,
        )
    if to_create:
        FunctionStat.objects.bulk_create(to_create, batch_size=200)
