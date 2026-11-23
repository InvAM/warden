"""User feedback ingestion: envelope `feedback` / `user_report` items, the crash-report dialog embed
(`/api/embed/error-page/`) and the DSN-authenticated user-feedback API."""

import json
import time
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from feedback.models import FeedbackRateWindow, FeedbackSource, UserFeedback
from feedback.services import cleanup
from ingest import hooks
from issues.models import Event

from .conftest import exception_event, make_envelope


@pytest.fixture(autouse=True)
def no_scrubbing(monkeypatch):
    # These tests cover feedback storage itself; privacy scrubbing of feedback is tested in test_privacy_feedback.py.
    monkeypatch.setattr(hooks, "_payload_scrubbers", [])


@pytest.fixture(autouse=True)
def generous_limits(settings):
    settings.WARDEN_FEEDBACK_RATE_PER_IP = 100
    settings.WARDEN_FEEDBACK_RATE_PER_KEY = 100


def feedback_event(message="La página de pago se colgó", associated=None, **extra) -> dict:
    feedback = {
        "message": message,
        "contact_email": "Ana@Example.com",
        "name": "Ana",
        "url": "https://shop.example.com/checkout",
        "source": "widget",
    }
    if associated:
        feedback["associated_event_id"] = associated
    event = {
        "event_id": uuid.uuid4().hex,
        "timestamp": time.time(),
        "type": "feedback",
        "platform": "javascript",
        "environment": "staging",
        "release": "shop@2.1.0",
        "level": "info",
        "contexts": {"feedback": feedback, "replay": {"replay_id": "ab" * 16}},
        "user": {"id": "42", "email": "ana@example.com"},
        "tags": {"plan": "pro"},
        "request": {"url": "https://shop.example.com/checkout", "headers": {"User-Agent": "Mozilla/5.0 Test"}},
        "sdk": {"name": "sentry.javascript.browser", "version": "11.7.0"},
    }
    event.update(extra)
    return event


def feedback_envelope(event: dict) -> bytes:
    return make_envelope(
        header={"event_id": event["event_id"]}, extra_items=[({"type": "feedback"}, json.dumps(event).encode())]
    )


def user_report_envelope(event_id: str, comments="Se cayó al pagar", **fields) -> bytes:
    payload = {"event_id": event_id, "name": "Luis", "email": "luis@example.com", "comments": comments, **fields}
    return make_envelope(extra_items=[({"type": "user_report"}, json.dumps(payload).encode())])


# --- envelope items ---------------------------------------------------------------------------


def test_feedback_item_is_stored(ingest, project):
    event = feedback_event()
    assert ingest(feedback_envelope(event)).status_code == 200
    fb = UserFeedback.objects.get(project=project)
    assert fb.source == FeedbackSource.WIDGET
    assert fb.feedback_id == event["event_id"]
    assert fb.message == "La página de pago se colgó"
    assert (fb.name, fb.email) == ("Ana", "ana@example.com")
    assert fb.url == "https://shop.example.com/checkout"
    assert (fb.environment, fb.release) == ("staging", "shop@2.1.0")
    assert fb.user_agent == "Mozilla/5.0 Test"
    assert fb.replay_id == "ab" * 16
    assert fb.issue is None and fb.event_id == ""
    assert fb.data["tags"] == [["plan", "pro"]]
    assert fb.data["sdk"]["version"] == "11.7.0"


def test_feedback_links_to_existing_issue(ingest, send_event, project):
    error_id = send_event(exception_event())
    ingest(feedback_envelope(feedback_event(associated=error_id)))
    fb = UserFeedback.objects.get(project=project)
    assert fb.event_id == error_id
    assert fb.issue == Event.objects.get(event_id=error_id).issue


def test_feedback_before_event_is_linked_when_event_arrives(
    ingest, send_event, project, django_capture_on_commit_callbacks
):
    error = exception_event()
    ingest(feedback_envelope(feedback_event(associated=error["event_id"])))
    assert UserFeedback.objects.get(project=project).issue is None
    with django_capture_on_commit_callbacks(execute=True):
        send_event(error)
    fb = UserFeedback.objects.get(project=project)
    assert fb.issue == Event.objects.get(event_id=error["event_id"]).issue


def test_user_report_in_same_envelope_as_event(ingest, project):
    error = exception_event()
    payload = {"event_id": error["event_id"], "name": "Luis", "email": "luis@example.com", "comments": "Falló"}
    body = make_envelope([error], extra_items=[({"type": "user_report"}, json.dumps(payload).encode())])
    assert ingest(body).status_code == 200
    fb = UserFeedback.objects.get(project=project)
    assert fb.source == FeedbackSource.USER_REPORT
    assert fb.issue == Event.objects.get(event_id=error["event_id"]).issue


def test_user_report_before_event_then_linked(ingest, send_event, project, django_capture_on_commit_callbacks):
    error = exception_event(environment="prod", release="api@1.2.3")
    ingest(user_report_envelope(error["event_id"]))
    with django_capture_on_commit_callbacks(execute=True):
        send_event(error)
    fb = UserFeedback.objects.get(project=project)
    assert fb.issue_id is not None
    assert (fb.environment, fb.release) == ("prod", "api@1.2.3")  # copied from the error event


