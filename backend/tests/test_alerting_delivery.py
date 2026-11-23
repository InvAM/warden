"""Alerting feature: worker delivery of rule / metric / test notifications through every channel."""

from unittest import mock

import pytest
from django.core import mail

from alerts.models import MetricAlert, MetricIncident, Notification
from alerts.worker import process_notifications
from ingest.processing import process_event
from orgs.models import Membership, Role

from .conftest import exception_event

HOOK = "https://hooks.example.com/SECRET"


def ok(status=200):
    response = mock.Mock()
    response.status_code = status
    return response


@pytest.fixture
def issue_notification(project, owner, member):
    def _make(actions, reasons=("event_frequency",)):
        result = process_event(project, exception_event(environment="production", level="warning"))
        return Notification.objects.create(
            project=project,
            issue_id=result.issue_id,
            kind="issue_alert",
            actions=actions,
            payload={"ruleId": 7, "ruleName": "Pagos", "reasons": list(reasons), "environment": "production"},
        )

    return _make


def deliver(**post_kwargs):
    with mock.patch("alerts.senders.requests.post", **({"return_value": ok()} | post_kwargs)) as post:
        process_notifications()
    return post


def test_slack(issue_notification):
    issue_notification([{"type": "slack", "url": HOOK}])
    post = deliver()
    payload = post.call_args.kwargs["json"]
    assert post.call_args.args[0] == HOOK
    assert payload["text"].startswith("[Warden] Backend · Frecuencia alta: ValueError: boom")
    fields = str(payload["blocks"])
    assert "Pagos" in fields and "production" in fields and "BACKEND-1" in fields
    assert payload["blocks"][-1]["elements"][0]["url"].endswith("/pattern/backend/issues/1")


def test_generic_webhook(issue_notification):
    issue_notification([{"type": "webhook", "url": HOOK}], reasons=["first_seen", "event_frequency"])
    payload = deliver().call_args.kwargs["json"]
    assert payload["event"] == "issue_alert"
    assert payload["rule"] == {"id": 7, "name": "Pagos"}
    assert payload["reasons"] == ["first_seen", "event_frequency"]
    assert payload["issue"]["shortId"] == "BACKEND-1" and payload["issue"]["level"] == "warning"
    assert payload["text"].startswith("[Warden] Backend · Nuevo error:")


def test_teams_adaptive_card(issue_notification):
    issue_notification([{"type": "teams", "url": HOOK, "format": "adaptive"}])
    payload = deliver().call_args.kwargs["json"]
    assert payload["type"] == "message"
    attachment = payload["attachments"][0]
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    card = attachment["content"]
    assert card["type"] == "AdaptiveCard" and card["version"]
    assert card["body"][0]["text"] == "Frecuencia alta: ValueError: boom"
    assert card["body"][0]["color"] == "warning"  # warning-level issue
    assert {"title": "Regla", "value": "Pagos"} in card["body"][1]["facts"]
    assert card["actions"][0]["type"] == "Action.OpenUrl" and "/issues/" in card["actions"][0]["url"]


def test_teams_message_card(issue_notification):
    issue_notification([{"type": "teams", "url": HOOK, "format": "messagecard"}])
    payload = deliver().call_args.kwargs["json"]
    assert payload["@type"] == "MessageCard"
    assert payload["themeColor"] == "D98E04"
    assert payload["title"] == "Frecuencia alta: ValueError: boom"
    assert {"name": "Entorno", "value": "production"} in payload["sections"][0]["facts"]
    assert payload["potentialAction"][0]["targets"][0]["uri"].endswith("/issues/1")


def test_discord(issue_notification):
    issue_notification([{"type": "discord", "url": HOOK}])
    payload = deliver().call_args.kwargs["json"]
    assert payload["username"] == "Warden"
    assert payload["allowed_mentions"] == {"parse": []}
    embed = payload["embeds"][0]
    assert embed["title"] == "Frecuencia alta: ValueError: boom"
    assert embed["color"] == 0xD98E04
    assert embed["url"].endswith("/issues/1")
    assert {"name": "Regla", "value": "Pagos", "inline": True} in embed["fields"]


def test_email_targets(issue_notification, org, member, make_user):
    inactive = make_user("gone@pattern.pe")
    inactive.is_active = False
    inactive.save()
    Membership.objects.create(organization=org, user=inactive, role=Role.MEMBER)
    issue_notification(
        [
            {"type": "email", "target": "all_members"},
            {"type": "email", "target": "members", "userIds": [member.pk, 999]},
            {"type": "email", "target": "emails", "emails": ["oncall@pattern.pe"]},
        ]
    )
    deliver()
    assert [sorted(m.to) for m in mail.outbox] == [
        ["member@pattern.pe", "owner@pattern.pe"],
        ["member@pattern.pe"],
        ["oncall@pattern.pe"],
    ]
    email = mail.outbox[0]
    assert email.subject == "[Warden] Backend · Frecuencia alta: ValueError: boom"
    assert "Regla: Pagos" in email.body and "Entorno: production" in email.body
    html = email.alternatives[0][0]
    assert "Pagos" in html and "#D98E04" in html


