"""Metric alerts: periodic evaluation (every minute) and the incident state machine.

States: ok -> warning / critical (incident opened) -> ... -> ok (incident resolved).

For `above` alerts the value triggers critical when `value > critical`, warning when `value > warning`.
With a `resolve` threshold the incident is resolved only once `value < resolve` (hysteresis: between the
resolve and the trigger thresholds the current state is kept); without it, it resolves as soon as the
value stops triggering. `below` alerts mirror every comparison. Every state change is stored as an
incident activity and notifies through the alert's actions.
"""

import logging
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from issues.models import Event, IssueStatus

from .models import (
    AI_AGGREGATES,
    IncidentActivityKind,
    MetricAggregate,
    MetricAlert,
    MetricAlertSample,
    MetricIncident,
    MetricIncidentActivity,
    MetricStatus,
    Notification,
    NotificationKind,
    ThresholdType,
)

logger = logging.getLogger("warden.alerts")

EVALUATE_EVERY_SECONDS = 60
SAMPLE_RETENTION = timedelta(days=7)


def compute_value(alert: MetricAlert, now: datetime) -> float:
    if alert.aggregate in AI_AGGREGATES:
        from performance.alerting import ai_metric

        start = now - timedelta(minutes=alert.time_window)
        return ai_metric(alert.project_id, alert.aggregate, start, now, alert.environment, alert.agent)
    events = Event.objects.filter(
        project_id=alert.project_id, timestamp__gt=now - timedelta(minutes=alert.time_window), timestamp__lte=now
    )
    if alert.environment:
        events = events.filter(environment=alert.environment)
    if alert.level:
        events = events.filter(level=alert.level)
    if alert.unresolved_only:
        events = events.filter(issue__status=IssueStatus.UNRESOLVED)
    if alert.aggregate == MetricAggregate.UNIQUE_USERS:
        return float(events.exclude(user_key="").values("user_key").distinct().count())
    return float(events.count())


def _crosses(alert: MetricAlert, value: float, threshold: float | None) -> bool:
    if threshold is None:
        return False
    return value > threshold if alert.threshold_type == ThresholdType.ABOVE else value < threshold


def _resolved(alert: MetricAlert, value: float) -> bool:
    if alert.resolve_threshold is None:
        return not _crosses(alert, value, alert.warning_threshold) and not _crosses(
            alert, value, alert.critical_threshold
        )
    if alert.threshold_type == ThresholdType.ABOVE:
        return value < alert.resolve_threshold
    return value > alert.resolve_threshold


def next_status(alert: MetricAlert, value: float) -> str:
    """Pure state transition from `alert.status` given the new value."""
    if _crosses(alert, value, alert.critical_threshold):
        return MetricStatus.CRITICAL
    if _crosses(alert, value, alert.warning_threshold):
        return MetricStatus.WARNING
    if alert.status == MetricStatus.OK:
        return MetricStatus.OK
    if _resolved(alert, value):
        return MetricStatus.OK
    # Hysteresis band: keep the incident open. A critical incident whose value is no longer above the
    # critical threshold de-escalates to warning only if a warning threshold exists.
    if alert.status == MetricStatus.CRITICAL and alert.warning_threshold is not None:
        return MetricStatus.WARNING
    return alert.status


def _notify(alert: MetricAlert, incident: MetricIncident, status: str, value: float, now: datetime) -> None:
    if not alert.actions:
        return
    Notification.objects.create(
        project_id=alert.project_id,
        kind=NotificationKind.METRIC_ALERT,
        metric_alert=alert,
        incident=incident,
        actions=alert.actions,
        payload={
            "alertId": alert.pk,
            "alertName": alert.name,
            "status": status,
            "value": value,
            "aggregate": alert.aggregate,
            "timeWindow": alert.time_window,
            "thresholdType": alert.threshold_type,
            "criticalThreshold": alert.critical_threshold,
            "warningThreshold": alert.warning_threshold,
            "resolveThreshold": alert.resolve_threshold,
            "environment": alert.environment,
            "agent": alert.agent,
            "at": now.isoformat(),
        },
    )


def evaluate_alert(alert: MetricAlert, now: datetime | None = None) -> str:
    """Evaluate one alert, apply the state transition and return the new status."""
    now = now or timezone.now()
    value = compute_value(alert, now)
    with transaction.atomic():
        alert = MetricAlert.objects.select_for_update().get(pk=alert.pk)
        previous = alert.status
        status = next_status(alert, value)
        MetricAlertSample.objects.create(alert=alert, at=now, value=value)
        incident = alert.incidents.filter(resolved_at__isnull=True).first()
        if status != previous:
            if previous == MetricStatus.OK or incident is None:
                incident = MetricIncident.objects.create(alert=alert, severity=status, started_at=now, peak_value=value)
            if status == MetricStatus.OK:
                incident.resolved_at = now
                kind = IncidentActivityKind.RESOLVED
            else:
                incident.severity = status
                kind = (
                    IncidentActivityKind.CRITICAL if status == MetricStatus.CRITICAL else IncidentActivityKind.WARNING
                )
            MetricIncidentActivity.objects.create(incident=incident, kind=kind, value=value, at=now)
            _notify(alert, incident, status, value, now)
        if incident is not None:
            worst = max if alert.threshold_type == ThresholdType.ABOVE else min
            incident.peak_value = worst(incident.peak_value, value)
            incident.save()
        alert.status = status
        alert.last_value = value
        alert.last_evaluated_at = now
        alert.save(update_fields=["status", "last_value", "last_evaluated_at"])
    if status != previous:
        logger.info("metric alert %s: %s -> %s (value %s)", alert.pk, previous, status, value)
    return status


def evaluate_metric_alerts(now: datetime | None = None) -> int:
    """Periodic job: evaluate every enabled metric alert. Returns how many were evaluated."""
    now = now or timezone.now()
    count = 0
    for alert in MetricAlert.objects.filter(enabled=True).order_by("id"):
        try:
            evaluate_alert(alert, now)
            count += 1
        except Exception:
            logger.exception("metric alert %s evaluation failed", alert.pk)
    return count


def close_open_incidents(alert: MetricAlert, now: datetime | None = None) -> None:
    """When an alert is disabled or its thresholds change, resolve its open incident silently."""
    now = now or timezone.now()
    for incident in alert.incidents.filter(resolved_at__isnull=True):
        incident.resolved_at = now
        incident.save(update_fields=["resolved_at"])
        MetricIncidentActivity.objects.create(
            incident=incident, kind=IncidentActivityKind.RESOLVED, value=alert.last_value or 0, at=now
        )
    if alert.status != MetricStatus.OK:
        alert.status = MetricStatus.OK
        alert.save(update_fields=["status"])
