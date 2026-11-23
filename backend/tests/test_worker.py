from datetime import timedelta
from io import StringIO
from unittest import mock

import pytest
import requests
from django.core import mail
from django.core.management import call_command
from django.utils import timezone

from alerts.models import Notification
from alerts.worker import MAX_ATTEMPTS, cleanup, process_notifications
from ingest.processing import process_event
from issues.models import Event, Issue

from .conftest import exception_event

SLACK_URL = "https://hooks.slack.com/services/T000/B000/SECRET"
WEBHOOK_URL = "https://hooks.example.com/warden?token=SECRET"


def ok_response(status=200):
    response = mock.Mock()
    response.status_code = status
    return response


@pytest.fixture
def configured(project, org, owner, member):
    """The project's default rule, delivering to every channel the legacy settings supported."""
    rule = project.alert_rules.get()
    rule.actions = [
        {"type": "slack", "url": SLACK_URL},
        {"type": "webhook", "url": WEBHOOK_URL},
        {"type": "email", "target": "emails", "emails": ["oncall@pattern.pe"]},
        {"type": "email", "target": "all_members"},
    ]
    rule.save()
    return rule


@pytest.fixture
def stored(project, django_capture_on_commit_callbacks):
    """process_event + run the event-stored hooks (alert rules) as a committed request would."""

    def _store(event):
        with django_capture_on_commit_callbacks(execute=True):
            return process_event(project, event)

    return _store


def test_worker_once_sends_all_channels(project, org, configured, stored):
    result = stored(exception_event(environment="staging"))
    with mock.patch("alerts.senders.requests.post", return_value=ok_response()) as post:
        out = StringIO()
        call_command("warden_worker", "--once", stdout=out)
    assert "notifications processed: 1" in out.getvalue()

    notification = Notification.objects.get()
    assert notification.status == "sent" and notification.attempts == 1 and notification.sent_at
    assert notification.rule == configured

    urls = [c.args[0] for c in post.call_args_list]
    assert urls == [SLACK_URL, WEBHOOK_URL]
    for c in post.call_args_list:
        assert c.kwargs["timeout"] == 10
    slack = post.call_args_list[0].kwargs["json"]
    assert "ValueError: boom" in slack["text"] and slack["blocks"]
    assert "staging" in str(slack["blocks"])
    issue_url = f"https://warden.example.com/{org.slug}/{project.slug}/issues/{result.issue_id}"
    webhook = post.call_args_list[1].kwargs["json"]
    assert webhook["event"] == "issue_alert"
    assert webhook["reasons"] == ["first_seen"]
    assert webhook["rule"] == {"id": configured.pk, "name": configured.name}
    assert webhook["url"] == issue_url
    assert webhook["issue"]["shortId"] == "BACKEND-1"
    assert webhook["project"]["slug"] == project.slug
    assert webhook["text"]

    # One email per email action.
    assert len(mail.outbox) == 2
    assert {m.subject for m in mail.outbox} == {"[Warden] Backend · Nuevo error: ValueError: boom"}
    assert mail.outbox[0].to == ["oncall@pattern.pe"]
    assert set(mail.outbox[1].to) == {"owner@pattern.pe", "member@pattern.pe"}
    email = mail.outbox[0]
    assert issue_url in email.body
    assert email.alternatives and "text/html" in email.alternatives[0][1]


def test_regression_subject(project, configured, stored):
    stored(exception_event())
    Issue.objects.update(status="resolved")
    stored(exception_event())
    with mock.patch("alerts.senders.requests.post", return_value=ok_response()):
        process_notifications()
    assert [m.subject for m in mail.outbox][::2] == [
        "[Warden] Backend · Nuevo error: ValueError: boom",
        "[Warden] Backend · Regresión: ValueError: boom",
    ]


