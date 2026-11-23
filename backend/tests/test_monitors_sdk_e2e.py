"""End-to-end: the official Sentry Python SDK cron APIs against a live Warden server."""

import pytest
import sentry_sdk
from sentry_sdk.crons import capture_checkin, monitor

from monitors.models import CheckIn, Monitor, MonitorIncident
from orgs.models import Organization
from orgs.services import create_project

CONFIG = {
    "schedule": {"type": "crontab", "value": "0 * * * *"},
    "timezone": "America/Lima",
    "checkin_margin": 5,
    "max_runtime": 20,
    "failure_issue_threshold": 1,
    "recovery_threshold": 1,
}


@monitor(monitor_slug="hourly-sync", monitor_config=CONFIG)
def hourly_sync(fail: bool = False):
    if fail:
        raise RuntimeError("sync failed")
    return "done"


@pytest.mark.django_db(transaction=True)
def test_python_sdk_cron_monitor_and_capture_checkin(live_server):
    org = Organization.objects.create(name="Pattern")
    project = create_project(org, "Jobs", "python")
    key = project.keys.get()
    host = live_server.url.split("://", 1)[1]
    sentry_sdk.init(
        dsn=f"http://{key.public_key}@{host}/{project.pk}",
        default_integrations=False,
        auto_enabling_integrations=False,
        environment="e2e",
        release="jobs@2.0.0",
    )
    try:
        assert hourly_sync() == "done"
        with pytest.raises(RuntimeError):
            hourly_sync(fail=True)
        # Manual check-ins with an interval schedule (upsert) and an explicit in_progress -> ok pair.
        interval = {"schedule": {"type": "interval", "value": 10, "unit": "minute"}}
        check_in_id = capture_checkin(monitor_slug="manual-job", status="in_progress", monitor_config=interval)
        capture_checkin(monitor_slug="manual-job", check_in_id=check_in_id, status="ok", duration=4.5)
        sentry_sdk.flush(timeout=10)
    finally:
        sentry_sdk.get_client().close(timeout=10)
        sentry_sdk.init()

    sync = Monitor.objects.get(project=project, slug="hourly-sync")
    assert (sync.crontab, sync.timezone, sync.checkin_margin, sync.max_runtime) == ("0 * * * *", "America/Lima", 5, 20)
    statuses = sorted(CheckIn.objects.filter(monitor=sync).values_list("status", flat=True))
    assert statuses == ["error", "ok"]  # each in_progress was closed by its ok / error
    assert set(CheckIn.objects.filter(monitor=sync).values_list("monitor_environment__environment", flat=True)) == {
        "e2e"
    }
    assert all(c.duration is not None for c in CheckIn.objects.filter(monitor=sync))
    assert MonitorIncident.objects.filter(monitor=sync, resolved_at__isnull=True).count() == 1

    manual = Monitor.objects.get(project=project, slug="manual-job")
    assert (manual.schedule_type, manual.interval_value, manual.interval_unit) == ("interval", 10, "minute")
    check = CheckIn.objects.get(monitor=manual)
    assert (check.check_in_id.hex, check.status, check.duration, check.release) == (
        check_in_id,
        "ok",
        4.5,
        "jobs@2.0.0",
    )
