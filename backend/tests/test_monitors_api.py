"""Web API for cron and uptime monitors: CRUD, permissions, listings, timelines and series."""

from datetime import timedelta

import pytest
from django.utils import timezone

from monitors.checkins import process_checkin
from monitors.models import Monitor, MonitorNotification, UptimeCheck, UptimeIncident, UptimeMonitor

BASE = "/api/orgs/pattern/projects/backend"


@pytest.fixture
def cron(project):
    return Monitor.objects.create(project=project, slug="nightly", name="Nightly", crontab="0 3 * * *")


def test_permissions(api, owner, member, outsider, cron):
    assert api().get(f"{BASE}/monitors").status_code == 401
    assert api(outsider).get(f"{BASE}/monitors").status_code == 404
    assert api(member).get(f"{BASE}/monitors").status_code == 200
    assert api(member).get(f"{BASE}/monitors/nightly").status_code == 200
    body = {"name": "X", "schedule": {"type": "crontab", "value": "* * * * *"}}
    assert api(member).post(f"{BASE}/monitors", body, format="json").status_code == 403
    assert api(member).patch(f"{BASE}/monitors/nightly", {"muted": True}, format="json").status_code == 403
    assert api(member).delete(f"{BASE}/monitors/nightly").status_code == 403
    assert api(member).post(f"{BASE}/uptime", {"url": "https://pattern.pe"}, format="json").status_code == 403
    assert api(owner).get(f"{BASE}/monitors/missing").status_code == 404


def test_create_update_delete_cron(api, admin_user, member, project):
    client = api(admin_user)
    body = {
        "name": "Reporte diario",
        "schedule": {"type": "crontab", "value": "30 8 * * 1-5"},
        "timezone": "America/Lima",
        "checkinMargin": 10,
        "maxRuntime": 60,
        "failureIssueThreshold": 2,
        "recoveryThreshold": 2,
        "ownerId": member.pk,
        "notifyUserIds": [member.pk],
        "slackWebhookUrl": "https://hooks.slack.com/services/x",
    }
    response = client.post(f"{BASE}/monitors", body, format="json")
    assert response.status_code == 201, response.json()
    data = response.json()
    assert data["slug"] == "reporte-diario"
    assert data["schedule"] == {"type": "crontab", "value": "30 8 * * 1-5"}
    assert data["owner"]["email"] == "member@pattern.pe"
    assert data["health"] == "pending" and data["environments"] == []
    assert len(data["timeline"]["buckets"]) == 24

    assert client.post(f"{BASE}/monitors", {**body, "slug": "reporte-diario"}, format="json").status_code == 409
    bad = client.post(f"{BASE}/monitors", {**body, "schedule": {"type": "crontab", "value": "nope"}}, format="json")
    assert bad.status_code == 400 and "crontab" in bad.json()["detail"]
    bad_tz = client.post(f"{BASE}/monitors", {**body, "name": "tz", "timezone": "Nowhere/City"}, format="json")
    assert bad_tz.status_code == 400
    outsider_id = client.post(f"{BASE}/monitors", {**body, "name": "o", "notifyUserIds": [99999]}, format="json")
    assert outsider_id.status_code == 400

    patched = client.patch(
        f"{BASE}/monitors/reporte-diario",
        {"schedule": {"type": "interval", "value": 6, "unit": "hour"}, "muted": True, "status": "paused"},
        format="json",
    )
    assert patched.status_code == 200, patched.json()
    data = patched.json()
    assert data["schedule"] == {"type": "interval", "value": 6, "unit": "hour"}
    assert data["timezone"] == "America/Lima"
    assert data["muted"] is True and data["health"] == "paused"
    assert client.delete(f"{BASE}/monitors/reporte-diario").status_code == 204
    assert not Monitor.objects.exists()


def test_list_with_environments_timeline_and_checkins(api, member, project, cron):
    now = timezone.now()
    process_checkin(project, {"monitor_slug": "nightly", "status": "ok", "environment": "prod"}, now=now)
    process_checkin(project, {"monitor_slug": "nightly", "status": "error", "environment": "staging"}, now=now)
    data = api(member).get(f"{BASE}/monitors").json()
    assert len(data) == 1
    item = data[0]
    assert item["health"] == "error"
    assert {e["name"]: e["status"] for e in item["environments"]} == {"prod": "ok", "staging": "error"}
    staging = next(e for e in item["environments"] if e["name"] == "staging")
    assert staging["openIncident"] is not None and staging["nextCheckIn"]
    last = item["timeline"]["buckets"][-1]
    assert (last["ok"], last["error"]) == (1, 1)

    only_prod = api(member).get(f"{BASE}/monitors?environment=prod&window=7d").json()[0]
    assert only_prod["health"] == "ok" and len(only_prod["timeline"]["buckets"]) == 56
    assert api(member).get(f"{BASE}/monitors?window=1y").status_code == 400

    checkins = api(member).get(f"{BASE}/monitors/nightly/checkins?environment=staging").json()
    assert checkins["total"] == 1 and checkins["results"][0]["status"] == "error"
    assert api(member).get(f"{BASE}/monitors/nightly/checkins?status=error").json()["total"] == 1
    incidents = api(member).get(f"{BASE}/monitors/nightly/incidents").json()
    assert incidents[0]["environment"] == "staging" and incidents[0]["resolvedAt"] is None


