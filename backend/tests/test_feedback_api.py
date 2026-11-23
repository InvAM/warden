"""Web API for user feedback (session auth)."""

import uuid

import pytest

from feedback.models import UserFeedback
from issues.models import Event
from orgs.models import Organization
from orgs.services import create_project

from .conftest import exception_event


@pytest.fixture
def feedback_rows(project, send_event):
    error_id = send_event(exception_event())
    issue = Event.objects.get(event_id=error_id).issue

    def make(message, **fields):
        return UserFeedback.objects.create(
            project=project,
            feedback_id=uuid.uuid4().hex,
            source=fields.pop("source", "widget"),
            message=message,
            **fields,
        )

    return {
        "issue": issue,
        "a": make("El botón no responde", email="ana@example.com", issue=issue, event_id=error_id, environment="prod"),
        "b": make("Error al pagar", email="luis@example.com", environment="staging", source="user_report"),
        "c": make("Ya funciona", status="resolved"),
    }


def url(org, project, suffix=""):
    return f"/api/orgs/{org.slug}/projects/{project.slug}/feedback{suffix}"


def test_list_defaults_to_unresolved_newest_first(api, member, org, project, feedback_rows):
    response = api(member).get(url(org, project))
    assert response.status_code == 200
    data = response.json()
    assert [r["message"] for r in data["results"]] == ["Error al pagar", "El botón no responde"]
    assert data["counts"] == {"unresolved": 2, "resolved": 1, "archived": 0}
    first = data["results"][1]
    assert first["issue"]["shortId"].startswith("BACKEND-")
    assert first["eventId"] == feedback_rows["a"].event_id
    assert set(first) >= {"id", "name", "email", "url", "environment", "release", "userAgent", "createdAt", "source"}


def test_list_filters(api, member, org, project, feedback_rows):
    client = api(member)
    get = lambda **q: [r["message"] for r in client.get(url(org, project), q).json()["results"]]  # noqa: E731
    assert get(status="all", query="pagar") == ["Error al pagar"]
    assert get(status="all", query="ana@") == ["El botón no responde"]
    assert get(status="resolved") == ["Ya funciona"]
    assert get(environment="staging") == ["Error al pagar"]
    assert get(source="user_report") == ["Error al pagar"]
    assert get(issue=feedback_rows["issue"].pk) == ["El botón no responde"]
    assert get(linked="false") == ["Error al pagar"]
    assert client.get(url(org, project), {"status": "nope"}).status_code == 400
    assert client.get(url(org, project), {"source": "nope"}).status_code == 400


def test_member_changes_status(api, member, org, project, feedback_rows):
    fb = feedback_rows["a"]
    response = api(member).patch(url(org, project, f"/{fb.pk}"), {"status": "archived"}, format="json")
    assert response.status_code == 200
    assert response.json()["status"] == "archived"
    response = api(member).patch(
        url(org, project), {"ids": [feedback_rows["b"].pk, fb.pk], "status": "resolved"}, format="json"
    )
    assert response.json() == {"updated": 2}
    assert set(UserFeedback.objects.values_list("status", flat=True)) == {"resolved"}
    assert api(member).patch(url(org, project, f"/{fb.pk}"), {"status": "x"}, format="json").status_code == 400


def test_delete_is_reserved_to_pattern(api, member, admin_user, pattern_admin, org, project, feedback_rows):
    fb = feedback_rows["a"]
    assert api(member).delete(url(org, project, f"/{fb.pk}")).status_code == 403
    assert api(admin_user).delete(url(org, project, f"/{fb.pk}")).status_code == 403
    assert api(pattern_admin).delete(url(org, project, f"/{fb.pk}")).status_code == 204
    assert api(admin_user).get(url(org, project, f"/{fb.pk}")).status_code == 404


def test_access_control(api, member, outsider, org, project, feedback_rows):
    assert api().get(url(org, project)).status_code == 401
    assert api(outsider).get(url(org, project)).status_code == 404
    assert (
        api(outsider).patch(url(org, project, f"/{feedback_rows['a'].pk}"), {"status": "resolved"}).status_code == 404
    )
    other = create_project(Organization.objects.create(name="Otra"), "Web", "react")
    foreign = UserFeedback.objects.create(project=other, feedback_id="e" * 32, source="widget", message="ajeno")
    # Ids of feedback in another organization are never reachable through this project.
    assert api(member).get(url(org, project, f"/{foreign.pk}")).status_code == 404
    assert (
        api(member).patch(url(org, project, f"/{foreign.pk}"), {"status": "resolved"}, format="json").status_code == 404
    )


def test_counts_per_issue(api, member, org, project, feedback_rows):
    issue = feedback_rows["issue"]
    response = api(member).get(url(org, project, "/counts"), {"issues": f"{issue.pk},99999"})
    assert response.json() == {str(issue.pk): 1}
    assert api(member).get(url(org, project, "/counts"), {"issues": "a,b"}).status_code == 400


def test_feedback_from_other_project_is_not_visible(api, member, org, project, feedback_rows):
    other = create_project(org, "Web", "react")
    UserFeedback.objects.create(project=other, feedback_id="d" * 32, source="widget", message="otro proyecto")
    messages = [r["message"] for r in api(member).get(url(org, project), {"status": "all"}).json()["results"]]
    assert "otro proyecto" not in messages
