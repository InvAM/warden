"""Opinions about AI runs: the app-facing score endpoint (DSN key), the team review and how runs show them."""

import json
import uuid

import pytest

from orgs.models import Membership, Role
from performance.models import RunScore
from tests.test_performance_api import BASE, store
from tests.test_performance_ingest import gen_ai_spans, transaction_payload


@pytest.fixture
def run_trace(project):
    """One agent run; returns its trace id."""
    payload = transaction_payload(name="agent.run", spans=gen_ai_spans())
    store(project, payload)
    return payload["contexts"]["trace"]["trace_id"]


def send(client, project, key, body, **headers):
    return client.post(
        f"/api/{project.pk}/ai/score/",
        data=json.dumps(body),
        content_type="application/json",
        HTTP_X_SENTRY_AUTH=f"Sentry sentry_key={key.public_key}, sentry_version=7",
        **headers,
    )


def test_app_score_is_stored_scrubbed_and_replaced_on_a_second_vote(client, project, project_key, run_trace):
    response = send(
        client,
        project,
        project_key,
        {"trace_id": run_trace, "value": False, "comment": "No encontró mi pedido, escríbanme a ana@cliente.com"},
    )
    assert response.status_code == 202, response.content
    assert response["Access-Control-Allow-Origin"] == "*"
    score = RunScore.objects.get()
    assert (score.name, score.value, score.source) == ("usuario", 0.0, "app")
    assert "ana@cliente.com" not in score.comment and "[email]" in score.comment

    assert send(client, project, project_key, {"trace_id": run_trace, "value": "up"}).status_code == 202
    score.refresh_from_db()
    assert RunScore.objects.count() == 1 and score.value == 1.0 and score.comment == ""

    # Another name is another judgement about the same run (e.g. an automatic evaluation).
    assert (
        send(client, project, project_key, {"trace_id": run_trace, "name": "exactitud", "value": 0.4}).status_code
        == 202
    )
    assert RunScore.objects.count() == 2


@pytest.mark.parametrize(
    "body",
    [
        {"value": True},
        {"trace_id": "nope", "value": True},
        {"trace_id": uuid.uuid4().hex, "value": 3},
        {"trace_id": uuid.uuid4().hex, "value": "quizá"},
        {"trace_id": uuid.uuid4().hex, "value": True, "span_id": "xyz"},
        {"trace_id": uuid.uuid4().hex, "value": True, "name": "equipo"},
        {"trace_id": uuid.uuid4().hex, "value": True, "name": "con espacios"},
    ],
)
def test_app_score_validation(client, project, project_key, body):
    response = send(client, project, project_key, body)
    assert response.status_code == 400
    assert response.json()["detail"]
    assert not RunScore.objects.exists()


def test_app_score_auth_and_bearer_key(client, project, project_key, run_trace):
    url = f"/api/{project.pk}/ai/score/"
    body = json.dumps({"trace_id": run_trace, "value": 1})
    assert client.post(url, data=body, content_type="application/json").status_code == 401
    assert client.post("/api/999999/ai/score/", data=body, content_type="application/json").status_code == 404
    ok = client.post(
        url, data=body, content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {project_key.public_key}"
    )
    assert ok.status_code == 202
    assert client.get(url).status_code == 405
    assert client.options(url).status_code == 200


def test_app_score_rate_limit(client, project, project_key, settings, monkeypatch):
    from performance import scores

    monkeypatch.setattr(scores, "SCORE_RATE_PER_MINUTE", 2)
    for _ in range(2):
        assert send(client, project, project_key, {"trace_id": uuid.uuid4().hex, "value": 1}).status_code == 202
    assert send(client, project, project_key, {"trace_id": uuid.uuid4().hex, "value": 1}).status_code == 429


def test_runs_show_scores_and_filter_negative(api, owner, client, project, project_key, run_trace):
    other = transaction_payload(name="agent.run", spans=gen_ai_spans())
    store(project, other)
    send(client, project, project_key, {"trace_id": run_trace, "value": False, "comment": "mal"})

    runs = api(owner).get(f"{BASE}/ai/runs").json()["results"]
    by_trace = {r["traceId"]: r for r in runs}
    assert by_trace[run_trace]["scores"] == {"count": 1, "positive": 0, "negative": 1, "average": 0.0}
    assert by_trace[other["contexts"]["trace"]["trace_id"]]["scores"]["count"] == 0

    negative = api(owner).get(f"{BASE}/ai/runs", {"feedback": "negative"}).json()
    assert [r["traceId"] for r in negative["results"]] == [run_trace]

    overview = api(owner).get(f"{BASE}/ai/overview").json()["totals"]["scores"]
    assert (overview["count"], overview["negative"], overview["scoredRuns"], overview["negativeRuns"]) == (1, 1, 1, 1)

    detail = api(owner).get(f"{BASE}/ai/runs/{by_trace[run_trace]['id']}").json()
    assert [(s["source"], s["value"], s["comment"]) for s in detail["scoreList"]] == [("app", 0.0, "mal")]


def test_team_review_one_per_member_and_only_own_deletion(api, owner, member, org, make_user, project, run_trace):
    run_id = api(owner).get(f"{BASE}/ai/runs").json()["results"][0]["id"]
    url = f"{BASE}/ai/runs/{run_id}/scores"

    first = api(owner).post(url, {"value": 1, "comment": "Bien resuelto"}, format="json")
    assert first.status_code == 201 and first.json()["mine"] is True
    again = api(owner).post(url, {"value": 0, "comment": "Mejor no"}, format="json").json()
    assert again["id"] == first.json()["id"] and again["value"] == 0.0
    api(member).post(url, {"value": True}, format="json")
    assert RunScore.objects.filter(source="team").count() == 2

    detail = api(member).get(f"{BASE}/ai/runs/{run_id}").json()
    mine = {s["author"]["email"]: s["mine"] for s in detail["scoreList"]}
    assert mine == {"owner@pattern.pe": False, "member@pattern.pe": True}

    assert api(member).delete(f"{url}/{again['id']}").status_code == 403
    assert api(owner).delete(f"{url}/{again['id']}").status_code == 204
    assert api(owner).post(url, {"value": 1, "spanId": "0" * 16}, format="json").status_code == 400

    viewer = make_user("viewer@pattern.pe")
    Membership.objects.create(organization=org, user=viewer, role=Role.VIEWER)
    assert api(viewer).post(url, {"value": 1}, format="json").status_code == 403
