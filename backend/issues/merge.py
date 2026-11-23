"""Merging issues and splitting grouping hashes back out of them (unmerge).

Invariant: within a project every grouping hash belongs to at most one issue, either as the issue's own
`fingerprint` or as a `GroupHash` alias. Ingestion resolves a hash with `find_issue_for_hash`.

Locking (PostgreSQL): merge / unmerge lock the project row first (the same lock ingestion takes before creating an
issue), then the issues involved, in primary-key order. Ingestion locks the issue it found and, when it found it
through an alias, re-checks the alias after acquiring the lock, so an event never lands in an issue that just
gave its hash away.
"""

from django.db import transaction
from django.db.models import Count, F, Max, Min
from django.db.models.fields.json import KT

from orgs.models import Project

from .models import Activity, ActivityKind, Event, GroupHash, Issue, IssueBookmark, IssueStatus, IssueSubscription
from .workflow import record

ALIAS_RETRIES = 3


class MergeError(ValueError):
    """Invalid merge / unmerge request (Spanish message)."""


def find_issue_for_hash(project, hash_: str) -> Issue | None:
    """Return the issue (row-locked) that owns `hash_` in `project`, or None."""
    issue = Issue.objects.select_for_update().filter(project=project, fingerprint=hash_).first()
    if issue is not None:
        return issue
    for _ in range(ALIAS_RETRIES):
        target = GroupHash.objects.filter(project=project, hash=hash_).values_list("issue_id", flat=True).first()
        if target is None:
            return None
        issue = Issue.objects.select_for_update().filter(project=project, pk=target).first()
        # A concurrent merge / unmerge may have moved the alias while we waited for the lock.
        if issue is not None and GroupHash.objects.filter(project=project, hash=hash_, issue=issue).exists():
            return issue
    return None


def _brief(issue: Issue) -> dict:
    return {"id": issue.pk, "shortId": issue.short_id_display, "title": issue.title}


def _lock_project(project) -> Project:
    # Same lock mode as ingestion's issue creation (see ingest.processing._upsert_issue).
    return Project.objects.select_for_update(no_key=True).only("id", "issue_counter", "slug").get(pk=project.pk)


# --- merge ------------------------------------------------------------------------------------


def merge_issues(project, ids: list[int], actor, primary_id: int | None = None) -> tuple[Issue, list[dict]]:
    """Merge the issues `ids` into one (the primary). Returns `(primary, merged_briefs)`.

    The primary is `primary_id` or, by default, the issue with the most events (oldest on ties). Events, aliases,
    comments, bookmarks and subscriptions of the others move to it; the others are deleted and their fingerprints
    become aliases of the primary so future events land there.
    """
    ids = sorted(set(ids))
    if len(ids) < 2:
        raise MergeError("Selecciona al menos dos issues para fusionar.")
    with transaction.atomic():
        _lock_project(project)
        issues = list(
            Issue.objects.select_for_update()
            .filter(project=project, pk__in=ids)
            .select_related("project")
            .order_by("pk")
        )
        if len(issues) != len(ids):
            raise MergeError("Algunos issues ya no existen.")
        if primary_id is not None:
            primary = next((i for i in issues if i.pk == primary_id), None)
            if primary is None:
                raise MergeError("El issue principal debe estar entre los seleccionados.")
        else:
            primary = sorted(issues, key=lambda i: (-i.times_seen, i.first_seen, i.pk))[0]
        others = [i for i in issues if i.pk != primary.pk]

        GroupHash.objects.filter(issue__in=others).update(issue=primary)
        GroupHash.objects.bulk_create([GroupHash(project=project, issue=primary, hash=o.fingerprint) for o in others])
        Event.objects.filter(issue__in=others).update(issue=primary)
        Activity.objects.filter(issue__in=others, kind=ActivityKind.NOTE).update(issue=primary)
        IssueBookmark.objects.bulk_create(
            [IssueBookmark(issue=primary, user_id=uid) for uid in _user_ids(IssueBookmark, others)],
            ignore_conflicts=True,
        )
        IssueSubscription.objects.bulk_create(
            [
                IssueSubscription(issue=primary, user_id=s.user_id, active=s.active, reason=s.reason)
                for s in IssueSubscription.objects.filter(issue__in=others)
            ],
            ignore_conflicts=True,
        )

        everything = [primary, *others]
        earliest = min(everything, key=lambda i: i.first_seen)
        latest = max(everything, key=lambda i: i.last_seen)
        primary.times_seen = sum(i.times_seen for i in everything)
        primary.first_seen = earliest.first_seen
        primary.last_seen = latest.last_seen
        primary.first_release = earliest.first_release or primary.first_release
        primary.last_release = latest.last_release or primary.last_release
        if primary.assigned_to_id is None:
            primary.assigned_to_id = next((o.assigned_to_id for o in others if o.assigned_to_id), None)
        primary.save(
            update_fields=["times_seen", "first_seen", "last_seen", "first_release", "last_release", "assigned_to"]
        )
        briefs = [{**_brief(o), "fingerprint": o.fingerprint, "count": o.times_seen} for o in others]
        Issue.objects.filter(pk__in=[o.pk for o in others]).delete()
        record(primary, ActivityKind.MERGE, actor, {"issues": briefs})
    return primary, briefs


