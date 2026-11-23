"""Storing user feedback (every ingestion path ends here), spam limits and feedback <-> issue linking."""

import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from ingest.errors import IngestError
from ingest.hooks import DropEvent, IngestContext, run_payload_scrubbers
from ingest.normalize import normalize_event_id
from issues.models import Event
from orgs.models import Project

from .models import (
    MAX_EMAIL,
    MAX_MESSAGE,
    MAX_NAME,
    MAX_URL,
    MAX_USER_AGENT,
    FeedbackRateWindow,
    FeedbackSource,
    UserFeedback,
)

logger = logging.getLogger("warden.feedback")

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")
LEGACY_SOURCES = {FeedbackSource.USER_REPORT, FeedbackSource.CRASH_REPORT, FeedbackSource.API}


def _setting_int(name: str, default: int) -> int:
    """Django setting if defined (tests override it), else the environment variable, else `default`."""
    value = getattr(settings, name, None)
    if value is None:
        raw = os.environ.get(name, "").strip()
        try:
            value = int(raw) if raw else default
        except ValueError:
            value = default
    return max(0, int(value))


def rate_per_ip() -> int:
    return _setting_int("WARDEN_FEEDBACK_RATE_PER_IP", 10)


def rate_per_key() -> int:
    return _setting_int("WARDEN_FEEDBACK_RATE_PER_KEY", 120)


def retention_days() -> int:
    return max(1, _setting_int("WARDEN_FEEDBACK_RETENTION_DAYS", 90))


class FeedbackRateLimited(IngestError):
    status = 429

    def __init__(self, retry_after: int):
        super().__init__("Demasiados mensajes de feedback. Intenta de nuevo en un momento.")
        self.retry_after = retry_after

    @property
    def headers(self) -> dict[str, str]:
        return {"Retry-After": str(self.retry_after)}


class InvalidFeedback(IngestError):
    status = 400

    def __init__(self, detail: str, errors: dict[str, str] | None = None):
        super().__init__(detail)
        self.errors = errors or {}


# --- spam limits ------------------------------------------------------------------------------


def _bump(scope: str, window: datetime) -> int:
    windows = FeedbackRateWindow.objects.filter(scope=scope, window_start=window)
    with transaction.atomic():
        if not windows.update(count=F("count") + 1):
            try:
                with transaction.atomic():
                    FeedbackRateWindow.objects.create(scope=scope, window_start=window, count=1)
            except IntegrityError:
                windows.update(count=F("count") + 1)
        return windows.values_list("count", flat=True).get()


def check_rate(client_ip: str | None, public_key: str | None) -> None:
    """Count one feedback for the client IP and the DSN key; raise FeedbackRateLimited over the limits."""
    now = timezone.now()
    window = now.replace(second=0, microsecond=0)
    checks = []
    if client_ip and rate_per_ip():
        checks.append((f"ip:{client_ip[:64]}", rate_per_ip()))
    if public_key and rate_per_key():
        checks.append((f"key:{public_key}", rate_per_key()))
    for scope, limit in checks:
        if _bump(scope, window) > limit:
            raise FeedbackRateLimited(retry_after=max(1, 60 - now.second))


# --- normalization ----------------------------------------------------------------------------


def clean_text(value, max_length: int) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    text = str(value).replace("\x00", "").strip()
    return text[:max_length]


def valid_email(value: str) -> bool:
    return bool(value) and len(value) <= MAX_EMAIL and bool(_EMAIL_RE.match(value))


@dataclass
class FeedbackInput:
    source: str
    message: str
    name: str = ""
    email: str = ""
    event_id: str | None = None
    feedback_id: str | None = None
    url: str = ""
    environment: str = ""
    release: str = ""
    user_agent: str = ""
    replay_id: str = ""
    created_at: datetime | None = None
    data: dict = field(default_factory=dict)


def validate_report(name, email, comments, *, require_name: bool) -> tuple[str, str, str]:
    """Validation shared by the crash-report dialog and the user-feedback API (Spanish messages)."""
    name = clean_text(name, MAX_NAME + 1)
    email = clean_text(email, MAX_EMAIL + 1).lower()
    comments = "" if comments is None else str(comments).replace("\x00", "").strip()
    errors: dict[str, str] = {}
    if require_name and not name:
        errors["name"] = "Ingresa tu nombre."
    elif len(name) > MAX_NAME:
        errors["name"] = f"El nombre no puede superar {MAX_NAME} caracteres."
    if not valid_email(email):
        errors["email"] = "Ingresa un correo electrónico válido."
    if not comments:
        errors["comments"] = "Cuéntanos qué pasó."
    elif len(comments) > MAX_MESSAGE:
        errors["comments"] = f"El mensaje no puede superar {MAX_MESSAGE} caracteres."
    if errors:
        raise InvalidFeedback(next(iter(errors.values())), errors)
    return name, email, comments


