"""Monitor notifications: recipients, channels (email / Slack / webhook), retries and the worker job."""

from datetime import UTC, datetime, timedelta

import pytest
from django.core import mail
from django.core.management import call_command
from django.utils import timezone

from alerts.senders import DeliveryError
from monitors import jobs, notify
from monitors.checkins import process_checkin
from monitors.models import CheckIn, Monitor, MonitorNotification, UptimeCheck, UptimeMonitor
from monitors.notify import email_recipients, process_notifications
from monitors.uptime import CheckResult, record_result


@pytest.fixture
def monitor(project):
    return Monitor.objects.create(project=project, slug="etl", name="ETL nocturno", crontab="0 2 * * *")


@pytest.fixture
def posted(monkeypatch):
    calls = []
    monkeypatch.setattr(notify, "post_json", lambda url, payload: calls.append((url, payload)))
    return calls


def fail(project_monitor_slug="etl", project=None):
    return process_checkin(project, {"monitor_slug": project_monitor_slug, "status": "error", "environment": "prod"})


def test_recipients(monitor, owner, admin_user, member, outsider):
    assert email_recipients(monitor) == []
    monitor.notify_user_ids = [member.pk, outsider.pk]  # outsiders are never mailed
    assert email_recipients(monitor) == ["member@pattern.pe"]
    monitor.owner = admin_user
    assert email_recipients(monitor) == ["admin@pattern.pe", "member@pattern.pe"]
    monitor.notify_all_members = True
    assert email_recipients(monitor) == ["admin@pattern.pe", "member@pattern.pe", "owner@pattern.pe"]
    member.is_active = False
    member.save()
    assert "member@pattern.pe" not in email_recipients(monitor)


def test_cron_failure_and_recovery_are_delivered_on_every_channel(project, monitor, member, posted):
    monitor.notify_user_ids = [member.pk]
    monitor.slack_webhook_url = "https://hooks.slack.com/services/T/B/x"
    monitor.webhook_url = "https://example.com/hook"
    monitor.save()
    fail(project=project)
    assert process_notifications() == 1
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == ["member@pattern.pe"]
    assert "Cron fallando: ETL nocturno (prod)" in message.subject
    assert "https://warden.example.com/pattern/backend/crons/etl" in message.body
    slack_url, slack = posted[0]
    assert slack_url.startswith("https://hooks.slack.com")
    assert any(b["type"] == "section" and "fields" in b for b in slack["blocks"])
    hook_url, hook = posted[1]
    assert hook_url == "https://example.com/hook"
    assert hook["event"] == "cron_failure"
    assert hook["monitor"]["slug"] == "etl" and hook["monitor"]["environment"] == "prod"
    assert hook["incident"]["resolvedAt"] is None
    assert MonitorNotification.objects.get().status == "sent"

    process_checkin(project, {"monitor_slug": "etl", "status": "ok", "environment": "prod"})
    process_notifications()
    assert "Cron recuperado" in mail.outbox[1].subject
    assert posted[-1][1]["event"] == "cron_recovery"


def test_retries_with_backoff_and_no_duplicate_channels(project, monitor, member, monkeypatch):
    monitor.notify_user_ids = [member.pk]
    monitor.webhook_url = "https://example.com/hook"
    monitor.save()
    attempts = []

    def flaky(url, payload):
        attempts.append(url)
        raise DeliveryError("HTTP 502")

    monkeypatch.setattr(notify, "post_json", flaky)
    fail(project=project)
    process_notifications()
    notification = MonitorNotification.objects.get()
    assert notification.status == "pending" and notification.attempts == 1
    assert notification.delivered_channels == ["email"]
    assert "webhook: HTTP 502" in notification.last_error
    assert notification.next_attempt_at > timezone.now() + timedelta(seconds=20)
    assert process_notifications() == 0  # not due yet

    for _ in range(4):
        MonitorNotification.objects.update(next_attempt_at=timezone.now())
        process_notifications()
    notification.refresh_from_db()
    assert notification.status == "failed" and notification.attempts == 5
    assert len(mail.outbox) == 1  # email was delivered once
    assert len(attempts) == 5


def test_test_notification_requires_channels(project, monitor):
    notify.queue_test(monitor)
    process_notifications()
    notification = MonitorNotification.objects.get()
    assert "No hay canales" in notification.last_error


def test_uptime_notifications(project, member, posted):
    monitor = UptimeMonitor.objects.create(
        project=project, name="Web", url="https://pattern.pe", notify_user_ids=[member.pk]
    )
    now = timezone.now()
    record_result(monitor, CheckResult("down", None, 1000, "Tiempo de espera agotado al conectar."), now)
    record_result(monitor, CheckResult("up", 200, 120), now + timedelta(minutes=3))
    process_notifications()
    subjects = [m.subject for m in mail.outbox]
    assert subjects == ["[Warden] Backend · Caído: Web", "[Warden] Backend · Recuperado: Web"]
    assert "Tiempo caído: 3 min 0 s" in mail.outbox[1].body


def test_worker_runs_monitor_jobs(project, monitor, member):
    monitor.notify_user_ids = [member.pk]
    monitor.schedule_type, monitor.interval_value, monitor.interval_unit = "interval", 1, "day"
    monitor.save()
    process_checkin(project, {"monitor_slug": "etl", "status": "in_progress"}, now=timezone.now() - timedelta(hours=2))
    call_command("warden_worker", "--once")
    assert CheckIn.objects.get().status == "timeout"
    assert MonitorNotification.objects.get().status == "sent"
    assert len(mail.outbox) == 1


def test_retention(project, monitor, settings):
    settings.WARDEN_MONITORS_RETENTION_DAYS = 30
    old = timezone.now() - timedelta(days=31)
    process_checkin(project, {"monitor_slug": "etl", "status": "ok", "check_in_id": "1" * 32}, now=old)
    process_checkin(project, {"monitor_slug": "etl", "status": "in_progress", "check_in_id": "2" * 32}, now=old)
    process_checkin(project, {"monitor_slug": "etl", "status": "ok", "check_in_id": "3" * 32})
    uptime_monitor = UptimeMonitor.objects.create(project=project, name="Web", url="https://pattern.pe")
    UptimeCheck.objects.create(monitor=uptime_monitor, status="up", checked_at=old)
    UptimeCheck.objects.create(monitor=uptime_monitor, status="up")
    stats = jobs.retention()
    assert stats["checkins"] == 1 and stats["uptimeChecks"] == 1
    # In-progress check-ins are kept so they can still time out.
    assert sorted(CheckIn.objects.values_list("status", flat=True)) == ["in_progress", "ok"]
    assert jobs.retention() == {
        "checkins": 0,
        "incidents": 0,
        "uptimeChecks": 0,
        "uptimeIncidents": 0,
        "notifications": 0,
    }
    assert UptimeCheck.objects.count() == 1


def test_message_snapshot_is_stable(project, monitor, member):
    monitor.notify_user_ids = [member.pk]
    monitor.save()
    fail(project=project)
    notification = MonitorNotification.objects.get()
    monitor.name = "Renombrado"
    monitor.save()
    process_notifications()
    assert "ETL nocturno" in mail.outbox[0].subject
    assert notification.message["details"][0] == ["Proyecto", "Backend"]
    assert datetime.fromisoformat(notification.message["incident"]["startedAt"]).tzinfo == UTC