def _user_ids(model, issues) -> set[int]:
    return set(model.objects.filter(issue__in=issues).values_list("user_id", flat=True))


# --- hashes / unmerge -------------------------------------------------------------------------


def issue_hashes(issue: Issue) -> list[dict]:
    """Grouping hashes of the issue with their event counts and a sample (latest) event."""
    registered = [
        issue.fingerprint,
        *GroupHash.objects.filter(issue=issue).order_by("id").values_list("hash", flat=True),
    ]
    rows = (
        Event.objects.filter(issue=issue)
        .annotate(h=KT("data__hash"))
        .values("h")
        .annotate(n=Count("id"), last=Max("timestamp"))
        .order_by()
    )
    stats: dict[str, dict] = {}
    for row in rows:
        key = row["h"] or issue.fingerprint  # events stored before hashes were recorded
        entry = stats.setdefault(key, {"n": 0, "last": None})
        entry["n"] += row["n"]
        entry["last"] = max(filter(None, [entry["last"], row["last"]]), default=None)
    ordered = registered + sorted(h for h in stats if h not in registered)
    results = []
    for hash_ in ordered:
        sample = _hash_events(issue, hash_).order_by("-timestamp", "-id").values("event_id", "title").first()
        entry = stats.get(hash_, {"n": 0, "last": None})
        results.append(
            {
                "hash": hash_,
                "isPrimary": hash_ == issue.fingerprint,
                "eventCount": entry["n"],
                "lastSeen": entry["last"],
                "latestEventId": sample["event_id"] if sample else None,
                "title": sample["title"] if sample else None,
            }
        )
    return results


def _hash_events(issue: Issue, hash_: str):
    events = Event.objects.filter(issue=issue)
    if hash_ == issue.fingerprint:
        return events.filter(data__hash=hash_) | events.filter(data__hash__isnull=True)
    return events.filter(data__hash=hash_)


def _events_for(issue: Issue, hashes: set[str], include_unhashed: bool):
    events = Event.objects.filter(issue=issue, data__hash__in=list(hashes))
    if include_unhashed:
        events = events | Event.objects.filter(issue=issue, data__hash__isnull=True)
    return events


def _releases(events) -> tuple[str, str]:
    with_release = events.exclude(release="")
    first = with_release.order_by("timestamp", "id").values_list("release", flat=True).first()
    last = with_release.order_by("-timestamp", "-id").values_list("release", flat=True).first()
    return first or "", last or ""


