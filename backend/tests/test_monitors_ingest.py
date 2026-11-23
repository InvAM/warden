"""Check-in ingestion: Sentry HTTP cron endpoints and `check_in` envelope items (auth, monitor_config upsert)."""

import json
import uuid

import pytest

from monitors.models import CheckIn, Monitor, MonitorEnvironment

from .conftest import make_envelope

CONFIG = {
    "schedule": {"type": "crontab", "value": "*/5 * * * *"},
    "checkin_margin": 2,
    "max_runtime": 15,
    "timezone": "America/Lima",
    "failure_issue_threshold": 2,
    "recovery_threshold": 3,
}


@pytest.fixture
def monitor(project):
    return Monitor.objects.create(project=project, slug="backup", name="Backup", crontab="0 3 * * *")


def checkin_item(payload: dict) -> tuple[dict, bytes]:
    return {"type": "check_in"}, json.dumps(payload).encode()


# --- HTTP endpoint -------------------------------------------------------------------------------


def test_http_get_with_key_in_path(client, project, project_key, monitor):
    response = client.get(f"/api/{project.pk}/cron/backup/{project_key.public_key}/?status=ok&environment=prod")
    assert response.status_code == 202
    assert response["Access-Control-Allow-Origin"] == "*"
    check = CheckIn.objects.get()
    assert response.json()["id"] == check.check_in_id.hex
    assert (check.status, check.monitor_environment.environment) == ("ok", "prod")


def test_http_in_progress_then_ok_with_returned_id(client, project, project_key, monitor):
    base = f"/api/{project.pk}/cron/backup/{project_key.public_key}/"
    started = client.post(f"{base}?status=in_progress")
    assert started.status_code == 202
    check_in_id = started.json()["id"]
    done = client.post(f"{base}?status=ok&check_in_id={check_in_id}&duration=12.5")
    assert done.status_code == 202 and done.json()["id"] == check_in_id
    check = CheckIn.objects.get()
    assert (check.status, check.duration) == ("ok", 12.5)


def test_http_key_in_query_or_header(client, project, project_key, monitor):
    url = f"/api/{project.pk}/cron/backup/"
    assert client.get(f"{url}?status=ok&sentry_key={project_key.public_key}").status_code == 202
    auth = f"Sentry sentry_key={project_key.public_key}, sentry_version=7"
    assert client.get(f"{url}?status=error", HTTP_X_SENTRY_AUTH=auth).status_code == 202
    assert CheckIn.objects.count() == 2


def test_http_auth_errors(client, project, project_key, monitor, org):
    url = f"/api/{project.pk}/cron/backup/"
    assert client.get(f"{url}?status=ok").status_code == 401
    assert client.get(f"{url}{'0' * 32}/?status=ok").status_code == 401
    assert client.get(f"/api/999999/cron/backup/{project_key.public_key}/?status=ok").status_code == 404
    project_key.active = False
    project_key.save()
    assert client.get(f"{url}{project_key.public_key}/?status=ok").status_code == 401
    assert not CheckIn.objects.exists()


def test_http_key_of_another_project_is_rejected(client, project, org, monitor):
    from orgs.services import create_project

    other = create_project(org, "Other", "python")
    key = other.keys.get()
    response = client.get(f"/api/{project.pk}/cron/backup/{key.public_key}/?status=ok")
    assert response.status_code == 401


def test_http_unknown_monitor_and_bad_status(client, project, project_key, monitor):
    base = f"/api/{project.pk}/cron"
    assert client.get(f"{base}/missing/{project_key.public_key}/?status=ok").status_code == 404
    bad = client.get(f"{base}/backup/{project_key.public_key}/?status=finished")
    assert bad.status_code == 400 and "status" in bad.json()["detail"]
    assert client.put(f"{base}/backup/{project_key.public_key}/?status=ok").status_code == 405
    assert client.options(f"{base}/backup/{project_key.public_key}/").status_code == 200


def test_http_json_body_with_monitor_config_upserts(client, project, project_key):
    body = {"status": "ok", "environment": "staging", "duration": 3, "monitor_config": CONFIG}
    response = client.post(
        f"/api/{project.pk}/cron/My Job/{project_key.public_key}/",
        data=json.dumps(body),
        content_type="application/json",
    )
    assert response.status_code == 202, response.content
    monitor = Monitor.objects.get(project=project)
    assert monitor.slug == "my-job"
    assert (monitor.crontab, monitor.timezone, monitor.checkin_margin, monitor.max_runtime) == (
        "*/5 * * * *",
        "America/Lima",
        2,
        15,
    )
    assert (monitor.failure_issue_threshold, monitor.recovery_threshold) == (2, 3)
    assert MonitorEnvironment.objects.get().environment == "staging"


