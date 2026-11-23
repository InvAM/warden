import pytest

from ingest.auth import parse_auth_header
from issues.models import Event
from orgs.services import create_project

from .conftest import exception_event, make_envelope


def test_parse_auth_header():
    parsed = parse_auth_header("Sentry sentry_key=abc, sentry_version=7,sentry_client=sentry.python/2.0")
    assert parsed == {"sentry_key": "abc", "sentry_version": "7", "sentry_client": "sentry.python/2.0"}


def test_auth_via_header(ingest, project):
    assert ingest(make_envelope([exception_event()])).status_code == 200
    assert Event.objects.filter(project=project).count() == 1


def test_auth_via_query_param(client, project, project_key):
    response = client.post(
        f"/api/{project.pk}/envelope/?sentry_key={project_key.public_key}&sentry_version=7",
        data=make_envelope([exception_event()]),
        content_type="text/plain;charset=UTF-8",
    )
    assert response.status_code == 200
    assert Event.objects.filter(project=project).count() == 1


def test_auth_via_envelope_dsn(ingest, project, project_key):
    body = make_envelope([exception_event()], header={"dsn": project_key.dsn})
    response = ingest(body, auth=False)
    assert response.status_code == 200
    assert Event.objects.filter(project=project).count() == 1


def test_auth_via_authorization_header(client, project, project_key):
    response = client.post(
        f"/api/{project.pk}/store/",
        data=exception_event(),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Sentry sentry_key={project_key.public_key}, sentry_version=7",
    )
    assert response.status_code == 200


def test_missing_key(ingest):
    response = ingest(make_envelope([exception_event()]), auth=False)
    assert response.status_code == 401
    assert response.json()["detail"]
    assert response["Access-Control-Allow-Origin"] == "*"


def test_wrong_key(ingest):
    response = ingest(make_envelope([exception_event()]), key="0" * 32)
    assert response.status_code == 401


def test_garbage_key(ingest):
    response = ingest(make_envelope([exception_event()]), key="../../etc")
    assert response.status_code == 401


def test_inactive_key(ingest, project_key):
    project_key.active = False
    project_key.save()
    response = ingest(make_envelope([exception_event()]))
    assert response.status_code == 401
    assert not Event.objects.exists()


def test_key_of_another_project(ingest, org, project):
    other = create_project(org, "Other", "python")
    response = ingest(make_envelope([exception_event()]), key=other.keys.first().public_key)
    assert response.status_code == 401
    assert not Event.objects.exists()


def test_unknown_project(ingest, project):
    response = ingest(make_envelope([exception_event()]), project_id=project.pk + 1000)
    assert response.status_code == 404


def test_dsn_of_wrong_project_in_envelope(ingest, org, project):
    other = create_project(org, "Other", "python")
    body = make_envelope([exception_event()], header={"dsn": other.keys.first().dsn})
    assert ingest(body, auth=False).status_code == 401


@pytest.mark.parametrize("endpoint", ["envelope", "store"])
def test_cors_preflight(client, project, endpoint):
    response = client.options(
        f"/api/{project.pk}/{endpoint}/",
        HTTP_ORIGIN="https://app.example.com",
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type, x-sentry-auth",
    )
    assert response.status_code == 200
    assert response["Access-Control-Allow-Origin"] == "*"
    assert "POST" in response["Access-Control-Allow-Methods"]
    allowed = {h.strip() for h in response["Access-Control-Allow-Headers"].split(",")}
    assert {"x-sentry-auth", "content-type", "content-encoding", "sentry-trace", "baggage"} <= allowed
    assert "x-sentry-rate-limits" in response["Access-Control-Expose-Headers"]
    assert "retry-after" in response["Access-Control-Expose-Headers"]


def test_ingest_is_csrf_exempt(project, project_key):
    from django.test import Client

    client = Client(enforce_csrf_checks=True)
    response = client.post(
        f"/api/{project.pk}/envelope/?sentry_key={project_key.public_key}",
        data=make_envelope([exception_event()]),
        content_type="text/plain",
    )
    assert response.status_code == 200
