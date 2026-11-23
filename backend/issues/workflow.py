"""Issue workflow services: activity log, status changes, assignment, bookmarks, subscriptions and comments."""

import logging

from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.utils import timezone

from warden.api import iso

from . import mail
from .models import (
    Activity,
    ActivityKind,
    Issue,
    IssueBookmark,
    IssueStatus,
    IssueSubscription,
    SubscriptionReason,
)

logger = logging.getLogger("warden.issues")

STATUS_ACTIVITY = {
    IssueStatus.RESOLVED: ActivityKind.SET_RESOLVED,
    IssueStatus.UNRESOLVED: ActivityKind.SET_UNRESOLVED,
    IssueStatus.IGNORED: ActivityKind.SET_IGNORED,
}
MAX_COMMENT_LENGTH = 5000


def user_dict(user) -> dict | None:
    if user is None:
        return None
    return {"id": user.pk, "email": user.email, "name": user.name, "picture": user.picture}


def record(issue: Issue, kind: str, user=None, data: dict | None = None) -> Activity:
    return Activity.objects.create(issue=issue, kind=kind, user=user, data=data or {})


# --- status -----------------------------------------------------------------------------------


def status_fields(status: str) -> dict:
    return {"status": status, "resolved_at": timezone.now() if status == IssueStatus.RESOLVED else None}


def set_status(queryset, status: str, user) -> int:
    """Change the status of the issues in `queryset`, logging an activity for each one that changes."""
    with transaction.atomic():
        changing = list(queryset.exclude(status=status).values_list("pk", flat=True))
        updated = queryset.update(**status_fields(status))
        Activity.objects.bulk_create(
            [Activity(issue_id=pk, kind=STATUS_ACTIVITY[status], user=user) for pk in changing]
        )
    return updated


# --- subscriptions / bookmarks ----------------------------------------------------------------


def subscribe(issue: Issue, user, reason: str = SubscriptionReason.MANUAL, *, force: bool = True) -> None:
    """Subscribe `user`. Automatic subscriptions (`force=False`) respect an explicit unsubscribe."""
    sub, created = IssueSubscription.objects.get_or_create(
        issue=issue, user=user, defaults={"reason": reason, "active": True}
    )
    if not created and not sub.active and force:
        sub.active = True
        sub.reason = reason
        sub.save(update_fields=["active", "reason"])


def unsubscribe(issue: Issue, user) -> None:
    IssueSubscription.objects.update_or_create(issue=issue, user=user, defaults={"active": False})


def set_subscribed(issues, user, subscribed: bool) -> None:
    for issue in issues:
        if subscribed:
            subscribe(issue, user)
        else:
            unsubscribe(issue, user)


def set_bookmarked(issues, user, bookmarked: bool) -> None:
    if bookmarked:
        IssueBookmark.objects.bulk_create(
            [IssueBookmark(issue=issue, user=user) for issue in issues], ignore_conflicts=True
        )
    else:
        IssueBookmark.objects.filter(issue__in=issues, user=user).delete()


def subscriber_users(issue: Issue) -> list:
    return [s.user for s in IssueSubscription.objects.filter(issue=issue, active=True).select_related("user")]


# --- assignment -------------------------------------------------------------------------------


def assign(issue: Issue, assignee, actor) -> bool:
    """Assign (or unassign with `assignee=None`). Returns False when nothing changed."""
    if issue.assigned_to_id == (assignee.pk if assignee else None):
        return False
    previous = issue.assigned_to
    issue.assigned_to = assignee
    issue.save(update_fields=["assigned_to"])
    if assignee is None:
        record(issue, ActivityKind.UNASSIGNED, actor, {"previous": user_dict(previous)})
        return True
    record(issue, ActivityKind.ASSIGNED, actor, {"assignee": user_dict(assignee)})
    subscribe(issue, assignee, SubscriptionReason.ASSIGNED)
    if actor is None or assignee.pk != actor.pk:
        who = actor.display_name if actor else "Warden"
        mail.enqueue(
            issue,
            "assigned",
            mail.member_emails(issue, [assignee]),
            f"Te asignaron {issue.short_id_display}: {mail.one_line(issue.title)}",
            [
                f"{who} te asignó este issue.",
                f"Proyecto: {issue.project.name}",
                f"Culprit: {issue.culprit or '-'}",
                f"Eventos: {issue.times_seen}",
            ],
            deliver_now=True,
        )
    return True


