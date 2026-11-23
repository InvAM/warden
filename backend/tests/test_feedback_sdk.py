"""End-to-end: user reports and feedback sent through the official Sentry Python SDK transport."""

import uuid

import pytest
import sentry_sdk
from sentry_sdk.envelope import Envelope, Item, PayloadRef

from feedback.models import FeedbackSource, UserFeedback
from issues.models import Event
from orgs.models import Organization
from orgs.services import create_project


@pytest.mark.django_db(transaction=True)
def test_python_sdk_user_report_and_feedback(live_server, settings):
    """sentry-python 2.x has no `capture_feedback`; user reports / feedback go through its transport as
    envelope items, which is what the SDK's own (and other SDKs') feedback APIs send."""
    settings.WARDEN_FEEDBACK_RATE_PER_IP = 100
    org = Organization.objects.create(name="Pattern")
    project = create_project(org, "Backend", "python")
    key = project.keys.get()
    host = live_server.url.split("://", 1)[1]
    sentry_sdk.init(dsn=f"http://{key.public_key}@{host}/{project.pk}", default_integrations=False)
    try:
        try:
            1 / 0  # noqa: B018
        except ZeroDivisionError as exc:
            error_id = sentry_sdk.capture_exception(exc)
        client = sentry_sdk.get_client()
        report = Envelope(headers={"event_id": error_id})
        report.add_item(
            Item(
                payload=PayloadRef(
                    json={"event_id": error_id, "name": "Ana", "email": "ana@pattern.pe", "comments": "Falló el cobro"}
                ),
                type="user_report",
            )
        )
        client.transport.capture_envelope(report)
        feedback_id = uuid.uuid4().hex
        widget = Envelope(headers={"event_id": feedback_id})
        widget.add_item(
            Item(
                payload=PayloadRef(
                    json={
                        "event_id": feedback_id,
                        "type": "feedback",
                        "contexts": {
                            "feedback": {
                                "message": "Desde capture_feedback",
                                "contact_email": "luis@pattern.pe",
                                "associated_event_id": error_id,
                            }
                        },
                    }
                ),
                type="feedback",
            )
        )
        client.transport.capture_envelope(widget)
        sentry_sdk.flush(timeout=10)
    finally:
        sentry_sdk.get_client().close(timeout=10)
        sentry_sdk.init()

    issue = Event.objects.get(project=project, event_id=error_id).issue
    rows = {fb.source: fb for fb in UserFeedback.objects.filter(project=project)}
    assert rows[FeedbackSource.USER_REPORT].message == "Falló el cobro"
    assert rows[FeedbackSource.USER_REPORT].issue == issue
    assert rows[FeedbackSource.WIDGET].issue == issue
    assert rows[FeedbackSource.WIDGET].feedback_id == feedback_id