def test_member_removed_after_queueing_gets_nothing(issue_notification, member):
    issue_notification([{"type": "email", "target": "members", "userIds": [member.pk]}])
    Membership.objects.filter(user=member).delete()
    deliver()
    assert not mail.outbox
    assert Notification.objects.get().status == "sent"


def test_actions_snapshot_is_used(project, issue_notification, owner):
    """Editing the rule after queueing does not change what is delivered."""
    notification = issue_notification([{"type": "webhook", "url": HOOK}])
    rule = project.alert_rules.get()
    notification.rule = rule
    notification.save()
    rule.actions = [{"type": "slack", "url": "https://hooks.slack.com/other"}]
    rule.save()
    rule.delete()
    post = deliver()
    assert [c.args[0] for c in post.call_args_list] == [HOOK]


def test_partial_failure_and_retry(issue_notification):
    issue_notification([{"type": "discord", "url": HOOK}, {"type": "teams", "url": HOOK + "2"}])
    deliver(side_effect=[ok(204), ok(400)])
    notification = Notification.objects.get()
    assert notification.status == "pending"
    assert notification.delivered_channels == ["0:discord"]
    assert notification.last_error == "1:teams: HTTP 400"


@pytest.mark.parametrize(
    ("status", "label", "color"),
    [("critical", "Crítico", "E5484D"), ("warning", "Advertencia", "D98E04"), ("ok", "Resuelto", "00C26F")],
)
def test_metric_alert_messages(project, owner, status, label, color):
    alert = MetricAlert.objects.create(project=project, name="Errores en pagos", critical_threshold=100)
    incident = MetricIncident.objects.create(alert=alert, severity="critical", started_at=alert.created_at)
    Notification.objects.create(
        project=project,
        kind="metric_alert",
        metric_alert=alert,
        incident=incident,
        actions=[
            {"type": "webhook", "url": HOOK},
            {"type": "teams", "url": HOOK, "format": "messagecard"},
            {"type": "email", "target": "all_members"},
        ],
        payload={
            "alertId": alert.pk,
            "alertName": alert.name,
            "status": status,
            "value": 120.0,
            "aggregate": "count",
            "timeWindow": 5,
            "thresholdType": "above",
            "criticalThreshold": 100.0,
            "warningThreshold": 50.0,
            "resolveThreshold": None,
            "environment": "production",
        },
    )
    post = deliver()
    webhook = post.call_args_list[0].kwargs["json"]
    assert webhook["event"] == "metric_alert" and webhook["issue"] is None
    assert webhook["metricAlert"]["status"] == status and webhook["metricAlert"]["incidentId"] == incident.pk
    assert webhook["url"].endswith(f"/pattern/backend/alerts/metrics/{alert.pk}")
    threshold = "advertencia > 50" if status == "warning" else "crítico > 100"
    assert f"count() en 5 min = 120 ({threshold})" in webhook["text"]
    assert post.call_args_list[1].kwargs["json"]["themeColor"] == color
    assert mail.outbox[0].subject == f"[Warden] Backend · {label}: Errores en pagos"


def test_metric_test_notification(project, owner):
    alert = MetricAlert.objects.create(project=project, name="Latencia", critical_threshold=1)
    Notification.objects.create(
        project=project,
        kind="test",
        metric_alert=alert,
        actions=[{"type": "discord", "url": HOOK}],
        payload={"alertId": alert.pk, "alertName": alert.name},
    )
    payload = deliver().call_args.kwargs["json"]
    assert "«Latencia»" in payload["content"]
    assert payload["embeds"][0]["title"] == "Notificación de prueba"


def test_end_to_end_ingest_to_delivery(project, owner, ingest, django_capture_on_commit_callbacks):
    from .conftest import make_envelope

    rule = project.alert_rules.get()
    rule.actions = [{"type": "slack", "url": HOOK}]
    rule.save()
    with django_capture_on_commit_callbacks(execute=True):
        assert ingest(make_envelope([exception_event()])).status_code == 200
    post = deliver()
    assert post.call_args.args[0] == HOOK
    assert "Nuevo error" in post.call_args.kwargs["json"]["text"]
    assert Notification.objects.get().status == "sent"
