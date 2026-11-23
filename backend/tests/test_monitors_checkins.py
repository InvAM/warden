"""Cron check-in state machine: in_progress -> ok/error, missed, timeout, thresholds and recovery."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from monitors.checkins import CheckInError, detect_missed, detect_timeouts, process_checkin
from monitors.models import (
    CheckIn,
    Monitor,
    MonitorEnvironment,
    MonitorIncident,
    MonitorNotification,
    MonitorStatus,
)

T0 = datetime(2026, 5, 4, 10, 0, tzinfo=UTC)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


@pytest.fixture
def monitor(project):
    return Monitor.objects.create(
        project=project,
        slug="nightly",
        name="Nightly",
        crontab="0 * * * *",
        checkin_margin=5,
        max_runtime=10,
        notify_all_members=True,
    )


def checkin(project, status, minutes, **extra):
    payload = {"monitor_slug": "nightly", "status": status, **extra}
    return process_checkin(project, payload, now=at(minutes))


def env_of(monitor, name="production") -> MonitorEnvironment:
    return MonitorEnvironment.objects.get(monitor=monitor, environment=name)


def test_in_progress_then_ok_closes_same_checkin(project, monitor):
    started = checkin(project, "in_progress", 0, check_in_id="a" * 32)
    env = env_of(monitor)
    assert env.status == "pending" and env.next_checkin == at(60) and env.last_checkin == at(0)
    finished = checkin(project, "ok", 2.5, check_in_id="a" * 32)
    assert finished.pk == started.pk
    finished.refresh_from_db()
    assert finished.status == "ok"
    assert finished.duration == pytest.approx(150)
    assert env_of(monitor).status == "ok"
    assert CheckIn.objects.count() == 1


def test_client_duration_wins_and_finished_checkins_are_immutable(project, monitor):
    checkin(project, "in_progress", 0, check_in_id=str(uuid.UUID("b" * 32)))
    done = checkin(project, "error", 1, check_in_id="b" * 32, duration=42.5)
    assert (done.status, done.duration) == ("error", 42.5)
    again = checkin(project, "ok", 2, check_in_id="b" * 32)
    again.refresh_from_db()
    assert again.status == "error"


def test_without_id_ok_closes_latest_in_progress_else_heartbeat(project, monitor):
    first = checkin(project, "in_progress", 0)
    closed = checkin(project, "ok", 1, check_in_id="00000000-0000-0000-0000-000000000000")
    assert closed.pk == first.pk and closed.status == "ok"
    heartbeat = checkin(project, "ok", 61)
    assert heartbeat.pk != first.pk and heartbeat.duration is None
    latest = checkin(project, "in_progress", 120)
    assert checkin(project, "error", 121, check_in_id="latest").pk == latest.pk


def test_expected_time_is_recorded(project, monitor):
    first = checkin(project, "ok", 0)
    assert first.expected_time is None  # waiting for the first check-in
    second = checkin(project, "ok", 60.2)
    assert second.expected_time == at(60)


def test_environments_are_independent(project, monitor):
    checkin(project, "ok", 0, environment="production")
    checkin(project, "error", 0, environment="staging")
    assert env_of(monitor).status == "ok"
    assert env_of(monitor, "staging").status == "error"
    assert MonitorIncident.objects.filter(monitor_environment__environment="staging").count() == 1


def test_unknown_monitor_and_bad_payloads(project):
    with pytest.raises(CheckInError) as exc:
        process_checkin(project, {"monitor_slug": "nope", "status": "ok"})
    assert exc.value.status == 404
    for payload in (
        {"monitor_slug": "nope", "status": "missed"},
        {"monitor_slug": "", "status": "ok"},
        {"monitor_slug": "x", "status": "ok", "check_in_id": "not-a-uuid"},
        {"monitor_slug": "x", "status": "ok", "duration": -1},
    ):
        with pytest.raises(CheckInError):
            process_checkin(project, payload)


def test_paused_monitor_drops_checkins_and_is_not_missed(project, monitor):
    checkin(project, "ok", 0)
    monitor.status = MonitorStatus.PAUSED
    monitor.save()
    assert checkin(project, "ok", 1) is None
    assert detect_missed(now=at(500)) == 0
    assert CheckIn.objects.count() == 1


def test_missed_checkin_after_margin(project, monitor):
    checkin(project, "ok", 0)  # next expected 11:00, margin 5 min
    assert detect_missed(now=at(64)) == 0
    assert detect_missed(now=at(65)) == 1
    missed = CheckIn.objects.get(status="missed")
    assert missed.expected_time == at(60)
    env = env_of(monitor)
    assert env.status == "missed" and env.next_checkin == at(120)
    assert detect_missed(now=at(66)) == 0  # idempotent


def test_missed_backfill_is_bounded(project, monitor):
    checkin(project, "ok", 0)
    created = detect_missed(now=at(60 * 48))
    assert created == 10
    env = env_of(monitor)
    assert env.next_checkin > at(60 * 48)


def test_in_progress_counts_as_arrived(project, monitor):
    checkin(project, "ok", 0)
    checkin(project, "in_progress", 60)
    assert detect_missed(now=at(66)) == 0


def test_timeout_after_max_runtime(project, monitor):
    started = checkin(project, "in_progress", 0)
    assert detect_timeouts(now=at(9)) == 0
    assert detect_timeouts(now=at(10.5)) == 1
    started.refresh_from_db()
    assert started.status == "timeout"
    assert env_of(monitor).status == "timeout"
    # A late result only records the duration.
    late = checkin(project, "ok", 12, check_in_id=started.check_in_id.hex)
    late.refresh_from_db()
    assert late.status == "timeout" and late.duration == pytest.approx(720)


def test_failure_threshold_opens_one_incident_and_notifies_once(project, monitor):
    monitor.failure_issue_threshold = 3
    monitor.save()
    checkin(project, "ok", 0)
    checkin(project, "error", 60)
    checkin(project, "error", 120)
    assert not MonitorIncident.objects.exists()
    checkin(project, "error", 180)
    incident = MonitorIncident.objects.get()
    assert incident.started_at == at(60) and incident.resolved_at is None
    checkin(project, "error", 240)
    assert MonitorIncident.objects.count() == 1
    assert list(MonitorNotification.objects.values_list("kind", flat=True)) == ["cron_failure"]


def test_mixed_failures_count_and_ok_breaks_the_streak(project, monitor):
    monitor.failure_issue_threshold = 2
    monitor.save()
    checkin(project, "error", 0)
    checkin(project, "ok", 60)
    checkin(project, "error", 120)
    assert not MonitorIncident.objects.exists()
    detect_missed(now=at(185))  # missed at 13:00 -> error + missed = 2 failures
    incident = MonitorIncident.objects.get()
    assert incident.failure_status == "missed"


def test_recovery_threshold(project, monitor):
    monitor.recovery_threshold = 2
    monitor.save()
    checkin(project, "error", 0)
    incident = MonitorIncident.objects.get()
    checkin(project, "ok", 60)
    incident.refresh_from_db()
    assert incident.resolved_at is None
    checkin(project, "ok", 120)
    incident.refresh_from_db()
    assert incident.resolved_at == at(120)
    kinds = list(MonitorNotification.objects.order_by("id").values_list("kind", flat=True))
    assert kinds == ["cron_failure", "cron_recovery"]
    # A new failure opens a new incident.
    checkin(project, "error", 180)
    assert MonitorIncident.objects.filter(resolved_at__isnull=True).count() == 1


def test_timeout_counts_as_failure_for_thresholds(project, monitor):
    checkin(project, "in_progress", 0)
    detect_timeouts(now=at(11))
    assert MonitorIncident.objects.get().failure_status == "timeout"


def test_muted_monitor_opens_incidents_without_notifying(project, monitor):
    monitor.muted = True
    monitor.save()
    checkin(project, "error", 0)
    assert MonitorIncident.objects.count() == 1
    assert not MonitorNotification.objects.exists()


def test_monitor_without_channels_does_not_queue(project, monitor):
    monitor.notify_all_members = False
    monitor.save()
    checkin(project, "error", 0)
    assert MonitorIncident.objects.count() == 1
    assert not MonitorNotification.objects.exists()


def test_interval_monitor_expectations(project):
    Monitor.objects.create(
        project=project, slug="every-2h", name="x", schedule_type="interval", interval_value=2, interval_unit="hour"
    )
    process_checkin(project, {"monitor_slug": "every-2h", "status": "ok"}, now=at(0))
    env = MonitorEnvironment.objects.get(monitor__slug="every-2h")
    assert env.next_checkin == at(120)
    process_checkin(project, {"monitor_slug": "every-2h", "status": "ok"}, now=at(100))
    env.refresh_from_db()
    assert env.next_checkin == at(220)


def test_late_timeout_does_not_override_a_newer_run(project, monitor):
    checkin(project, "in_progress", 0)  # never finishes
    checkin(project, "ok", 60, check_in_id="3" * 32)  # next run reports fine
    assert detect_timeouts(now=at(70)) == 1  # e.g. the worker was down for a while
    assert CheckIn.objects.filter(status="timeout").count() == 1
    assert env_of(monitor).status == "ok"
    assert not MonitorIncident.objects.exists()


def test_overlapping_runs_close_out_of_order(project, monitor):
    checkin(project, "in_progress", 0, check_in_id="1" * 32)
    checkin(project, "in_progress", 60, check_in_id="2" * 32)
    checkin(project, "error", 61, check_in_id="2" * 32)
    checkin(project, "ok", 62, check_in_id="1" * 32)  # the older run finishes last
    assert env_of(monitor).status == "error"
    assert MonitorIncident.objects.filter(resolved_at__isnull=True).count() == 1
