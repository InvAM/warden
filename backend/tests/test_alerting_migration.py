"""Alerting feature: data migration from the legacy per-project AlertSettings to alert rules."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("alerts", "0002_rules_metric_alerts")]
AFTER = [("alerts", "0003_alert_settings_to_rules")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    # Other apps stay at their latest migration, so models of the old state match the real tables
    # (e.g. columns later features added to `orgs`).
    apps = {app for app, _ in targets}
    targets = targets + [node for node in executor.loader.graph.leaf_nodes() if node[0] not in apps]
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.mark.django_db(transaction=True)
def test_alert_settings_become_rules():
    old = _migrate(BEFORE)
    try:
        Organization = old.get_model("orgs", "Organization")
        Project = old.get_model("orgs", "Project")
        AlertSettings = old.get_model("orgs", "AlertSettings")
        Notification = old.get_model("alerts", "Notification")
        org = Organization.objects.create(name="Pattern", slug="pattern")

        def project(slug, **settings):
            p = Project.objects.create(organization=org, name=slug, slug=slug, platform="python")
            AlertSettings.objects.create(project=p, **settings)
            return p

        full = project(
            "full",
            notify_new_issue=True,
            notify_regression=False,
            email_all_members=True,
            email_recipients=["Ops@Pattern.pe", " ", "ops@pattern.pe", "dev@pattern.pe"],
            slack_webhook_url="https://hooks.slack.com/services/X",
            webhook_url="https://hooks.example.com/y",
        )
        silent = project("silent")  # defaults: notifications on, but no channel
        muted = project("muted", notify_new_issue=False, notify_regression=False, webhook_url="https://h.example.com/z")
        pending = Notification.objects.create(project=full, kind="new_issue", status="pending")
        sent = Notification.objects.create(project=full, kind="regression", status="sent")
        legacy_test = Notification.objects.create(project=muted, kind="test", status="pending")

        new = _migrate(AFTER)
        AlertRule = new.get_model("alerts", "AlertRule")
        Notification = new.get_model("alerts", "Notification")

        rule = AlertRule.objects.get(project_id=full.pk)
        assert rule.name == "Nuevos errores y regresiones"
        assert rule.enabled is True and rule.match == "any" and rule.frequency == 0
        assert rule.conditions == [{"type": "first_seen"}]
        assert rule.filters == []
        assert rule.actions == [
            {"type": "email", "target": "all_members"},
            {"type": "email", "target": "emails", "emails": ["dev@pattern.pe", "ops@pattern.pe"]},
            {"type": "slack", "url": "https://hooks.slack.com/services/X"},
            {"type": "webhook", "url": "https://hooks.example.com/y"},
        ]
        assert not AlertRule.objects.filter(project_id=silent.pk).exists()
        muted_rule = AlertRule.objects.get(project_id=muted.pk)
        assert muted_rule.enabled is False
        assert muted_rule.conditions == [{"type": "first_seen"}, {"type": "regression"}]
        assert muted_rule.actions == [{"type": "webhook", "url": "https://h.example.com/z"}]

        assert Notification.objects.get(pk=pending.pk).actions == rule.actions
        assert Notification.objects.get(pk=sent.pk).actions == []
        assert Notification.objects.get(pk=legacy_test.pk).actions == muted_rule.actions
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
def test_migrated_legacy_notification_is_delivered(project, owner):
    """A legacy `new_issue` row with an actions snapshot is delivered by the new worker."""
    from unittest import mock

    from django.core import mail

    from alerts.models import Notification
    from alerts.worker import process_notifications
    from ingest.processing import process_event

    from .conftest import exception_event

    result = process_event(project, exception_event())
    Notification.objects.all().delete()
    Notification.objects.create(
        project=project,
        issue_id=result.issue_id,
        kind="new_issue",
        actions=[{"type": "email", "target": "all_members"}],
    )
    with mock.patch("alerts.senders.requests.post"):
        process_notifications()
    assert mail.outbox[0].subject == "[Warden] Backend · Nuevo error: ValueError: boom"
