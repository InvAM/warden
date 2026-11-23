"""Alerting feature: web API for alert rules, history and metric alerts."""

from datetime import timedelta

import pytest
from django.utils import timezone

from alerts.models import AlertRule, MetricAlert, MetricAlertSample, MetricIncident, Notification, RuleFireHistory
from ingest.processing import process_event

from .conftest import exception_event

SLACK = "https://hooks.slack.com/services/T000/B000/SECRET"

RULE = {
    "name": "Pagos con mucho tráfico",
    "enabled": True,
    "match": "all",
    "filterMatch": "any",
    "conditions": [{"type": "event_frequency", "value": 100, "interval": "5m"}],
    "filters": [{"type": "environment", "value": "production"}, {"type": "tag", "key": "area", "value": "pagos"}],
    "actions": [{"type": "slack", "url": SLACK}, {"type": "email", "target": "emails", "emails": ["Ops@Pattern.pe"]}],
    "frequency": 60,
}
METRIC = {
    "name": "Errores en producción",
    "aggregate": "count",
    "query": {"environment": "production", "level": "error", "unresolvedOnly": True},
    "timeWindow": 15,
    "thresholdType": "above",
    "criticalThreshold": 100,
    "warningThreshold": 50,
    "resolveThreshold": 20,
    "actions": [{"type": "teams", "url": "https://contoso.webhook.office.com/x/SECRET", "format": "messagecard"}],
}


def base(org, project):
    return f"/api/orgs/{org.slug}/projects/{project.slug}"


@pytest.fixture
def world(org, owner, admin_user, member, outsider, project):
    rule = AlertRule.objects.create(
        project=project, name="r", conditions=[{"type": "first_seen"}], actions=[{"type": "slack", "url": SLACK}]
    )
    alert = MetricAlert.objects.create(project=project, name="m", critical_threshold=1, actions=METRIC["actions"])
    return {"rule": rule.pk, "metric": alert.pk}


ENDPOINTS = [
    ("get", "/alert-rules", "member", None),
    ("post", "/alert-rules", "admin", RULE),
    ("get", "/alert-rules/{rule}", "member", None),
    ("put", "/alert-rules/{rule}", "admin", RULE),
    ("patch", "/alert-rules/{rule}", "admin", {"enabled": False}),
    ("post", "/alert-rules/{rule}/test", "admin", None),
    ("delete", "/alert-rules/{rule}", "admin", None),
    ("get", "/alert-history", "member", None),
    ("get", "/metric-alerts", "member", None),
    ("post", "/metric-alerts", "admin", METRIC),
    ("get", "/metric-alerts/{metric}", "member", None),
    ("put", "/metric-alerts/{metric}", "admin", METRIC),
    ("patch", "/metric-alerts/{metric}", "admin", {"enabled": False}),
    ("post", "/metric-alerts/{metric}/test", "admin", None),
    ("delete", "/metric-alerts/{metric}", "admin", None),
]
RANK = {"member": 1, "admin": 2, "owner": 3}


@pytest.mark.parametrize("role", ["anonymous", "outsider", "member", "admin", "owner"])
@pytest.mark.parametrize(
    ("method", "path", "min_role", "payload"), ENDPOINTS, ids=[f"{e[0]} {e[1]}" for e in ENDPOINTS]
)
def test_permission_matrix(
    api, org, project, world, owner, admin_user, member, outsider, role, method, path, min_role, payload
):
    user = {"owner": owner, "admin": admin_user, "member": member, "outsider": outsider}.get(role)
    url = base(org, project) + path.format(**world)
    kwargs = {"format": "json"} | ({"data": payload} if payload is not None else {})
    response = getattr(api(user), method)(url, **kwargs)
    if role == "anonymous":
        expected = {401}
    elif role == "outsider":
        expected = {404}
    elif RANK[role] < RANK[min_role]:
        expected = {403}
    else:
        expected = {200, 201, 202, 204}
    assert response.status_code in expected, (role, method, url, response.status_code, response.content)