# --- persistence ------------------------------------------------------------------------------


def _event_info(project: Project, event_id: str | None) -> tuple[int | None, str, str]:
    """(issue_id, environment, release) of a stored error event, or (None, "", "")."""
    if not event_id:
        return None, "", ""
    row = Event.objects.filter(project=project, event_id=event_id).values_list("issue_id", "environment", "release")
    return row.first() or (None, "", "")


def store_feedback(project: Project, item: FeedbackInput) -> UserFeedback | None:
    """Create (or, for legacy reports about the same event, update) a UserFeedback. Returns None if empty."""
    message = clean_text(item.message, MAX_MESSAGE)
    if not message:
        return None
    email = clean_text(item.email, MAX_EMAIL).lower()
    fields = {
        "source": item.source,
        "name": clean_text(item.name, MAX_NAME),
        "email": email if valid_email(email) else "",
        "message": message,
        "url": clean_text(item.url, MAX_URL),
        "environment": clean_text(item.environment, 64),
        "release": clean_text(item.release, 250),
        "user_agent": clean_text(item.user_agent, MAX_USER_AGENT),
        "replay_id": normalize_event_id(item.replay_id) or "",
        "data": item.data or {},
    }
    if not _scrub(project, fields):
        return None
    event_id = normalize_event_id(item.event_id) or ""
    issue_id, environment, release = _event_info(project, event_id)
    # Reports from the crash dialog / API carry no environment or release: take them from the event.
    fields["environment"] = fields["environment"] or environment
    fields["release"] = fields["release"] or release
    created_at = min(item.created_at or timezone.now(), timezone.now())

    if item.source in LEGACY_SOURCES and event_id:
        # Sentry keeps one user report per event: a second submission updates the first one.
        existing = UserFeedback.objects.filter(
            project=project, event_id=event_id, source__in=list(LEGACY_SOURCES)
        ).first()
        if existing is not None:
            for name, value in fields.items():
                if value:  # keep what the first report had when the new one leaves a field empty
                    setattr(existing, name, value)
            if issue_id and not existing.issue_id:
                existing.issue_id = issue_id
            existing.save()
            return existing

    feedback_id = normalize_event_id(item.feedback_id) or uuid.uuid4().hex
    try:
        with transaction.atomic():
            return UserFeedback.objects.create(
                project=project,
                feedback_id=feedback_id,
                event_id=event_id,
                issue_id=issue_id,
                created_at=created_at,
                **fields,
            )
    except IntegrityError:
        # Same feedback event delivered twice (SDK retry): keep the first copy.
        return UserFeedback.objects.filter(project=project, feedback_id=feedback_id).first()


def _scrub(project: Project, fields: dict) -> bool:
    """Run the payload scrubbers (privacy) over what the end user typed. False when the feedback must be dropped."""
    payload = {
        "message": fields["message"],
        "url": fields["url"],
        "user": {"name": fields["name"], "email": fields["email"]},
        "extra": fields["data"],
    }
    try:
        run_payload_scrubbers(IngestContext(project=project), "feedback", payload)
    except DropEvent:
        return False
    user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
    fields["message"] = str(payload.get("message") or "")
    fields["url"] = str(payload.get("url") or "")
    fields["name"] = str(user.get("name") or "")
    email = str(user.get("email") or "")
    fields["email"] = email if valid_email(email) else ""
    fields["data"] = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
    return bool(fields["message"])


def link_stored_event(ctx, stored) -> None:
    """`register_event_stored` hook: feedback that arrived before its error event gets the issue now."""
    event = stored.event
    pending = UserFeedback.objects.filter(project_id=event.project_id, event_id=event.event_id, issue__isnull=True)
    if not pending.update(issue=stored.issue):
        return
    linked = UserFeedback.objects.filter(project_id=event.project_id, event_id=event.event_id)
    if event.environment:
        linked.filter(environment="").update(environment=event.environment)
    if event.release:
        linked.filter(release="").update(release=event.release)


def cleanup() -> None:
    """Periodic job: drop old rate-limit windows and feedback past its retention."""
    now = timezone.now()
    FeedbackRateWindow.objects.filter(window_start__lt=now - timedelta(hours=1)).delete()
    UserFeedback.objects.filter(created_at__lt=now - timedelta(days=retention_days())).delete()
