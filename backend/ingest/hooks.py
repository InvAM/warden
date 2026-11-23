"""Extension points of the ingestion pipeline.

Feature apps register their hooks from `AppConfig.ready()` so the core ingest code does not import them:

- `register_item_handler(type, fn)`: handle envelope items other than `event` (transaction, session(s),
  check_in, feedback, user_report, replay_event, replay_recording, profile, profile_chunk, attachment, ...).
  `fn(ctx, item)`; items without a handler are accepted and ignored. Handlers run after the event items.
- `register_event_filter(fn)`: inbound filters. `fn(ctx, raw_event)`; raise `DropEvent(reason)` to discard
  the event before it is normalized or counted against the rate limit. The client still gets 200.
- `register_payload_scrubber(fn)`: `fn(ctx, kind, payload)` removes personal data from a decoded payload in place
  before anything is stored. `kind` is "event" for error events (run by the core after the inbound filters) or the
  envelope item type ("transaction", "replay_event", "profile", "feedback", ...): every item handler that stores a
  JSON payload must call `run_payload_scrubbers(ctx, item.type, payload)` first. Fail closed: if a scrubber raises,
  the payload is dropped (`DropEvent("scrub_failed")`), never stored unscrubbed. A scrubber may also clear
  `ctx.client_ip` so the IP is not attached to the event.
- `register_event_enricher(fn)`: `fn(ctx, normalized_event)` after normalization and before grouping, e.g.
  source-map / native symbolication rewriting `normalized_event.data["exception"]` frames in place.
- `register_event_stored(fn)`: `fn(ctx, stored)` after the event and its issue are committed (alert rules,
  activity log, integrations). Exceptions are logged and swallowed: they never fail ingestion.

`ctx` may be None when events are created outside an HTTP request (demo command, tests); hooks must cope.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from issues.models import Event, Issue
    from orgs.models import Project, ProjectKey

    from .envelope import EnvelopeItem
    from .normalize import NormalizedEvent

logger = logging.getLogger("warden.ingest")


@dataclass
class IngestContext:
    project: "Project"
    key: "ProjectKey | None" = None
    client_ip: str | None = None
    # The connecting IP for rate limiting only; scrubbers clear `client_ip`, never store this one.
    remote_addr: str | None = None
    user_agent: str = ""
    envelope_headers: dict = field(default_factory=dict)
    now: datetime | None = None


@dataclass
class StoredEvent:
    event: "Event"
    issue: "Issue"
    outcome: str  # "new" | "regression" | "existing"


class DropEvent(Exception):
    """Raised by an inbound filter to discard an event (`reason` is a short machine name)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


ItemHandler = Callable[[IngestContext, "EnvelopeItem"], Any]
EventFilter = Callable[[IngestContext, dict], Any]
PayloadScrubber = Callable[["IngestContext | None", str, dict], Any]
EventEnricher = Callable[["IngestContext | None", "NormalizedEvent"], Any]
EventStored = Callable[["IngestContext | None", StoredEvent], Any]

_item_handlers: dict[str, ItemHandler] = {}
_event_filters: list[EventFilter] = []
_payload_scrubbers: list[PayloadScrubber] = []
_event_enrichers: list[EventEnricher] = []
_event_stored: list[EventStored] = []


def register_item_handler(item_type: str, handler: ItemHandler) -> None:
    _item_handlers[item_type] = handler


def register_event_filter(fn: EventFilter) -> None:
    if fn not in _event_filters:
        _event_filters.append(fn)


def register_payload_scrubber(fn: PayloadScrubber) -> None:
    if fn not in _payload_scrubbers:
        _payload_scrubbers.append(fn)


def register_event_enricher(fn: EventEnricher) -> None:
    if fn not in _event_enrichers:
        _event_enrichers.append(fn)


def register_event_stored(fn: EventStored) -> None:
    if fn not in _event_stored:
        _event_stored.append(fn)


def item_handler(item_type: str) -> ItemHandler | None:
    return _item_handlers.get(item_type)


def run_event_filters(ctx: IngestContext, raw: dict) -> None:
    for fn in _event_filters:
        fn(ctx, raw)


def run_payload_scrubbers(ctx: IngestContext | None, kind: str, payload: dict) -> None:
    for fn in _payload_scrubbers:
        try:
            fn(ctx, kind, payload)
        except Exception as exc:
            logger.exception("payload scrubber %s failed; dropping %s", getattr(fn, "__qualname__", fn), kind)
            raise DropEvent("scrub_failed") from exc


def run_event_enrichers(ctx: IngestContext | None, event: "NormalizedEvent") -> None:
    for fn in _event_enrichers:
        try:
            fn(ctx, event)
        except Exception:
            logger.exception("event enricher %s failed", getattr(fn, "__qualname__", fn))


def run_event_stored(ctx: IngestContext | None, stored: StoredEvent) -> None:
    for fn in _event_stored:
        try:
            fn(ctx, stored)
        except Exception:
            logger.exception("event-stored hook %s failed", getattr(fn, "__qualname__", fn))