def test_rule_crud(api, admin_user, member, org, project):
    client = api(admin_user)
    url = base(org, project) + "/alert-rules"
    response = client.post(url, RULE, format="json")
    assert response.status_code == 201, response.content
    rule = response.json()
    assert rule["name"] == RULE["name"] and rule["match"] == "all" and rule["filterMatch"] == "any"
    assert rule["filters"][1] == {"type": "tag", "key": "area", "match": "eq", "value": "pagos"}
    assert rule["actions"][1] == {"type": "email", "target": "emails", "emails": ["ops@pattern.pe"]}
    assert rule["frequency"] == 60 and rule["lastFired"] is None
    assert rule["createdBy"]["email"] == "admin@pattern.pe"
    assert set(rule) == {
        "id", "name", "enabled", "match", "filterMatch", "conditions", "filters", "actions", "frequency",
        "createdBy", "createdAt", "updatedAt", "lastFired",
    }  # fmt: skip

    listed = client.get(url).json()
    assert [r["name"] for r in listed] == ["Nuevos errores y regresiones", RULE["name"]]  # by name

    detail = f"{url}/{rule['id']}"
    toggled = client.patch(detail, {"enabled": False}, format="json").json()
    assert toggled["enabled"] is False and toggled["conditions"] == rule["conditions"]

    replaced = client.put(detail, dict(RULE, name="Otro", filters=[]), format="json").json()
    assert replaced["name"] == "Otro" and replaced["filters"] == [] and replaced["enabled"] is True

    # Members see the rule with webhook secrets masked.
    seen = api(member).get(detail).json()
    assert seen["actions"][0]["url"] == "https://hooks.slack.com/…"
    assert "SECRET" not in str(api(member).get(url).json())
    assert client.get(detail).json()["actions"][0]["url"] == SLACK

    assert client.delete(detail).status_code == 204
    assert client.get(detail).status_code == 404


@pytest.mark.parametrize(
    "patch",
    [
        {"name": ""},
        {"name": "x" * 201},
        {"conditions": []},
        {"conditions": [{"type": "event_frequency", "value": 1, "interval": "3h"}]},
        {"actions": []},
        {"actions": [{"type": "webhook", "url": "javascript:alert(1)"}]},
        {"actions": [{"type": "email", "target": "members", "userIds": [987654]}]},
        {"match": "most"},
        {"frequency": -5},
        {"frequency": 10**9},
        {"enabled": "yes"},
        {"filters": [{"type": "level", "match": "gte", "value": "panic"}]},
    ],
)
def test_rule_validation(api, admin_user, org, project, patch):
    response = api(admin_user).post(base(org, project) + "/alert-rules", dict(RULE, **patch), format="json")
    assert response.status_code == 400
    assert isinstance(response.json()["detail"], str) and response.json()["detail"]


def test_rule_requires_fields(api, admin_user, org, project):
    response = api(admin_user).post(base(org, project) + "/alert-rules", {"name": "x"}, format="json")
    assert response.status_code == 400
    assert api(admin_user).post(base(org, project) + "/alert-rules", [], format="json").status_code == 400


def test_rule_email_members_target(api, admin_user, member, org, project):
    body = dict(RULE, actions=[{"type": "email", "target": "members", "userIds": [member.pk]}])
    response = api(admin_user).post(base(org, project) + "/alert-rules", body, format="json")
    assert response.status_code == 201
    assert response.json()["actions"] == [{"type": "email", "target": "members", "userIds": [member.pk]}]


def test_rules_are_scoped_to_project(api, admin_user, org, project):
    from orgs.services import create_project

    other = create_project(org, "Web", "react")
    rule_id = other.alert_rules.get().pk
    assert api(admin_user).get(base(org, project) + f"/alert-rules/{rule_id}").status_code == 404
    assert api(admin_user).delete(base(org, project) + f"/alert-rules/{rule_id}").status_code == 404


