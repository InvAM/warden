"""End-to-end: the official Sentry Python SDK sends to a live Warden server."""

import pytest
import sentry_sdk

from issues.models import Event, Issue
from orgs.models import Organization
from orgs.services import create_project


def _boom(divisor):
    return 1 / divisor


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("compression", ["br", "gzip"])
def test_sentry_python_sdk_roundtrip(live_server, compression):
    org = Organization.objects.create(name="Pattern")
    project = create_project(org, "Backend", "python")
    key = project.keys.get()
    host = live_server.url.split("://", 1)[1]
    dsn = f"http://{key.public_key}@{host}/{project.pk}"

    sentry_sdk.init(
        dsn=dsn,
        default_integrations=False,
        auto_enabling_integrations=False,
        environment="e2e",
        release="warden-tests@1.0.0",
        _experiments={"transport_compression_algo": compression},
    )
    try:
        with sentry_sdk.isolation_scope() as scope:
            scope.set_tag("suite", "e2e")
            scope.set_user({"id": "42", "email": "ana@pattern.pe"})
            try:
                _boom(0)
            except ZeroDivisionError as exc:
                exception_id = sentry_sdk.capture_exception(exc)
            message_id = sentry_sdk.capture_message("Warden e2e message", level="warning")
        sentry_sdk.flush(timeout=10)
    finally:
        sentry_sdk.get_client().close(timeout=10)
        sentry_sdk.init()  # back to a no-op client for the rest of the test session

    assert exception_id and message_id
    exception_event = Event.objects.get(project=project, event_id=exception_id)
    message_event = Event.objects.get(project=project, event_id=message_id)

    issue = exception_event.issue
    assert issue.title == "ZeroDivisionError: division by zero"
    assert issue.culprit.endswith("in _boom")
    assert exception_event.environment == "e2e"
    assert exception_event.release == "warden-tests@1.0.0"
    assert exception_event.user_key == "id:42"
    assert ["suite", "e2e"] in exception_event.tags

    frames = exception_event.data["exception"]["values"][-1]["stacktrace"]["frames"]
    assert [f["function"] for f in frames][-2:] == ["test_sentry_python_sdk_roundtrip", "_boom"]
    assert frames[-1]["context_line"].strip() == "return 1 / divisor"
    assert frames[-1]["lineno"]

    assert message_event.issue.title == "Warden e2e message"
    assert message_event.level == "warning"
    assert Issue.objects.filter(project=project).count() == 2
