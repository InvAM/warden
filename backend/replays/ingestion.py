"""Envelope item handlers: `replay_event`, `replay_recording` and `replay_video`.

The browser SDK sends each segment as one envelope `[replay_event, replay_recording]` whose header
`event_id` is the replay id. The `replay_event` handler validates and scrubs the event and keeps it on the
ingest context; the `replay_recording` handler stores both (so nothing is stored for half a segment).
Every dropped segment is counted in `ReplayDropStat` (nothing else about it is kept).
"""

import json
import logging

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from ingest.hooks import DropEvent, run_payload_scrubbers
from ingest.normalize import normalize_event_id, parse_timestamp

from . import conf
from .heatmap import store_interactions
from .models import DropReason, Replay, ReplaySegment
from .recording import InvalidRecording, RecordingTooLarge, extract_timeline, parse_segment, scrub_segment
from .services import apply_replay_event, client_info, count_drop, new_replay, replay_config

logger = logging.getLogger("warden.replays")

_STATE = "_replays_state"
MASKING_KEYS = ("maskAllText", "maskAllInputs", "blockAllMedia")


def _state(ctx) -> dict:
    state = getattr(ctx, _STATE, None)
    if state is None:
        state = {"config": None, "events": {}, "dropped": {}}
        setattr(ctx, _STATE, state)
    return state


def _config(ctx) -> tuple[bool, bool]:
    """(enabled, require_masking), read once per envelope."""
    state = _state(ctx)
    if state["config"] is None:
        state["config"] = replay_config(ctx.project)
    return state["config"]


def _envelope_replay_id(ctx) -> str | None:
    return normalize_event_id(ctx.envelope_headers.get("event_id"))


def handle_replay_event(ctx, item) -> None:
    enabled, _ = _config(ctx)
    if not enabled:
        return  # the segment is counted once, by the recording handler
    state = _state(ctx)
    payload = None
    if len(item.payload) <= settings.WARDEN_MAX_EVENT_SIZE:
        try:
            payload = json.loads(item.payload)
        except (UnicodeDecodeError, ValueError):
            payload = None
    replay_id = normalize_event_id(payload.get("replay_id")) if isinstance(payload, dict) else None
    replay_id = replay_id or _envelope_replay_id(ctx)
    if not isinstance(payload, dict) or replay_id is None:
        if replay_id:
            state["dropped"][replay_id] = DropReason.INVALID
        return
    client = client_info(payload)
    try:
        run_payload_scrubbers(ctx, item.type, payload)
    except DropEvent:
        state["dropped"][replay_id] = DropReason.SCRUB_FAILED
        raise
    state["events"][replay_id] = (payload, client)


def _drop(ctx, reason: str, detail: str = "") -> None:
    logger.info("replay segment dropped: %s %s(project %s)", reason, detail, ctx.project.pk)
    count_drop(ctx.project, reason)


def handle_replay_recording(ctx, item) -> None:
    enabled, require_masking = _config(ctx)
    if not enabled:
        return _drop(ctx, DropReason.DISABLED)
    state = _state(ctx)
    replay_id = _envelope_replay_id(ctx)
    if replay_id is None:
        return _drop(ctx, DropReason.INVALID, "no replay id ")
    if replay_id in state["dropped"]:
        return _drop(ctx, state["dropped"][replay_id])
    if replay_id not in state["events"]:
        return _drop(ctx, DropReason.INVALID, "no replay_event ")
    event, client = state["events"][replay_id]
    try:
        segment = parse_segment(item.payload, conf.max_segment_size())
    except RecordingTooLarge:
        return _drop(ctx, DropReason.TOO_LARGE)
    except InvalidRecording as exc:
        return _drop(ctx, DropReason.INVALID, f"{exc} ")
    segment_id = segment.segment_id
    if segment_id is None:
        segment_id = event.get("segment_id")
        if not isinstance(segment_id, int) or isinstance(segment_id, bool) or segment_id < 0:
            return _drop(ctx, DropReason.INVALID, "no segment id ")
    masking = segment.masking()
    if require_masking and any(masking.get(key) is False for key in MASKING_KEYS):
        return _drop(ctx, DropReason.UNMASKED)
    try:
        scrub_segment(ctx, segment)
    except DropEvent:
        _drop(ctx, DropReason.SCRUB_FAILED)
        raise
    except InvalidRecording as exc:
        return _drop(ctx, DropReason.INVALID, f"{exc} ")
    reason = store_segment(ctx.project, replay_id, event, client, segment_id, segment, masking)
    if reason is not None:
        _drop(ctx, reason)


def handle_replay_video(ctx, item) -> None:
    """Mobile session replay (video segments) is not supported: count it, store nothing."""
    enabled, _ = _config(ctx)
    _drop(ctx, DropReason.UNSUPPORTED if enabled else DropReason.DISABLED)


def store_segment(project, replay_id: str, event: dict, client: dict, segment_id: int, segment, masking: dict):
    """Store one segment and merge its replay_event into the replay. Returns a drop reason or None."""
    data = segment.storage_bytes()
    timeline = extract_timeline(segment.events)
    now = timezone.now()
    with transaction.atomic():
        replay = Replay.objects.select_for_update().filter(project=project, replay_id=replay_id).first()
        if replay is None:
            if segment_id != 0:
                # Without segment 0 (full snapshot and masking options) the recording cannot be played.
                return DropReason.ORPHAN
            try:
                with transaction.atomic():
                    replay = new_replay(project, replay_id, event, now)
            except IntegrityError:  # created concurrently by a retry of the same segment
                replay = Replay.objects.select_for_update().get(project=project, replay_id=replay_id)
        if ReplaySegment.objects.filter(replay=replay, segment_id=segment_id).exists():
            return None  # an SDK retry of a segment already stored
        if replay.segment_count >= conf.max_segments():
            return DropReason.TOO_MANY_SEGMENTS
        apply_replay_event(replay, event, now, client)
        if masking:
            replay.masking = masking
        segment_row = ReplaySegment.objects.create(
            replay=replay,
            project=project,
            segment_id=segment_id,
            timestamp=parse_timestamp(event.get("timestamp"), now),
            data=data,
            size_bytes=len(data),
            raw_size_bytes=len(segment.raw),
            timeline=timeline,
        )
        try:
            # Heatmap points are a by-product: a failure here must never lose the recording.
            with transaction.atomic():
                store_interactions(replay, segment.events, segment_row.timestamp)
        except Exception:
            logger.exception("heatmap extraction failed for replay %s", replay_id)
        replay.segment_count += 1
        replay.size_bytes += segment_row.size_bytes
        replay.raw_size_bytes += segment_row.raw_size_bytes
        replay.save()
    return None
