"""Ingestion hook: events carrying an unknown `release` create it (as Sentry does) and regressions are recorded
per release."""

from .models import ReleaseRegression
from .services import ensure_release_for_event


def on_event_stored(ctx, stored) -> None:
    event = stored.event
    if not event.release:
        return
    ensure_release_for_event(event.project, event.release)
    if stored.outcome == "regression":
        ReleaseRegression.objects.create(
            project_id=event.project_id,
            issue_id=stored.issue.pk,
            release=event.release[:250],
            event_id=event.event_id or "",
            created_at=event.received_at or event.timestamp,
        )