def test_rule_test_endpoint(api, admin_user, org, project):
    rule = project.alert_rules.get()
    response = api(admin_user).post(base(org, project) + f"/alert-rules/{rule.pk}/test")
    assert response.status_code == 202
    notification = Notification.objects.get()
    assert notification.kind == "test" and notification.rule == rule and notification.actions == rule.actions
    rule.actions = []
    rule.save()
    assert api(admin_user).post(base(org, project) + f"/alert-rules/{rule.pk}/test").status_code == 400


def test_history(api, member, org, project, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        first = process_event(project, exception_event())
        process_event(project, exception_event("KeyError", "k", frames=[]))
    other_rule = AlertRule.objects.create(project=project, name="otra", conditions=[{"type": "first_seen"}])
    RuleFireHistory.objects.create(rule=other_rule, project=project, issue_id=first.issue_id, reasons=["first_seen"])
    url = base(org, project) + "/alert-history"
    data = api(member).get(url).json()
    assert data["total"] == 3 and data["page"] == 1 and data["pages"] == 1
    newest = data["results"][0]
    assert newest["rule"]["name"] == "otra" and newest["notification"] is None
    fire = data["results"][-1]
    assert fire["issue"]["shortId"] == "BACKEND-1" and fire["issue"]["id"] == first.issue_id
    assert fire["reasons"] == ["first_seen"] and fire["eventId"] == first.event_id
    assert fire["notification"]["status"] == "pending"
    filtered = api(member).get(f"{url}?rule={other_rule.pk}").json()
    assert filtered["total"] == 1
    assert api(member).get(f"{url}?limit=1&page=2").json()["results"][0]["id"] == data["results"][1]["id"]
    assert api(member).get(f"{url}?rule=abc").status_code == 400


# --- metric alerts ----------------------------------------------------------------------------


def test_metric_crud(api, admin_user, member, org, project):
    client = api(admin_user)
    url = base(org, project) + "/metric-alerts"
    response = client.post(url, METRIC, format="json")
    assert response.status_code == 201, response.content
    alert = response.json()
    assert alert["query"] == {**METRIC["query"], "agent": ""} and alert["timeWindow"] == 15
    assert alert["criticalThreshold"] == 100 and alert["warningThreshold"] == 50 and alert["resolveThreshold"] == 20
    assert alert["status"] == "ok" and alert["openIncident"] is None and alert["lastValue"] is None
    assert alert["actions"][0]["format"] == "messagecard"

    detail = f"{url}/{alert['id']}"
    data = api(member).get(detail).json()
    assert data["incidents"] == [] and data["series"] == []
    assert "SECRET" not in str(data)

    updated = client.patch(detail, {"criticalThreshold": 200}, format="json").json()
    assert updated["criticalThreshold"] == 200 and updated["warningThreshold"] == 50
    assert client.put(detail, dict(METRIC, name="Nuevo"), format="json").json()["name"] == "Nuevo"
    assert client.delete(detail).status_code == 204
    assert not MetricAlert.objects.exists()


def test_metric_without_actions_is_allowed(api, admin_user, org, project):
    body = {"name": "Solo gráfico", "criticalThreshold": 5}
    response = api(admin_user).post(base(org, project) + "/metric-alerts", body, format="json")
    assert response.status_code == 201
    data = response.json()
    assert data["actions"] == [] and data["timeWindow"] == 5 and data["aggregate"] == "count"
    assert api(admin_user).post(base(org, project) + f"/metric-alerts/{data['id']}/test").status_code == 400


@pytest.mark.parametrize(
    "patch",
    [
        {"name": ""},
        {"criticalThreshold": None},
        {"criticalThreshold": "100"},
        {"criticalThreshold": -1},
        {"timeWindow": 7},
        {"aggregate": "avg"},
        {"thresholdType": "equal"},
        {"warningThreshold": 150},  # above: warning must be < critical
        {"resolveThreshold": 70},  # above: resolve must be <= warning
        {"thresholdType": "below", "criticalThreshold": 10, "warningThreshold": 5, "resolveThreshold": None},
        {"thresholdType": "below", "criticalThreshold": 10, "warningThreshold": 20, "resolveThreshold": 15},
        {"query": {"level": "panic"}},
        {"query": {"unresolvedOnly": "yes"}},
        {"query": "production"},
    ],
)
def test_metric_validation(api, admin_user, org, project, patch):
    response = api(admin_user).post(base(org, project) + "/metric-alerts", dict(METRIC, **patch), format="json")
    assert response.status_code == 400, patch
    assert response.json()["detail"]


def test_metric_detail_incidents_and_series(api, member, org, project):
    alert = MetricAlert.objects.create(project=project, name="m", critical_threshold=1, status="critical")
    now = timezone.now()
    incident = MetricIncident.objects.create(alert=alert, severity="critical", started_at=now, peak_value=9)
    incident.activities.create(kind="critical", value=9, at=now)
    old = MetricIncident.objects.create(
        alert=alert, severity="warning", started_at=now - timedelta(days=2), resolved_at=now - timedelta(days=1)
    )
    old.activities.create(kind="warning", value=1, at=old.started_at)
    for minutes, value in ((1, 9), (2, 3), (30, 4), (60 * 30, 99)):
        MetricAlertSample.objects.create(alert=alert, at=now - timedelta(minutes=minutes), value=value)
    data = api(member).get(base(org, project) + f"/metric-alerts/{alert.pk}").json()
    assert data["openIncident"]["id"] == incident.pk
    assert [i["id"] for i in data["incidents"]] == [incident.pk, old.pk]
    assert data["incidents"][0]["activities"] == [
        {"kind": "critical", "value": 9.0, "at": data["incidents"][0]["startedAt"]}
    ]
    assert data["incidents"][1]["resolvedAt"]
    values = [p["value"] for p in data["series"]]
    assert 99 not in values  # older than 24 h
    assert 4 in values and len(values) <= 3
    assert max(values) == 9  # worst value of its 5-minute bucket


def test_metric_definition_change_closes_incident(api, admin_user, org, project):
    alert = MetricAlert.objects.create(project=project, name="m", critical_threshold=1, status="critical")
    MetricIncident.objects.create(alert=alert, severity="critical", started_at=timezone.now(), peak_value=5)
    url = base(org, project) + f"/metric-alerts/{alert.pk}"
    data = api(admin_user).patch(url, {"name": "renamed"}, format="json").json()
    assert data["status"] == "critical"  # renaming keeps the incident
    data = api(admin_user).patch(url, {"criticalThreshold": 10}, format="json").json()
    assert data["status"] == "ok" and data["openIncident"] is None


def test_metric_disable_closes_incident(api, admin_user, org, project):
    alert = MetricAlert.objects.create(project=project, name="m", critical_threshold=1, status="warning")
    MetricIncident.objects.create(alert=alert, severity="warning", started_at=timezone.now())
    data = api(admin_user).patch(base(org, project) + f"/metric-alerts/{alert.pk}", {"enabled": False}, format="json")
    assert data.json()["status"] == "ok"


def test_metric_test_endpoint(api, admin_user, org, project):
    alert = MetricAlert.objects.create(project=project, name="m", critical_threshold=1, actions=METRIC["actions"])
    assert api(admin_user).post(base(org, project) + f"/metric-alerts/{alert.pk}/test").status_code == 202
    notification = Notification.objects.get()
    assert notification.kind == "test" and notification.metric_alert == alert
    assert notification.payload["alertName"] == "m"


def test_legacy_alerts_api_is_gone(api, admin_user, org, project):
    assert api(admin_user).get(base(org, project) + "/alerts").status_code == 404


def test_default_rule_on_new_project(api, admin_user, org):
    response = api(admin_user).post(f"/api/orgs/{org.slug}/projects", {"name": "Mobile"}, format="json")
    rules = api(admin_user).get(f"/api/orgs/{org.slug}/projects/{response.json()['slug']}/alert-rules").json()
    assert len(rules) == 1
    assert rules[0]["conditions"] == [{"type": "first_seen"}, {"type": "regression"}]
    assert rules[0]["actions"] == [{"type": "email", "target": "all_members"}]