def test_second_user_report_for_same_event_updates(ingest, project):
    event_id = uuid.uuid4().hex
    ingest(user_report_envelope(event_id, comments="primero"))
    ingest(user_report_envelope(event_id, comments="segundo", email="otro@example.com"))
    fb = UserFeedback.objects.get(project=project)
    assert (fb.message, fb.email) == ("segundo", "otro@example.com")


def test_duplicate_feedback_event_is_stored_once(ingest, project):
    event = feedback_event()
    ingest(feedback_envelope(event))
    ingest(feedback_envelope(event))
    assert UserFeedback.objects.filter(project=project).count() == 1


def test_malformed_or_empty_feedback_items_are_ignored(ingest, project):
    body = make_envelope(
        extra_items=[
            ({"type": "feedback"}, b"{not json"),
            ({"type": "feedback"}, json.dumps({"contexts": {"feedback": {"message": ""}}}).encode()),
            ({"type": "user_report"}, b"[1, 2]"),
            ({"type": "user_report"}, json.dumps({"event_id": uuid.uuid4().hex, "comments": ""}).encode()),
        ]
    )
    assert ingest(body).status_code == 200
    assert not UserFeedback.objects.exists()


def test_feedback_size_limits(ingest, project, settings):
    long = "x" * 10_000
    event = feedback_event(message=long)
    event["contexts"]["feedback"].update(
        name="n" * 500, contact_email="not-an-email", url="https://e.com/" + "a" * 3000
    )
    ingest(feedback_envelope(event))
    fb = UserFeedback.objects.get(project=project)
    assert len(fb.message) == 4096
    assert len(fb.name) == 128
    assert fb.email == "ana@example.com"  # invalid contact email -> falls back to the user's email
    assert len(fb.url) == 1000

    settings.WARDEN_MAX_EVENT_SIZE = 2000
    ingest(feedback_envelope(feedback_event(message="y" * 3000)))
    assert UserFeedback.objects.filter(project=project).count() == 1


def test_feedback_rate_limit_per_ip_drops_silently(ingest, send_event, project, settings):
    settings.WARDEN_FEEDBACK_RATE_PER_IP = 2
    for _ in range(4):
        assert ingest(feedback_envelope(feedback_event())).status_code == 200
    assert UserFeedback.objects.filter(project=project).count() == 2
    # Errors are not affected by the feedback limit.
    send_event(exception_event())


def test_feedback_rate_limit_per_key(ingest, project, settings):
    settings.WARDEN_FEEDBACK_RATE_PER_IP = 0
    settings.WARDEN_FEEDBACK_RATE_PER_KEY = 3
    for i in range(5):
        ingest(feedback_envelope(feedback_event()), REMOTE_ADDR=f"10.0.0.{i}")
    assert UserFeedback.objects.filter(project=project).count() == 3


def test_cleanup_drops_old_windows_and_feedback(ingest, project, settings):
    settings.WARDEN_FEEDBACK_RETENTION_DAYS = 30
    ingest(feedback_envelope(feedback_event()))
    old = UserFeedback.objects.create(
        project=project, feedback_id="f" * 32, source="widget", message="viejo", created_at=timezone.now()
    )
    UserFeedback.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=31))
    FeedbackRateWindow.objects.update(window_start=timezone.now() - timedelta(hours=2))
    cleanup()
    assert list(UserFeedback.objects.values_list("message", flat=True)) == ["La página de pago se colgó"]
    assert not FeedbackRateWindow.objects.exists()


def test_deleting_issue_keeps_feedback(ingest, send_event, project):
    error_id = send_event(exception_event())
    ingest(feedback_envelope(feedback_event(associated=error_id)))
    Event.objects.get(event_id=error_id).issue.delete()
    fb = UserFeedback.objects.get(project=project)
    assert fb.issue is None and fb.event_id == error_id


# --- crash-report dialog (Sentry.showReportDialog) --------------------------------------------


@pytest.fixture
def embed_url(project_key):
    def _url(event_id=None, **params):
        query = {"dsn": project_key.dsn, "eventId": event_id or uuid.uuid4().hex, **params}
        return "/api/embed/error-page/?" + "&".join(f"{k}={v}" for k, v in query.items())

    return _url


def test_embed_get_serves_spanish_script_with_cors(client, embed_url):
    response = client.get(embed_url())
    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/javascript")
    assert response["Access-Control-Allow-Origin"] == "*"  # the SDK loads it with crossOrigin="anonymous"
    body = response.content.decode()
    assert "Parece que tenemos un problema." in body
    assert "__sentry_reportdialog_closed__" in body
    assert "/*WARDEN_CONFIG*/" not in body


def test_embed_get_english_and_overrides_are_escaped(client, embed_url):
    response = client.get(embed_url(lang="en", title="</script><b>x", name="Ana"))
    body = response.content.decode()
    assert "Submit Crash Report" in body
    assert "</script>" not in body and "\\u003c/script\\u003e" in body
    assert '"name": "Ana"' in body


