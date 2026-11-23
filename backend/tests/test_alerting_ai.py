"""Metric alerts on AI agents: failed runs, failure rate, tokens, p95 duration and negative opinions."""

import json

import pytest
from django.utils import timezone

from alerts import metric
from alerts.models import MetricAlert, MetricStatus, Notification
from alerts.senders import metric_condition_text
from performance.models import RunScore
from tests.test_performance_api import store
from tests.test_performance_ingest import gen_ai_spans, transaction_payload


@pytest.fixture
def runs(project):
    """Three 'soporte' runs (the tool fails in each: all failed) and one clean 'ventas' run."""
    traces = []
    for _ in range(3):
        payload = transaction_payload(name="agent.run", spans=gen_ai_spans())
        store(project, payload)
        traces.append(payload["contexts"]["trace"]["trace_id"])
    clean = gen_ai_spans()
    clean[0]["data"]["gen_ai.agent.name"] = "ventas"
    clean[2].pop("status")
    store(project, transaction_payload(name="agent.run", spans=clean))
    return traces


def alert(project, aggregate, **fields):
    fields = {"critical_threshold": 1, "time_window": 60, **fields}
    return MetricAlert.objects.create(project=project, name=aggregate, aggregate=aggregate, **fields)


def value(a):
    return metric.compute_value(a, timezone.now())


def test_ai_metrics(project, runs):
    assert value(alert(project, "ai_failed_runs")) == 3
    assert value(alert(project, "ai_failure_rate")) == 75.0
    assert value(alert(project, "ai_failure_rate", agent="ventas")) == 0.0
    assert value(alert(project, "ai_tokens")) == 4 * 1600
    assert value(alert(project, "ai_tokens", agent="soporte")) == 3 * 1600
    assert value(alert(project, "ai_tokens", environment="staging")) == 0
    assert 400 <= value(alert(project, "ai_p95_duration")) <= 460

    now = timezone.now()
    for trace, v in zip(runs, (0.0, 0.2, 1.0), strict=True):
        RunScore.objects.create(
            project=project, trace_id=trace, name="usuario", value=v, source="app", created_at=now, updated_at=now
        )
    assert value(alert(project, "ai_negative_scores")) == 2
    assert value(alert(project, "ai_negative_scores", agent="ventas")) == 0


def test_ai_metric_without_runs_is_zero(project):
    for aggregate in ("ai_failed_runs", "ai_failure_rate", "ai_tokens", "ai_p95_duration", "ai_negative_scores"):
        assert value(alert(project, aggregate)) == 0.0


def test_ai_alert_opens_incident_and_notifies_with_agent(project, runs):
    a = alert(
        project,
        "ai_failure_rate",
        agent="soporte",
        critical_threshold=50,
        actions=[{"type": "webhook", "url": "https://hooks.example.com/ai"}],
    )
    assert metric.evaluate_alert(a) == MetricStatus.CRITICAL
    payload = Notification.objects.get().payload
    assert payload["aggregate"] == "ai_failure_rate" and payload["agent"] == "soporte" and payload["value"] == 100.0
    assert metric_condition_text(payload) == (
        "% de ejecuciones de IA fallidas · agente soporte en 1 h = 100 (crítico > 50)"
    )


def test_api_accepts_ai_aggregates_and_clears_foreign_filters(api, owner, org, project):
    url = f"/api/orgs/{org.slug}/projects/{project.slug}/metric-alerts"
    body = {
        "name": "Agente soporte fallando",
        "aggregate": "ai_failed_runs",
        "query": {"environment": "production", "level": "error", "unresolvedOnly": True, "agent": "soporte"},
        "timeWindow": 15,
        "thresholdType": "above",
        "criticalThreshold": 5,
        "actions": [],
    }
    created = api(owner).post(url, json.dumps(body), content_type="application/json")
    assert created.status_code == 201, created.content
    query = created.json()["query"]
    assert query == {"environment": "production", "level": "", "unresolvedOnly": False, "agent": "soporte"}

    switched = api(owner).patch(
        f"{url}/{created.json()['id']}", json.dumps({"aggregate": "count"}), content_type="application/json"
    )
    assert switched.status_code == 200 and switched.json()["query"]["agent"] == ""

    bad = api(owner).post(url, json.dumps({**body, "aggregate": "ai_cost"}), content_type="application/json")
    assert bad.status_code == 400 and "ai_tokens" in bad.json()["detail"]
