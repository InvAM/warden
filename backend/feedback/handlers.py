"""Envelope item handlers: `feedback` (new feedback widget / `captureFeedback`) and legacy `user_report`."""

import json
import logging

from django.conf import settings
from django.utils import timezone

from ingest.normalize import parse_timestamp

from .models import FeedbackSource
from .services import FeedbackInput, FeedbackRateLimited, check_rate, clean_text, store_feedback, valid_email

logger = logging.getLogger("warden.feedback")

MAX_TAGS = 50


def _load(item) -> dict | None:
    if len(item.payload) > settings.WARDEN_MAX_EVENT_SIZE:
        logger.info("feedback item too large (%s bytes), dropped", len(item.payload))
        return None
    try:
        value = json.loads(item.payload)
    except (UnicodeDecodeError, ValueError):
        logger.info("malformed %s item dropped", item.type)
        return None
    return value if isinstance(value, dict) else None


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _public_key(ctx) -> str | None:
    return ctx.key.public_key if ctx.key is not None else None


def _allowed(ctx) -> bool:
    try:
        check_rate(ctx.remote_addr or ctx.client_ip, _public_key(ctx))
    except FeedbackRateLimited:
        # Envelopes may mix items: the feedback is dropped silently, the rest is still accepted.
        logger.info("feedback rate limit hit (project %s)", ctx.project.pk)
        return False
    return True


def _tags(value) -> list[list[str]]:
    if isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, list):
        pairs = [tuple(p) for p in value if isinstance(p, (list, tuple)) and len(p) == 2]
    else:
        pairs = []
    return [[str(k)[:64], str(v)[:200]] for k, v in pairs[:MAX_TAGS] if v is not None]


def _user(value) -> dict:
    user = _dict(value)
    return {k: str(user[k])[:200] for k in ("id", "email", "username", "name") if user.get(k) not in (None, "")}


def handle_feedback(ctx, item) -> None:
    """New-style feedback: an event whose `contexts.feedback` carries the message."""
    payload = _load(item)
    if payload is None:
        return
    contexts = _dict(payload.get("contexts"))
    feedback = _dict(contexts.get("feedback"))
    if not feedback.get("message") or not _allowed(ctx):
        return
    user = _user(payload.get("user"))
    request = _dict(payload.get("request"))
    headers = _dict(request.get("headers"))
    sdk = _dict(payload.get("sdk"))
    store_feedback(
        ctx.project,
        FeedbackInput(
            source=FeedbackSource.WIDGET,
            message=feedback.get("message"),
            name=feedback.get("name") or user.get("name") or user.get("username") or "",
            email=_first_email(feedback.get("contact_email"), user.get("email")),
            event_id=feedback.get("associated_event_id"),
            feedback_id=payload.get("event_id") or ctx.envelope_headers.get("event_id"),
            url=feedback.get("url") or request.get("url") or "",
            environment=payload.get("environment") or "production",
            release=payload.get("release") or "",
            user_agent=headers.get("User-Agent") or headers.get("user-agent") or ctx.user_agent,
            replay_id=feedback.get("replay_id") or _dict(contexts.get("replay")).get("replay_id") or "",
            created_at=parse_timestamp(payload.get("timestamp"), timezone.now()),
            data={
                "user": user,
                "tags": _tags(payload.get("tags")),
                "sdk": {"name": str(sdk.get("name", ""))[:64], "version": str(sdk.get("version", ""))[:32]}
                if sdk
                else None,
                "feedbackSource": str(feedback.get("source") or "")[:32],
                "platform": str(payload.get("platform") or "")[:32],
            },
        ),
    )


def handle_user_report(ctx, item) -> None:
    """Legacy user report: `{event_id, name, email, comments}` about an error event."""
    payload = _load(item)
    if payload is None or not payload.get("comments") or not _allowed(ctx):
        return
    store_feedback(
        ctx.project,
        FeedbackInput(
            source=FeedbackSource.USER_REPORT,
            message=payload.get("comments"),
            name=payload.get("name") or "",
            email=payload.get("email") or "",
            event_id=payload.get("event_id") or ctx.envelope_headers.get("event_id"),
            user_agent=ctx.user_agent,
        ),
    )


def _first_email(*candidates) -> str:
    for candidate in candidates:
        email = clean_text(candidate, 254).lower()
        if valid_email(email):
            return email
    return ""
