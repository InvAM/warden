from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .metric import SAMPLE_RETENTION
from .models import AlertRule, MetricAlertSample, RuleFireHistory

DEFAULT_RULE_NAME = "Nuevos errores y regresiones"


def create_default_rules(project, user=None) -> AlertRule:
    """Rule created with every new project: email all members on new issues and regressions."""
    return AlertRule.objects.create(
        project=project,
        name=DEFAULT_RULE_NAME,
        match="any",
        conditions=[{"type": "first_seen"}, {"type": "regression"}],
        filters=[],
        actions=[{"type": "email", "target": "all_members"}],
        frequency=0,
        created_by=user,
    )


def legacy_settings_to_rule_fields(alert_settings) -> dict | None:
    """Equivalent AlertRule fields for a per-project `orgs.AlertSettings` row (used by the data migration).

    Returns None when the settings could not deliver anything (no channel configured)."""
    actions = []
    if alert_settings.email_all_members:
        actions.append({"type": "email", "target": "all_members"})
    emails = sorted(
        {e.strip().lower() for e in alert_settings.email_recipients or [] if isinstance(e, str) and e.strip()}
    )
    if emails:
        actions.append({"type": "email", "target": "emails", "emails": emails})
    if alert_settings.slack_webhook_url:
        actions.append({"type": "slack", "url": alert_settings.slack_webhook_url})
    if alert_settings.webhook_url:
        actions.append({"type": "webhook", "url": alert_settings.webhook_url})
    if not actions:
        return None
    conditions = []
    if alert_settings.notify_new_issue:
        conditions.append({"type": "first_seen"})
    if alert_settings.notify_regression:
        conditions.append({"type": "regression"})
    return {
        "name": DEFAULT_RULE_NAME,
        # Both notifications were turned off: keep the channels in a disabled rule.
        "enabled": bool(conditions),
        "match": "any",
        "conditions": conditions or [{"type": "first_seen"}, {"type": "regression"}],
        "filters": [],
        "actions": actions,
        "frequency": 0,
    }


def cleanup_alert_data(now=None) -> dict[str, int]:
    """Periodic retention: fire history older than the event retention, metric samples older than 7 days."""
    now = now or timezone.now()
    fires = RuleFireHistory.objects.filter(fired_at__lt=now - timedelta(days=settings.EVENT_RETENTION_DAYS)).delete()[0]
    samples = MetricAlertSample.objects.filter(at__lt=now - SAMPLE_RETENTION).delete()[0]
    return {"fires": fires, "samples": samples}
