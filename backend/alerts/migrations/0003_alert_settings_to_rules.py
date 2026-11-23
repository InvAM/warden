"""Turn each project's legacy `orgs.AlertSettings` into an equivalent issue alert rule.

- new issue / regression toggles -> `first_seen` / `regression` conditions (match any);
- email to all members, extra recipients, Slack and generic webhook -> one action each;
- settings without any channel delivered nothing: no rule is created for them;
- both toggles off -> the rule is created disabled, so the configured channels are not lost.

Pending legacy notifications (`new_issue` / `regression` / `test`) get the same actions snapshot, so the
worker (which now only delivers `Notification.actions`) still sends them.
"""

from django.db import migrations

RULE_NAME = "Nuevos errores y regresiones"


def _actions(settings_row) -> list[dict]:
    actions = []
    if settings_row.email_all_members:
        actions.append({"type": "email", "target": "all_members"})
    emails = sorted(
        {e.strip().lower() for e in settings_row.email_recipients or [] if isinstance(e, str) and e.strip()}
    )
    if emails:
        actions.append({"type": "email", "target": "emails", "emails": emails})
    if settings_row.slack_webhook_url:
        actions.append({"type": "slack", "url": settings_row.slack_webhook_url})
    if settings_row.webhook_url:
        actions.append({"type": "webhook", "url": settings_row.webhook_url})
    return actions


def forwards(apps, schema_editor):
    try:
        AlertSettings = apps.get_model("orgs", "AlertSettings")
    except LookupError:  # the legacy model was already removed
        return
    AlertRule = apps.get_model("alerts", "AlertRule")
    Notification = apps.get_model("alerts", "Notification")
    for settings_row in AlertSettings.objects.all().iterator():
        actions = _actions(settings_row)
        if not actions:
            continue
        conditions = []
        if settings_row.notify_new_issue:
            conditions.append({"type": "first_seen"})
        if settings_row.notify_regression:
            conditions.append({"type": "regression"})
        AlertRule.objects.create(
            project_id=settings_row.project_id,
            name=RULE_NAME,
            enabled=bool(conditions),
            match="any",
            filter_match="all",
            conditions=conditions or [{"type": "first_seen"}, {"type": "regression"}],
            filters=[],
            actions=actions,
            frequency=0,
        )
        Notification.objects.filter(
            project_id=settings_row.project_id,
            status="pending",
            kind__in=["new_issue", "regression", "test"],
            actions=[],
        ).update(actions=actions)


class Migration(migrations.Migration):
    dependencies = [
        ("alerts", "0002_rules_metric_alerts"),
        ("orgs", "0001_initial"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