def test_embed_get_html_page(client, embed_url):
    response = client.get(embed_url(format="html"))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert b"<script>" in response.content


def test_embed_get_validation(client, embed_url, project_key, project):
    assert client.get("/api/embed/error-page/?eventId=" + "a" * 32).status_code == 401
    assert client.get(embed_url(event_id="nope")).status_code == 400
    bad_key = project_key.dsn.replace(project_key.public_key, "0" * 32)
    assert client.get(f"/api/embed/error-page/?dsn={bad_key}&eventId={'a' * 32}").status_code == 401
    unknown = project_key.dsn.rsplit("/", 1)[0] + "/999999"
    assert client.get(f"/api/embed/error-page/?dsn={unknown}&eventId={'a' * 32}").status_code == 404
    project_key.active = False
    project_key.save()
    assert client.get(embed_url()).status_code == 401


def test_embed_post_stores_crash_report(client, embed_url, send_event, project):
    error_id = send_event(exception_event(environment="staging", release="shop@9"))
    response = client.post(
        embed_url(event_id=error_id),
        data="name=Ana+P%C3%A9rez&email=ana%40example.com&comments=Se+congel%C3%B3",
        content_type="application/x-www-form-urlencoded",
        HTTP_REFERER="https://shop.example.com/pagar",
        HTTP_USER_AGENT="Mozilla/5.0 Dialog",
    )
    assert response.status_code == 200, response.content
    assert response["Access-Control-Allow-Origin"] == "*"
    fb = UserFeedback.objects.get(project=project)
    assert fb.source == FeedbackSource.CRASH_REPORT
    assert (fb.name, fb.email, fb.message) == ("Ana Pérez", "ana@example.com", "Se congeló")
    assert fb.issue == Event.objects.get(event_id=error_id).issue
    assert fb.url == "https://shop.example.com/pagar"
    assert fb.user_agent == "Mozilla/5.0 Dialog"
    assert (fb.environment, fb.release) == ("staging", "shop@9")


def test_embed_post_json_and_validation_errors(client, embed_url, project):
    response = client.post(
        embed_url(), data={"name": "", "email": "nope", "comments": ""}, content_type="application/json"
    )
    assert response.status_code == 400
    assert set(response.json()["errors"]) == {"name", "email", "comments"}
    response = client.post(
        embed_url(), data={"name": "A", "email": "a@b.co", "comments": "z" * 5000}, content_type="application/json"
    )
    assert response.status_code == 400
    assert "comments" in response.json()["errors"]
    assert not UserFeedback.objects.exists()


def test_embed_post_rate_limited(client, embed_url, settings):
    settings.WARDEN_FEEDBACK_RATE_PER_IP = 1
    data = "name=A&email=a%40b.co&comments=hola"
    ctype = "application/x-www-form-urlencoded"
    assert client.post(embed_url(), data=data, content_type=ctype).status_code == 200
    response = client.post(embed_url(), data=data, content_type=ctype)
    assert response.status_code == 429
    assert int(response["Retry-After"]) > 0


def test_embed_options_and_method(client):
    assert client.options("/api/embed/error-page/").status_code == 200
    assert client.put("/api/embed/error-page/").status_code == 405


# --- POST /api/0/projects/{org}/{project}/user-feedback/ (Authorization: DSN) -----------------


def test_user_feedback_api_with_dsn(client, project, project_key, send_event, org):
    error_id = send_event(exception_event())
    response = client.post(
        f"/api/0/projects/{org.slug}/{project.slug}/user-feedback/",
        data={"event_id": error_id, "name": "Rosa", "email": "rosa@example.com", "comments": "Me botó"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"DSN {project_key.dsn}",
    )
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["eventID"] == error_id
    assert data["comments"] == "Me botó"
    assert data["issue"]["shortId"].startswith("BACKEND-")
    fb = UserFeedback.objects.get(project=project)
    assert fb.source == FeedbackSource.API


def test_user_feedback_api_auth_and_validation(client, project, project_key, org, make_user):
    url = f"/api/0/projects/{org.slug}/{project.slug}/user-feedback/"
    body = {"event_id": uuid.uuid4().hex, "name": "R", "email": "r@example.com", "comments": "x"}
    assert client.post(url, data=body, content_type="application/json").status_code == 401
    bad = project_key.dsn.replace(project_key.public_key, "f" * 32)
    assert (
        client.post(url, data=body, content_type="application/json", HTTP_AUTHORIZATION=f"DSN {bad}").status_code == 401
    )
    auth = {"HTTP_AUTHORIZATION": f"DSN {project_key.dsn}"}
    other = f"/api/0/projects/{org.slug}/otro/user-feedback/"
    assert client.post(other, data=body, content_type="application/json", **auth).status_code == 404
    missing = {**body, "event_id": "x"}
    assert client.post(url, data=missing, content_type="application/json", **auth).status_code == 400
    invalid_email = {**body, "email": "x"}
    assert client.post(url, data=invalid_email, content_type="application/json", **auth).status_code == 400
    assert client.get(url, **auth).status_code == 405
    assert not UserFeedback.objects.exists()
