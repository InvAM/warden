"""Workflow emails (assignment, new comments, regressions of subscribed issues).

Emails go through a small outbox (`IssueMail`) created in the same transaction as the action that causes them:
web actions try to send right after commit, and the worker (`issues.send_mail`, every 30 s) retries whatever is
still pending, up to `MAX_ATTEMPTS`. Failures are logged and never break the request.
"""

import logging
from datetime import timedelta
from html import escape

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.utils import timezone

from orgs.services import recipient_emails

from .models import Issue, IssueMail, MailStatus

logger = logging.getLogger("warden.issues")

MAX_ATTEMPTS = 5
BATCH = 50
KEEP_SENT_DAYS = 7
# The worker leaves fresh mails alone: the request that queued them is delivering them right after commit.
GRACE = timedelta(seconds=20)


def issue_url(issue: Issue) -> str:
    project = issue.project
    return f"{settings.WARDEN_PUBLIC_URL}/{project.organization.slug}/{project.slug}/issues/{issue.pk}"


def one_line(text: str, limit: int = 120) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def member_emails(issue: Issue, users, exclude=None) -> list[str]:
    """Emails of `users` that are active members of the issue's organization or Pattern people (minus
    `exclude`)."""
    ids = {u.pk for u in users if u is not None and (exclude is None or u.pk != exclude.pk)}
    if not ids:
        return []
    return recipient_emails(issue.project.organization, ids)


def enqueue(issue: Issue, kind: str, to: list[str], headline: str, lines: list[str], *, deliver_now: bool) -> None:
    """Queue one email per recipient (recipients never see each other)."""
    if not to:
        return
    project = issue.project
    url = issue_url(issue)
    subject = one_line(f"[Warden] {project.name} · {headline}", 200)
    text = "\n".join([headline, "", *lines, "", f"Ver en Warden: {url}"])
    body = "".join(f'<p style="margin:0 0 8px">{escape(line)}</p>' for line in lines if line)
    html = (
        '<div style="font-family:Inter,Arial,sans-serif;color:#111;max-width:600px">'
        f'<h2 style="font-size:18px;margin:0 0 12px">{escape(headline)}</h2>{body}'
        f'<p style="margin-top:16px"><a href="{escape(url)}" '
        'style="background:#00C26F;color:#0A0A0A;padding:8px 14px;border-radius:6px;text-decoration:none">'
        "Ver en Warden</a></p></div>"
    )
    mails = IssueMail.objects.bulk_create(
        [IssueMail(issue=issue, kind=kind, to=[email], subject=subject, text=text, html=html) for email in to]
    )
    if deliver_now:
        ids = [m.pk for m in mails]
        transaction.on_commit(lambda: deliver(IssueMail.objects.filter(pk__in=ids, status=MailStatus.PENDING)))


def _send(mail: IssueMail) -> None:
    email = EmailMultiAlternatives(
        subject=mail.subject, body=mail.text, from_email=settings.DEFAULT_FROM_EMAIL, to=list(mail.to)
    )
    if mail.html:
        email.attach_alternative(mail.html, "text/html")
    email.send()


def deliver(mails) -> int:
    """Try to send the given pending mails; returns how many were sent."""
    sent = 0
    for mail in mails:
        mail.attempts += 1
        try:
            _send(mail)
        except Exception as exc:  # SMTP errors, timeouts, bad config...
            logger.warning("issue mail %s (%s) failed: %s", mail.pk, mail.kind, type(exc).__name__)
            mail.last_error = f"{type(exc).__name__}: {exc}"[:500]
            if mail.attempts >= MAX_ATTEMPTS:
                mail.status = MailStatus.FAILED
                logger.error("issue mail %s (%s) gave up after %s attempts", mail.pk, mail.kind, mail.attempts)
        else:
            mail.status = MailStatus.SENT
            mail.sent_at = timezone.now()
            mail.last_error = ""
            sent += 1
        mail.save(update_fields=["attempts", "status", "sent_at", "last_error"])
    return sent


def send_pending() -> int:
    """Periodic job: retry pending mails (oldest first) and drop old sent/failed ones."""
    now = timezone.now()
    pending = list(
        IssueMail.objects.filter(status=MailStatus.PENDING, created_at__lt=now - GRACE).order_by("created_at", "id")[
            :BATCH
        ]
    )
    sent = deliver(pending)
    IssueMail.objects.exclude(status=MailStatus.PENDING).filter(
        created_at__lt=now - timedelta(days=KEEP_SENT_DAYS)
    ).delete()
    return sent