def unmerge(issue: Issue, hashes: list[str], actor) -> tuple[Issue | None, int]:
    """Split `hashes` out of `issue` into a new issue (moving their events). Returns `(new_issue, moved)`.

    When the selected hashes have no stored events left, they are just detached (no issue is created): future
    events with those hashes will open a new issue.
    """
    selected = set(hashes)
    if not selected:
        raise MergeError("Selecciona al menos un fingerprint para separar.")
    project = issue.project
    with transaction.atomic():
        locked_project = _lock_project(project)
        issue = Issue.objects.select_for_update().select_related("project").filter(pk=issue.pk).first()
        if issue is None:
            raise MergeError("El issue ya no existe.")
        aliases = set(GroupHash.objects.filter(issue=issue).values_list("hash", flat=True))
        registered = {issue.fingerprint} | aliases
        in_events = {
            h
            for h in Event.objects.filter(issue=issue)
            .annotate(h=KT("data__hash"))
            .values_list("h", flat=True)
            .distinct()
            .order_by()
            if h
        }
        unknown = selected - registered - in_events
        if unknown:
            raise MergeError("Algunos fingerprints no pertenecen a este issue.")
        remaining = registered - selected
        if not remaining:
            raise MergeError("Debes dejar al menos un fingerprint en el issue.")

        old_fingerprint = issue.fingerprint
        moving = _events_for(issue, selected, include_unhashed=old_fingerprint in selected)
        moving_ids = list(moving.values_list("id", flat=True))
        counts = dict(
            Event.objects.filter(id__in=moving_ids)
            .annotate(h=KT("data__hash"))
            .values("h")
            .annotate(n=Count("id"))
            .order_by()
            .values_list("h", "n")
        )

        GroupHash.objects.filter(project=project, hash__in=selected).delete()
        if old_fingerprint in selected:
            # The issue gives its own fingerprint away: promote its busiest remaining alias.
            remaining_counts = dict(
                Event.objects.filter(issue=issue, data__hash__in=list(remaining))
                .annotate(h=KT("data__hash"))
                .values("h")
                .annotate(n=Count("id"))
                .order_by()
                .values_list("h", "n")
            )
            new_fingerprint = sorted(remaining, key=lambda h: (-remaining_counts.get(h, 0), h))[0]
            GroupHash.objects.filter(project=project, hash=new_fingerprint).delete()
            issue.fingerprint = new_fingerprint
            issue.save(update_fields=["fingerprint"])

        new_issue = None
        moved = len(moving_ids)
        if moved:
            events = Event.objects.filter(id__in=moving_ids)
            latest = events.order_by("-timestamp", "-id").first()
            earliest = events.order_by("timestamp", "id").first()
            fingerprint = sorted(selected, key=lambda h: (-counts.get(h, 0), h))[0]
            first_release, last_release = _releases(events)
            short_id = locked_project.issue_counter + 1
            Project.objects.filter(pk=project.pk).update(issue_counter=F("issue_counter") + 1)
            data = latest.data or {}
            new_issue = Issue.objects.create(
                project=project,
                short_id=short_id,
                fingerprint=fingerprint,
                title=(data.get("title") or latest.title)[:200],
                culprit=(data.get("culprit") or "")[:200],
                level=latest.level,
                platform=latest.platform,
                status=IssueStatus.UNRESOLVED,
                first_seen=earliest.timestamp,
                last_seen=latest.timestamp,
                times_seen=moved,
                first_release=first_release,
                last_release=last_release,
                metadata=data.get("metadata") or {},
            )
            GroupHash.objects.bulk_create(
                [GroupHash(project=project, issue=new_issue, hash=h) for h in sorted(selected - {fingerprint})]
            )
            events.update(issue=new_issue)
            _recompute_after_split(issue, moved)
            record(
                new_issue,
                ActivityKind.UNMERGE_FROM,
                actor,
                {"source": _brief(issue), "hashes": sorted(selected), "events": moved},
            )
        record(
            issue,
            ActivityKind.UNMERGE,
            actor,
            {"newIssue": _brief(new_issue) if new_issue else None, "hashes": sorted(selected), "events": moved},
        )
    return new_issue, moved


def _recompute_after_split(issue: Issue, moved: int) -> None:
    events = Event.objects.filter(issue=issue)
    agg = events.aggregate(n=Count("id"), first=Min("timestamp"), last=Max("timestamp"))
    issue.times_seen = max(issue.times_seen - moved, agg["n"])
    if agg["n"]:
        issue.first_seen, issue.last_seen = agg["first"], agg["last"]
        first_release, last_release = _releases(events)
        issue.first_release = first_release or issue.first_release
        issue.last_release = last_release or issue.last_release
    issue.save(update_fields=["times_seen", "first_seen", "last_seen", "first_release", "last_release"])