def test_failed_channel_is_retried_without_resending_others(project, configured, stored):
    stored(exception_event())
    with mock.patch("alerts.senders.requests.post", side_effect=[ok_response(), ok_response(500)]):
        process_notifications()
    notification = Notification.objects.get()
    assert notification.status == "pending"
    assert notification.attempts == 1
    assert "1:webhook: HTTP 500" in notification.last_error
    assert "SECRET" not in notification.last_error
    assert notification.next_attempt_at > timezone.now()
    assert len(mail.outbox) == 2

    # Not due yet: nothing happens.
    with mock.patch("alerts.senders.requests.post") as post:
        assert process_notifications() == 0
        post.assert_not_called()

    Notification.objects.update(next_attempt_at=timezone.now())
    with mock.patch("alerts.senders.requests.post", return_value=ok_response()) as post:
        process_notifications()
    assert [c.args[0] for c in post.call_args_list] == [WEBHOOK_URL]  # slack already delivered
    assert len(mail.outbox) == 2
    notification.refresh_from_db()
    assert notification.status == "sent" and notification.attempts == 2


def test_gives_up_after_max_attempts(project, configured, stored):
    configured.actions = [{"type": "slack", "url": SLACK_URL}]
    configured.save()
    stored(exception_event())
    for _ in range(MAX_ATTEMPTS):
        Notification.objects.update(next_attempt_at=timezone.now())
        with mock.patch(
            "alerts.senders.requests.post", side_effect=requests.ConnectionError(f"cannot reach {SLACK_URL}")
        ):
            process_notifications()
    notification = Notification.objects.get()
    assert notification.status == "failed"
    assert notification.attempts == MAX_ATTEMPTS
    assert "ConnectionError" in notification.last_error
    assert "SECRET" not in notification.last_error


def test_test_notification_via_api(api, admin_user, org, project, configured):
    url = f"/api/orgs/{org.slug}/projects/{project.slug}/alert-rules/{configured.pk}/test"
    response = api(admin_user).post(url)
    assert response.status_code == 202 and response.json() == {"queued": True}
    with mock.patch("alerts.senders.requests.post", return_value=ok_response()) as post:
        call_command("warden_worker", "--once", stdout=StringIO())
    assert post.call_count == 2
    assert post.call_args_list[1].kwargs["json"]["event"] == "test"
    assert post.call_args_list[1].kwargs["json"]["issue"] is None
    assert configured.name in post.call_args_list[1].kwargs["json"]["text"]
    assert mail.outbox[0].subject == "[Warden] Backend · Notificación de prueba"


def test_test_notification_without_channels_fails(project):
    Notification.objects.create(project=project, kind="test")
    process_notifications()
    notification = Notification.objects.get()
    assert notification.status == "pending" and "canales" in notification.last_error


def test_issue_notification_without_recipients_is_marked_sent(project, stored):
    # Default rule: email to all members, but the organization has no members yet.
    stored(exception_event())
    process_notifications()
    assert Notification.objects.get().status == "sent"
    assert not mail.outbox


def test_retention_cleanup(project, settings):
    settings.EVENT_RETENTION_DAYS = 30
    now = timezone.now()
    old_only = process_event(
        project, exception_event("OldError", "x", frames=[], timestamp=(now - timedelta(days=40)).timestamp())
    )
    mixed_old = process_event(
        project, exception_event("MixedError", "x", frames=[], timestamp=(now - timedelta(days=31)).timestamp())
    )
    mixed_new = process_event(
        project, exception_event("MixedError", "x", frames=[], timestamp=(now - timedelta(days=1)).timestamp())
    )
    fresh = process_event(project, exception_event("FreshError", "x", frames=[]))
    old_notification = Notification.objects.create(project=project, kind="test", status="sent")
    Notification.objects.filter(pk=old_notification.pk).update(created_at=now - timedelta(days=60))

    stats = cleanup()
    assert stats["events"] == 2 and stats["issues"] == 1
    assert not Issue.objects.filter(pk=old_only.issue_id).exists()
    assert Issue.objects.filter(pk=mixed_old.issue_id).exists()
    assert set(Event.objects.values_list("event_id", flat=True)) == {mixed_new.event_id, fresh.event_id}
    assert not Notification.objects.filter(pk=old_notification.pk).exists()


def test_worker_once_runs_cleanup(project):
    process_event(project, exception_event(timestamp=(timezone.now() - timedelta(days=90)).timestamp()))
    out = StringIO()
    call_command("warden_worker", "--once", stdout=out)
    assert "deleted events: 1, issues: 1" in out.getvalue()
    assert not Issue.objects.exists()
