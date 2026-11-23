"""Privacy scrubbing of user feedback (every feedback path goes through `feedback.services.store_feedback`)."""

import pytest

from feedback.models import UserFeedback
from privacy.models import PrivacySettings

from .test_feedback_ingest import feedback_envelope, feedback_event


@pytest.fixture(autouse=True)
def generous_limits(settings):
    settings.WARDEN_FEEDBACK_RATE_PER_IP = 100
    settings.WARDEN_FEEDBACK_RATE_PER_KEY = 100


def test_feedback_contact_and_message_are_scrubbed_by_default(ingest, project):
    event = feedback_event(message="Escríbanme a ana@example.com o al 987 654 321")
    assert ingest(feedback_envelope(event)).status_code == 200
    fb = UserFeedback.objects.get(project=project)
    assert (fb.name, fb.email) == ("", "")
    assert fb.message == "Escríbanme a [email] o al [telefono]"


def test_feedback_contact_is_kept_when_the_project_allows_it(ingest, project):
    PrivacySettings.objects.create(project=project, scrub_user_fields=False, scrub_emails=False)
    assert ingest(feedback_envelope(feedback_event())).status_code == 200
    fb = UserFeedback.objects.get(project=project)
    assert (fb.name, fb.email) == ("Ana", "ana@example.com")


def test_failing_scrubber_drops_feedback(ingest, project, monkeypatch):
    from ingest import hooks

    monkeypatch.setattr(hooks, "_payload_scrubbers", [lambda ctx, kind, payload: 1 / 0])
    assert ingest(feedback_envelope(feedback_event())).status_code == 200
    assert not UserFeedback.objects.filter(project=project).exists()