def test_http_invalid_config_is_400(client, project, project_key):
    body = {"status": "ok", "monitor_config": {"schedule": {"type": "crontab", "value": "every day"}}}
    response = client.post(
        f"/api/{project.pk}/cron/job/{project_key.public_key}/", data=json.dumps(body), content_type="application/json"
    )
    assert response.status_code == 400
    assert "crontab" in response.json()["detail"]
    assert not Monitor.objects.exists()


def test_http_paused_monitor(client, project, project_key, monitor):
    monitor.status = "paused"
    monitor.save()
    response = client.get(f"/api/{project.pk}/cron/backup/{project_key.public_key}/?status=ok")
    assert response.status_code == 202 and response.json()["id"] is None
    assert not CheckIn.objects.exists()


# --- envelope items ------------------------------------------------------------------------------


def test_envelope_checkin_creates_monitor_from_config(ingest, project):
    check_in_id = uuid.uuid4().hex
    trace_id = uuid.uuid4().hex
    payload = {
        "check_in_id": check_in_id,
        "monitor_slug": "nightly-report",
        "status": "in_progress",
        "environment": "production",
        "release": "app@1.2.3",
        "monitor_config": {"schedule": {"type": "interval", "value": 2, "unit": "hour"}, "checkin_margin": 3},
        "contexts": {"trace": {"trace_id": trace_id, "span_id": "1" * 16}},
    }
    assert ingest(make_envelope(extra_items=[checkin_item(payload)])).status_code == 200
    monitor = Monitor.objects.get(slug="nightly-report")
    assert (monitor.schedule_type, monitor.interval_value, monitor.interval_unit) == ("interval", 2, "hour")
    assert monitor.checkin_margin == 3 and monitor.max_runtime == 30
    check = CheckIn.objects.get()
    assert (check.check_in_id.hex, check.trace_id, check.release) == (check_in_id, trace_id, "app@1.2.3")

    payload.update({"status": "ok", "duration": 1.25})
    payload.pop("monitor_config")
    assert ingest(make_envelope(extra_items=[checkin_item(payload)])).status_code == 200
    check.refresh_from_db()
    assert (check.status, check.duration) == ("ok", 1.25)


def test_envelope_config_updates_existing_monitor(ingest, project, monitor):
    payload = {"monitor_slug": "backup", "status": "ok", "monitor_config": CONFIG}
    ingest(make_envelope(extra_items=[checkin_item(payload)]))
    monitor.refresh_from_db()
    assert monitor.crontab == "*/5 * * * *" and monitor.timezone == "America/Lima"
    assert monitor.name == "Backup"  # user-facing fields are kept


def test_envelope_invalid_checkins_never_fail_the_envelope(ingest, project, monitor):
    items = [
        ({"type": "check_in"}, b"{not json"),
        checkin_item({"monitor_slug": "unknown", "status": "ok"}),
        checkin_item({"monitor_slug": "backup", "status": "bogus"}),
        checkin_item({"monitor_slug": "backup", "status": "ok"}),
    ]
    assert ingest(make_envelope(extra_items=items)).status_code == 200
    assert CheckIn.objects.count() == 1


def test_envelope_dsn_header_auth(client, project, project_key, monitor):
    body = make_envelope(
        header={"dsn": project_key.dsn},
        extra_items=[checkin_item({"monitor_slug": "backup", "status": "ok"})],
    )
    response = client.post(f"/api/{project.pk}/envelope/", data=body, content_type="application/x-sentry-envelope")
    assert response.status_code == 200
    assert CheckIn.objects.count() == 1


def test_owner_from_config(ingest, project, member):
    payload = {
        "monitor_slug": "owned",
        "status": "ok",
        "monitor_config": {**CONFIG, "owner": f"user:{member.email}"},
    }
    ingest(make_envelope(extra_items=[checkin_item(payload)]))
    assert Monitor.objects.get(slug="owned").owner == member


def test_closing_checkin_before_the_one_with_config_is_replayed(ingest, project):
    """`@sentry/node` may deliver a fast job's `error` before its `in_progress` (which carries the config)."""
    check_in_id = uuid.uuid4().hex
    closing = {"check_in_id": check_in_id, "monitor_slug": "fast-job", "status": "error", "duration": 0.01}
    assert ingest(make_envelope(extra_items=[checkin_item(closing)])).status_code == 200
    assert not Monitor.objects.exists()
    opening = {**closing, "status": "in_progress", "monitor_config": CONFIG}
    opening.pop("duration")
    assert ingest(make_envelope(extra_items=[checkin_item(opening)])).status_code == 200
    check = CheckIn.objects.get()
    assert (check.check_in_id.hex, check.status, check.duration) == (check_in_id, "error", 0.01)
    from monitors.models import PendingCheckIn

    assert not PendingCheckIn.objects.exists()
