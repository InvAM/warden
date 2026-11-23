"""Event persistence: normalization, grouping and issue upsert (alert rules run from the event-stored hook)."""

import logging
from dataclasses import dataclass
from datetime import datetime

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from issues.merge import find_issue_for_hash
from issues.models import Event, Issue, IssueStatus
from orgs.models import Project

from .grouping import Grouping, compute_grouping
from .hooks import IngestContext, StoredEvent, run_event_enrichers, run_event_stored
from .normalize import NormalizedEvent, new_event_id, normalize_event, normalize_event_id

logger = logging.getLogger("warden.ingest")

NEW = "new"
REGRESSION = "regression"
EXISTING = "existing"
DUPLICATE = "duplicate"


@dataclass
class ProcessResult:
    event_id: str
    outcome: str
    issue_id: int | None = None


def process_event(
    project: Project,
    raw: dict,
    *,
    event_id: str | None = None,
    client_ip: str | None = None,
    now: datetime | None = None,
    ctx: IngestContext | None = None,
) -> ProcessResult:
    """Normalize, group and store one event. Safe to call concurrently for the same project."""
    now = now or timezone.now()
    eid = normalize_event_id(event_id) or normalize_event_id(raw.get("event_id")) or new_event_id()
    event = normalize_event(raw, event_id=eid, now=now, client_ip=client_ip)
    # e.g. source maps / symbolication: rewrite frames before they feed the grouping.
    run_event_enrichers(ctx, event)
    grouping = compute_grouping(event.data)
    event.data.update(
        {
            "title": grouping.title,
            "culprit": grouping.culprit,
            "metadata": grouping.metadata,
            "hash": grouping.hash,
        }
    )

    with transaction.atomic():
        if Event.objects.filter(project=project, event_id=eid).exists():
            return ProcessResult(eid, DUPLICATE)
        issue, outcome = _upsert_issue(project, event, grouping)
        try:
            with transaction.atomic():
                stored = Event.objects.create(
                    project=project,
                    issue=issue,
                    event_id=eid,
                    timestamp=event.timestamp,
                    level=event.level,
                    platform=event.platform,
                    environment=event.environment,
                    release=event.release,
                    title=grouping.title,
                    message=event.message,
                    user_key=event.user_key,
                    tags=event.tags,
                    data=event.data,
                )
        except IntegrityError:
            # The same event_id was stored concurrently: drop this copy, including the issue update.
            transaction.set_rollback(True)
            return ProcessResult(eid, DUPLICATE)
        transaction.on_commit(lambda: run_event_stored(ctx, StoredEvent(stored, issue, outcome)))

    logger.debug("stored event %s project=%s issue=%s outcome=%s", eid, project.pk, issue.pk, outcome)
    return ProcessResult(eid, outcome, issue.pk)


def _upsert_issue(project: Project, event: NormalizedEvent, grouping: Grouping) -> tuple[Issue, str]:
    # The hash may be the issue's own fingerprint or an alias left by a merge (issues.merge).
    issue = find_issue_for_hash(project, grouping.hash)
    if issue is None:
        # Serialize issue creation within the project (row lock) so concurrent first events of the
        # same group end up in one issue and short ids are allocated without gaps. NO KEY UPDATE: it does
        # not block the FK checks (KEY SHARE) of transactions inserting events while holding an issue lock.
        locked = Project.objects.select_for_update(no_key=True).only("id", "issue_counter").get(pk=project.pk)
        issue = find_issue_for_hash(project, grouping.hash)
        if issue is None:
            short_id = locked.issue_counter + 1
            Project.objects.filter(pk=project.pk).update(issue_counter=F("issue_counter") + 1)
            issue = Issue.objects.create(
                project=project,
                short_id=short_id,
                fingerprint=grouping.hash,
                title=grouping.title,
                culprit=grouping.culprit,
                level=event.level,
                platform=event.platform,
                status=IssueStatus.UNRESOLVED,
                first_seen=event.timestamp,
                last_seen=event.timestamp,
                times_seen=1,
                first_release=event.release,
                last_release=event.release,
                metadata=grouping.metadata,
            )
            return issue, NEW

    outcome = EXISTING
    update_fields = ["times_seen", "last_seen", "first_seen", "level"]
    issue.times_seen += 1  # the row is locked (select_for_update) for this transaction
    issue.last_seen = max(issue.last_seen, event.timestamp)
    issue.first_seen = min(issue.first_seen, event.timestamp)
    issue.level = event.level
    if event.release:
        issue.last_release = event.release
        update_fields.append("last_release")
        if not issue.first_release:
            issue.first_release = event.release
            update_fields.append("first_release")
    if issue.status == IssueStatus.RESOLVED:
        issue.status = IssueStatus.UNRESOLVED
        issue.resolved_at = None
        update_fields += ["status", "resolved_at"]
        outcome = REGRESSION
    issue.save(update_fields=update_fields)
    return issue, outcome