def test_schedule_preview(api, member, project):
    response = api(member).post(
        f"{BASE}/monitors/schedule-preview",
        {"schedule": {"type": "crontab", "value": "0 9 * * *"}, "timezone": "America/Lima"},
        format="json",
    )
    assert response.status_code == 200
    runs = response.json()["nextRuns"]
    assert len(runs) == 5 and all(r.endswith("T14:00:00.000Z") for r in runs)
    bad = api(member).post(f"{BASE}/monitors/schedule-preview", {"schedule": "bad"}, format="json")
    assert bad.status_code == 400


def test_test_notification_endpoints(api, admin_user, cron, project):
    assert api(admin_user).post(f"{BASE}/monitors/nightly/test-notification").status_code == 202
    up = UptimeMonitor.objects.create(project=project, name="Web", url="https://pattern.pe")
    assert api(admin_user).post(f"{BASE}/uptime/{up.pk}/test-notification").status_code == 202
    assert MonitorNotification.objects.filter(kind="test").count() == 2


def test_uptime_crud_and_validation(api, admin_user, member, project):
    client = api(admin_user)
    body = {
        "url": "https://pattern.pe/health",
        "method": "POST",
        "headers": {"Authorization": "Bearer abc"},
        "body": '{"ping": true}',
        "intervalMinutes": 1,
        "timeoutSeconds": 5,
        "expectedStatus": "2xx, 301",
        "responseContains": "ok",
        "environment": "production",
    }
    response = client.post(f"{BASE}/uptime", body, format="json")
    assert response.status_code == 201, response.json()
    data = response.json()
    assert data["name"] == "pattern.pe" and data["expectedStatus"] == "2xx,301"
    assert data["status"] == "pending" and data["uptime"] == {"24h": None, "7d": None, "30d": None}
    assert data["headers"] == {"Authorization": "Bearer abc"}
    monitor_id = data["id"]
    # Members see header names but not their values.
    seen = api(member).get(f"{BASE}/uptime/{monitor_id}").json()
    assert seen["headers"] == {"Authorization": "••••"} and seen["body"] == "••••"

    for invalid in (
        {"url": "ftp://pattern.pe"},
        {"url": "https://user:pw@pattern.pe"},
        {"url": "https://pattern.pe", "intervalMinutes": 2},
        {"url": "https://pattern.pe", "expectedStatus": "7xx"},
        {"url": "https://pattern.pe", "headers": {"Host": "internal"}},
        {"url": "https://pattern.pe", "headers": {"X-Bad": "a\r\nInjected: 1"}},
        {"url": "https://pattern.pe", "timeoutSeconds": 120},
    ):
        assert client.post(f"{BASE}/uptime", invalid, format="json").status_code == 400, invalid

    patched = client.patch(f"{BASE}/uptime/{monitor_id}", {"active": False, "name": "Salud"}, format="json")
    assert patched.json()["status"] == "paused" and patched.json()["name"] == "Salud"
    assert client.delete(f"{BASE}/uptime/{monitor_id}").status_code == 204


def test_uptime_stats_series_and_logs(api, member, project):
    monitor = UptimeMonitor.objects.create(project=project, name="Web", url="https://pattern.pe")
    now = timezone.now()
    for minutes, status, ms in ((5, "up", 100), (4, "up", 300), (3, "down", None), (2, "up", 200)):
        UptimeCheck.objects.create(
            monitor=monitor, status=status, response_time_ms=ms, checked_at=now - timedelta(minutes=minutes)
        )
    UptimeCheck.objects.create(monitor=monitor, status="down", checked_at=now - timedelta(days=3))
    UptimeIncident.objects.create(
        monitor=monitor, started_at=now - timedelta(days=3), resolved_at=now - timedelta(days=3) + timedelta(minutes=7)
    )

    data = api(member).get(f"{BASE}/uptime/{monitor.pk}").json()
    assert data["uptime"]["24h"] == 75.0
    assert data["uptime"]["7d"] == 60.0
    assert data["avgResponseMs24h"] == 200
    assert len(data["series24h"]) == 24

    series = api(member).get(f"{BASE}/uptime/{monitor.pk}/series?window=24h").json()
    assert [p["status"] for p in series["points"]] == ["up", "up", "down", "up"]
    week = api(member).get(f"{BASE}/uptime/{monitor.pk}/series?window=7d").json()
    assert len(week["points"]) == 168 and week["bucketSeconds"] == 3600
    assert api(member).get(f"{BASE}/uptime/{monitor.pk}/series?window=1y").status_code == 400

    checks = api(member).get(f"{BASE}/uptime/{monitor.pk}/checks?status=down").json()
    assert checks["total"] == 2
    incidents = api(member).get(f"{BASE}/uptime/{monitor.pk}/incidents").json()
    assert incidents[0]["downtimeSeconds"] == 420


def test_uptime_check_now_and_test_respect_ssrf(api, admin_user, project, settings):
    settings.WARDEN_UPTIME_ALLOW_PRIVATE = False
    monitor = UptimeMonitor.objects.create(project=project, name="Local", url="http://127.0.0.1:9/")
    result = api(admin_user).post(f"{BASE}/uptime/{monitor.pk}/check").json()
    assert result["status"] == "down" and "no se permite" in result["error"]
    tried = api(admin_user).post(f"{BASE}/uptime/test", {"url": "http://169.254.169.254/"}, format="json").json()
    assert tried["status"] == "down" and "no se permite" in tried["error"]
    assert UptimeCheck.objects.count() == 1  # the dry run stores nothing


def test_project_isolation(api, owner, org, cron):
    from orgs.services import create_project

    other = create_project(org, "Other", "python")
    assert api(owner).get(f"/api/orgs/pattern/projects/{other.slug}/monitors/nightly").status_code == 404