# --- comments ---------------------------------------------------------------------------------


def clean_comment(text) -> str:
    text = (text or "").strip() if isinstance(text, str) else ""
    return text.replace("\r\n", "\n")


def add_comment(issue: Issue, user, text: str) -> Activity:
    activity = record(issue, ActivityKind.NOTE, user, {"text": text})
    subscribe(issue, user, SubscriptionReason.COMMENTED, force=False)
    recipients = mail.member_emails(issue, subscriber_users(issue), exclude=user)
    mail.enqueue(
        issue,
        "note",
        recipients,
        f"Nuevo comentario en {issue.short_id_display}: {mail.one_line(issue.title)}",
        [f"{user.display_name} comentó:", *text.split("\n")],
        deliver_now=True,
    )
    return activity


# --- ingestion hook ---------------------------------------------------------------------------


def on_event_stored(ctx, stored) -> None:
    """`ingest.hooks.register_event_stored`: log first-seen / regression and email subscribers on regression."""
    if stored.outcome == "new":
        record(stored.issue, ActivityKind.FIRST_SEEN, data={"eventId": stored.event.event_id})
    elif stored.outcome == "regression":
        issue = stored.issue
        with transaction.atomic():
            record(issue, ActivityKind.REGRESSION, data={"eventId": stored.event.event_id})
            mail.enqueue(
                issue,
                "regression",
                mail.member_emails(issue, subscriber_users(issue)),
                f"Regresión de {issue.short_id_display}: {mail.one_line(issue.title)}",
                [
                    "Un issue marcado como corregido al que estás suscrito volvió a ocurrir.",
                    f"Release: {stored.event.release or '-'}",
                    f"Entorno: {stored.event.environment or '-'}",
                ],
                deliver_now=False,  # never block ingestion on SMTP: the worker sends it
            )


# --- serialization helpers --------------------------------------------------------------------


def workflow_fields(issues: list[Issue], user) -> dict[int, dict]:
    """Per-issue `{assignedTo, isBookmarked, isSubscribed, numComments}` for the current user."""
    ids = [i.pk for i in issues]
    if not ids:
        return {}
    flags = (
        Issue.objects.filter(pk__in=ids)
        .annotate(
            bookmarked=Exists(IssueBookmark.objects.filter(issue=OuterRef("pk"), user=user)),
            subscribed=Exists(IssueSubscription.objects.filter(issue=OuterRef("pk"), user=user, active=True)),
        )
        .values("pk", "bookmarked", "subscribed")
    )
    comments = dict(
        Activity.objects.filter(issue_id__in=ids, kind=ActivityKind.NOTE)
        .values("issue_id")
        .annotate(n=Count("id"))
        .order_by()
        .values_list("issue_id", "n")
    )
    assignees = {i.pk: i.assigned_to for i in issues}
    return {
        row["pk"]: {
            "assignedTo": user_dict(assignees.get(row["pk"])),
            "isBookmarked": row["bookmarked"],
            "isSubscribed": row["subscribed"],
            "numComments": comments.get(row["pk"], 0),
        }
        for row in flags
    }


def activity_dict(activity: Activity) -> dict:
    return {
        "id": activity.pk,
        "kind": activity.kind,
        "user": user_dict(activity.user),
        "data": activity.data or {},
        "createdAt": iso(activity.created_at),
        "editedAt": iso(activity.edited_at),
    }
