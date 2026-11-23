"""Alerting feature: metric alerts (aggregation, incident state machine, periodic job)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from alerts import metric
from alerts.models import MetricAlert, MetricAlertSample, MetricIncident, Notification
from alerts.services import cleanup_alert_data
from ingest.processing import process_event
from issues.models import Issue
from warden import periodic

from .conftest import exception_event

ACTIONS = [{"type": "webhook", "url": "https://hooks.example.com/metric"}]


@pytest.fixture
def make_alert(project):
    def _make(**fields):
        defaults = {
            "name": "Muchos errores",
            "critical_threshold": 10,
            "time_window": 5,
            "actions": ACTIONS,
        }
        defaults.update(fields)
        return MetricAlert.objects.create(project=project, **defaults)

    return _make


def run(alert, value, monkeypatch, now=None):
    monkeypatch.setattr(metric, "compute_value", lambda a, n: float(value))
    status = metric.evaluate_alert(alert, now)
    alert.refresh_from_db()
    assert alert.status == status
    return status


def activities(alert):
    return [
        (a.kind, a.value)
        for incident in alert.incidents.order_by("started_at", "id")
        for a in incident.activities.order_by("at", "id")
    ]


def notified(alert):
    return [n.payload["status"] for n in Notification.objects.filter(metric_alert=alert).order_by("id")]


# --- aggregation ------------------------------------------------------------------------------


def test_count_and_unique_users_with_query(project, make_alert):
    for i in range(3):
        process_event(project, exception_event(environment="production", user={"id": f"u{i % 2}"}))
    process_event(project, exception_event("Other", "x", frames=[], environment="staging", level="warning"))
    process_event(project, exception_event(timestamp=(timezone.now() - timedelta(minutes=10)).timestamp()))

    now = timezone.now()
    alert = make_alert(time_window=5)
    assert metric.compute_value(alert, now) == 4
    alert.environment = "production"
    assert metric.compute_value(alert, now) == 3
    alert.aggregate = "count_unique_users"
    assert metric.compute_value(alert, now) == 2
    alert.environment, alert.aggregate, alert.level = "", "count", "warning"
    assert metric.compute_value(alert, now) == 1
    alert.time_window, alert.level = 15, ""
    assert metric.compute_value(alert, now) == 5


def test_unresolved_only(project, make_alert):
    process_event(project, exception_event())
    process_event(project, exception_event("Other", "x", frames=[]))
    Issue.objects.filter(title__startswith="Other").update(status="resolved")
    alert = make_alert(unresolved_only=True)
    assert metric.compute_value(alert, timezone.now()) == 1


# --- state machine ----------------------------------------------------------------------------


def test_above_critical_opens_and_resolves(make_alert, monkeypatch):
    alert = make_alert(critical_threshold=10)
    assert run(alert, 5, monkeypatch) == "ok"
    assert not alert.incidents.exists()
    assert run(alert, 10, monkeypatch) == "ok"  # not strictly above
    assert run(alert, 11, monkeypatch) == "critical"
    incident = alert.incidents.get()
    assert incident.is_open and incident.severity == "critical" and incident.peak_value == 11
    assert run(alert, 30, monkeypatch) == "critical"
    assert run(alert, 2, monkeypatch) == "ok"
    incident.refresh_from_db()
    assert incident.resolved_at is not None and incident.peak_value == 30
    assert activities(alert) == [("critical", 11), ("resolved", 2)]
    assert notified(alert) == ["critical", "ok"]
    assert alert.last_value == 2 and alert.last_evaluated_at
    assert MetricAlertSample.objects.filter(alert=alert).count() == 5


def test_warning_escalation_and_deescalation(make_alert, monkeypatch):
    alert = make_alert(critical_threshold=100, warning_threshold=50)
    assert run(alert, 60, monkeypatch) == "warning"
    assert run(alert, 70, monkeypatch) == "warning"  # no change, no notification
    assert run(alert, 150, monkeypatch) == "critical"
    assert run(alert, 80, monkeypatch) == "warning"
    assert run(alert, 10, monkeypatch) == "ok"
    assert alert.incidents.count() == 1
    assert activities(alert) == [("warning", 60), ("critical", 150), ("warning", 80), ("resolved", 10)]
    assert notified(alert) == ["warning", "critical", "warning", "ok"]
    incident = alert.incidents.get()
    assert incident.severity == "warning" and incident.peak_value == 150


def test_resolve_threshold_hysteresis(make_alert, monkeypatch):
    alert = make_alert(critical_threshold=100, resolve_threshold=40)
    assert run(alert, 120, monkeypatch) == "critical"
    assert run(alert, 60, monkeypatch) == "critical"  # between resolve and critical: stays open
    assert run(alert, 40, monkeypatch) == "critical"  # not strictly below
    assert run(alert, 39, monkeypatch) == "ok"
    assert notified(alert) == ["critical", "ok"]


def test_resolve_threshold_with_warning(make_alert, monkeypatch):
    alert = make_alert(critical_threshold=100, warning_threshold=50, resolve_threshold=20)
    assert run(alert, 120, monkeypatch) == "critical"
    assert run(alert, 30, monkeypatch) == "warning"  # de-escalates but stays open
    assert run(alert, 10, monkeypatch) == "ok"


def test_below_thresholds(make_alert, monkeypatch):
    alert = make_alert(threshold_type="below", critical_threshold=5, warning_threshold=10, resolve_threshold=20)
    assert run(alert, 50, monkeypatch) == "ok"
    assert run(alert, 8, monkeypatch) == "warning"
    assert run(alert, 1, monkeypatch) == "critical"
    assert run(alert, 15, monkeypatch) == "warning"  # above critical, below resolve
    assert run(alert, 21, monkeypatch) == "ok"
    incident = alert.incidents.get()
    assert incident.peak_value == 1  # lowest value for "below" alerts
    assert notified(alert) == ["warning", "critical", "warning", "ok"]


def test_new_incident_after_resolution(make_alert, monkeypatch):
    alert = make_alert(critical_threshold=1)
    run(alert, 5, monkeypatch)
    run(alert, 0, monkeypatch)
    run(alert, 3, monkeypatch)
    assert alert.incidents.count() == 2
    assert alert.incidents.filter(resolved_at__isnull=True).count() == 1


def test_no_actions_no_notifications(make_alert, monkeypatch):
    alert = make_alert(actions=[])
    run(alert, 50, monkeypatch)
    assert alert.incidents.count() == 1
    assert not Notification.objects.exists()


def test_close_open_incidents(make_alert, monkeypatch):
    alert = make_alert()
    run(alert, 50, monkeypatch)
    metric.close_open_incidents(alert)
    alert.refresh_from_db()
    assert alert.status == "ok"
    assert MetricIncident.objects.get().resolved_at is not None
    assert notified(alert) == ["critical"]  # silently


# --- periodic job -----------------------------------------------------------------------------


def test_periodic_jobs_are_registered():
    names = {job.name: job.every_seconds for job in periodic.jobs()}
    assert names["alerts.metric_alerts"] == 60
    assert "alerts.retention" in names
    assert "filters.retention" in names


def test_evaluate_metric_alerts_job(project, make_alert):
    for _ in range(3):
        process_event(project, exception_event())
    firing = make_alert(name="firing", critical_threshold=2)
    quiet = make_alert(name="quiet", critical_threshold=50)
    disabled = make_alert(name="off", critical_threshold=0, enabled=False)
    assert metric.evaluate_metric_alerts() == 2
    for alert in (firing, quiet, disabled):
        alert.refresh_from_db()
    assert (firing.status, quiet.status, disabled.status) == ("critical", "ok", "ok")
    assert disabled.last_evaluated_at is None


def test_job_survives_failing_alert(make_alert, monkeypatch):
    make_alert(name="a")
    make_alert(name="b")
    calls = []

    def flaky(alert, now=None):
        calls.append(alert.name)
        if alert.name == "a":
            raise RuntimeError("boom")
        return "ok"

    monkeypatch.setattr(metric, "evaluate_alert", flaky)
    assert metric.evaluate_metric_alerts() == 1
    assert calls == ["a", "b"]


def test_retention(make_alert, project, monkeypatch):
    alert = make_alert()
    old = timezone.now() - timedelta(days=8)
    run(alert, 1, monkeypatch, now=old)
    run(alert, 1, monkeypatch)
    stats = cleanup_alert_data()
    assert stats["samples"] == 1
    assert MetricAlertSample.objects.count() == 1
