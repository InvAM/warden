"""Servers feature: `POST /agent/v1/metrics` (auth, validation, limits, scrubbing), minute points, rollups and
retention."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from ingest import hooks
from orgs.models import ProjectKey
from orgs.services import create_project
from servers import jobs
from servers.ingestion import upsert_points
from servers.models import DirtyHour, Host, HostProject, HourPoint, MinutePoint, Series, ServerSettings

from .servers_support import basic, body, host_block, host_sample, nginx_sample, project_sample, send_metrics, unit

assert send_metrics  # fixture


def point(host, metric, target="", project=None):
    series = Series.objects.get(host=host, metric=metric, target=target, project=project)
    return MinutePoint.objects.filter(series=series).order_by("-ts").first()  # samples may straddle two minutes


# --- auth and validation ------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_empty_samples_check_the_key(send_metrics):
    assert send_metrics({"samples": []}).status_code == 204
    assert not Host.objects.exists()


@pytest.mark.django_db
def test_auth_like_the_log_push(send_metrics, project, project_key, org):
    assert send_metrics(body([host_sample()]), auth=False).status_code == 401
    bad = "Basic " + __import__("base64").b64encode(f"{project.pk}:{'0' * 32}".encode()).decode()
    assert send_metrics(body([host_sample()]), auth=bad).status_code == 401
    other = create_project(org, "Otro", "python")
    # The key of `project` with the id of another project.
    response = send_metrics(body([host_sample()]), auth=basic(other, project_key))
    assert response.status_code == 401
    ProjectKey.objects.filter(pk=project_key.pk).update(active=False)
    assert send_metrics(body([host_sample()])).status_code == 401
    assert not Host.objects.exists()


@pytest.mark.django_db
def test_bearer_and_plain_json(send_metrics, project_key):
    response = send_metrics(body([host_sample()]), auth=f"Bearer {project_key.public_key}", compress=False)
    assert response.status_code == 204
    assert Host.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("payload", "detail"),
    [
        (b"{no es json", "JSON inválido"),
        ({"host": {"name": "con espacios"}, "samples": [host_sample()]}, "host.name"),
        ({"samples": [host_sample()]}, "Falta `host`"),
        ({"host": host_block(), "samples": "x"}, "lista"),
    ],
)
def test_validation(send_metrics, payload, detail):
    response = send_metrics(payload)
    assert response.status_code == 400
    assert detail in response.json()["detail"]


@pytest.mark.django_db
def test_too_many_samples(send_metrics, settings):
    settings.WARDEN_SERVER_MAX_SAMPLES = 2
    response = send_metrics(body([host_sample()] * 3))
    assert response.status_code == 400 and "Demasiadas" in response.json()["detail"]


@pytest.mark.django_db
def test_rate_limit(send_metrics, settings):
    settings.WARDEN_SERVER_RATE_LIMIT = 2
    assert send_metrics(body([host_sample()])).status_code == 204
    assert send_metrics(body([host_sample()])).status_code == 204
    response = send_metrics(body([host_sample()]))
    assert response.status_code == 429 and int(response["Retry-After"]) >= 1


@pytest.mark.django_db
def test_get_is_not_allowed(client):
    assert client.get("/agent/v1/metrics").status_code == 405


# --- storage ------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_host_project_and_points(send_metrics, project, org):
    now = timezone.now()
    ts = now.timestamp()
    payload = body([host_sample(ts), host_sample(ts + 15, cpu=40.0), project_sample(ts), nginx_sample(ts, 100, 5)])
    assert send_metrics(payload).status_code == 204
    host = Host.objects.get()
    assert host.organization == org and host.name == "qa-ec2" and host.cpu_count == 2
    assert host.os.startswith("Debian") and host.labels == {"env": "qa"} and host.agent_version == "1.1.0"
    assert host.current["cpu"]["percent"] == 40.0  # the newest sample
    link = HostProject.objects.get()
    assert link.host == host and link.project == project
    assert [u["name"] for u in link.current["units"]] == ["tienda-web.service", "tienda-worker.service"]
    assert link.current["vhosts"]["tienda.example.com"]["requests"] == 100

    cpu = point(host, "cpu.percent")
    if ts // 60 == (ts + 15) // 60:  # both samples in the same minute: merged
        assert (cpu.n, cpu.sum, cpu.min, cpu.max, cpu.last) == (2, 60.0, 20.0, 40.0, 40.0)
    assert point(host, "disk.used_percent", "/").last == 40.0
    assert point(host, "net.rx", "ens5").last == 500.0
    assert point(host, "unit.cpu", "tienda-web.service", project).last == 2.5
    assert point(host, "unit.up", "tienda-web.service", project).last == 1
    assert point(host, "project.cpu", "", project).last == 3.5
    assert point(host, "project.memory", "", project).last == 150_000_000
    assert point(host, "path.bytes", "/var/www/html/tienda", project).last == 5_000_000
    assert point(host, "http.requests", "tienda.example.com", project).sum == 100
    assert point(host, "http.5xx", "tienda.example.com", project).sum == 5
    assert point(host, "http.p95", "tienda.example.com", project).last == 80.0


@pytest.mark.django_db
def test_a_minute_sent_twice_adds_up(send_metrics, project):
    ts = timezone.now().timestamp()
    send_metrics(body([nginx_sample(ts, 10, 1)]))
    send_metrics(body([nginx_sample(ts, 5, 0)]))  # the rest of the minute, sent after a restart
    host = Host.objects.get()
    assert point(host, "http.requests", "tienda.example.com", project).sum == 15
    assert point(host, "http.5xx", "tienda.example.com", project).sum == 1


@pytest.mark.django_db
def test_same_host_name_from_two_projects(send_metrics, project, org):
    other = create_project(org, "Blog", "python")
    send_metrics(body([host_sample(), project_sample()]))
    send_metrics(body([project_sample(units=[unit("blog.service")])]), target_project=other, key=other.keys.first())
    assert Host.objects.count() == 1
    assert set(HostProject.objects.values_list("project__slug", flat=True)) == {"backend", "blog"}
    # Same unit metric names, separate series per project.
    assert Series.objects.filter(metric="project.cpu").count() == 2


@pytest.mark.django_db
def test_hosts_are_per_organization(send_metrics, make_user):
    from orgs.models import Organization

    send_metrics(body([host_sample()]))
    other_org = Organization.objects.create(name="Otra")
    other = create_project(other_org, "Api", "python")
    send_metrics(body([host_sample()]), target_project=other, key=other.keys.first())
    assert Host.objects.count() == 2


@pytest.mark.django_db
def test_bad_values_are_skipped(send_metrics):
    sample = host_sample()
    sample["cpu"] = {"percent": "mucho", "user": True, "system": float("nan") if False else None}
    sample["mounts"] = [{"mount": "", "usedPercent": 5}, "x", {"mount": "/data", "usedPercent": 10}]
    sample["load"] = "alta"
    assert send_metrics(body([sample, {"kind": "otra"}, {"kind": "host", "ts": "ayer"}])).status_code == 204
    host = Host.objects.get()
    metrics = set(Series.objects.filter(host=host).values_list("metric", "target"))
    assert ("cpu.percent", "") not in metrics and ("disk.used_percent", "/data") in metrics
    assert not any(m.startswith("load.") for m, _ in metrics)


@pytest.mark.django_db
def test_old_and_future_samples(send_metrics, settings):
    settings.WARDEN_SERVER_MAX_RETENTION_DAYS = 120
    now = timezone.now()
    old = (now - timedelta(days=130)).timestamp()
    future = (now + timedelta(days=1)).timestamp()
    send_metrics(body([host_sample(old), host_sample(future, cpu=77.0)]))
    points = MinutePoint.objects.filter(series__metric="cpu.percent")
    assert points.count() == 1
    assert abs((points.get().ts - now).total_seconds()) < 120  # clamped to the reception time


@pytest.mark.django_db
def test_series_limit_per_host(send_metrics, settings):
    settings.WARDEN_SERVER_MAX_SERIES_PER_HOST = 100
    sample = host_sample()
    sample["net"] = [{"iface": f"eth{i}", "rxBps": 1.0, "txBps": 1.0, "errors": 0} for i in range(60)]
    response = send_metrics(body([sample]))
    assert response.status_code == 204
    assert Series.objects.count() == 100
    assert int(response["X-Warden-Skipped-Points"]) > 0


@pytest.mark.django_db
def test_late_points_mark_their_hour_dirty(send_metrics):
    late = (timezone.now() - timedelta(hours=5)).timestamp()
    send_metrics(body([host_sample(late)]))
    assert DirtyHour.objects.count() == 1


@pytest.mark.django_db
def test_restart_is_detected(send_metrics, project, org, owner, mailoutbox):
    from servers.models import ServerNotification

    ts = timezone.now().timestamp()
    send_metrics(body([project_sample(ts, units=[unit(restarts=0, started=1_761_000_100)])]))
    send_metrics(body([project_sample(ts + 15, units=[unit(restarts=1, started=1_761_000_900)])]))
    notification = ServerNotification.objects.get(kind="restart")
    assert "tienda-web.service" in notification.message["headline"]
    # Throttled: one notice per service every `minutes`.
    send_metrics(body([project_sample(ts + 30, units=[unit(restarts=2, started=1_761_001_900)])]))
    assert ServerNotification.objects.filter(kind="restart").count() == 1


# --- privacy ------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_scrubbers_run_on_stored_names(send_metrics, project):
    sample = project_sample(paths=[{"path": "/home/ana@pattern.pe/app", "bytes": 1, "files": 1}])
    send_metrics(body([sample], host=host_block(labels={"owner": "ana@pattern.pe"})))
    host = Host.objects.get()
    stored = json.dumps(
        [host.labels, list(Series.objects.values_list("target", flat=True)), HostProject.objects.get().current]
    )
    assert "ana@pattern.pe" not in stored


@pytest.mark.django_db
def test_scrubber_failure_drops_the_request(send_metrics):
    def broken(ctx, kind, payload):
        if kind == "server_metrics":
            raise RuntimeError("boom")

    hooks.register_payload_scrubber(broken)
    try:
        response = send_metrics(body([host_sample()]))
    finally:
        hooks._payload_scrubbers.remove(broken)
    assert response.status_code == 204 and response["X-Warden-Dropped"] == "scrub"
    assert not Host.objects.exists() and not MinutePoint.objects.exists()


# --- rollup and retention -----------------------------------------------------------------------------------


def _series(host, metric="cpu.percent", project=None, target=""):
    return Series.objects.create(host=host, project=project, metric=metric, target=target, last_seen=timezone.now())


@pytest.fixture
def host(org):
    now = timezone.now()
    return Host.objects.create(organization=org, name="srv", first_seen=now, last_seen=now)


@pytest.mark.django_db
def test_upsert_points_merges(host):
    series = _series(host)
    minute = datetime(2026, 10, 28, 10, 0, tzinfo=UTC)
    upsert_points(MinutePoint, [(series.pk, minute, 10.0), (series.pk, minute, 30.0)])
    upsert_points(MinutePoint, [(series.pk, minute, 5.0)])
    p = MinutePoint.objects.get()
    assert (p.n, p.sum, p.min, p.max, p.last) == (3, 45.0, 5.0, 30.0, 5.0)


@pytest.mark.django_db
def test_rollup_hour_is_idempotent(host):
    series = _series(host)
    hour = datetime(2026, 10, 28, 10, 0, tzinfo=UTC)
    for minute, value in ((0, 10.0), (1, 20.0), (59, 60.0)):
        upsert_points(MinutePoint, [(series.pk, hour + timedelta(minutes=minute), value)])
    upsert_points(MinutePoint, [(series.pk, hour + timedelta(hours=1), 99.0)])  # next hour: not included
    assert jobs.rollup_hour(hour) == 1
    assert jobs.rollup_hour(hour) == 1
    p = HourPoint.objects.get()
    assert (p.ts, p.n, p.sum, p.min, p.max, p.last) == (hour, 3, 90.0, 10.0, 60.0, 60.0)


@pytest.mark.django_db
def test_rollup_includes_recent_and_dirty_hours(host):
    series = _series(host)
    now = timezone.now()
    current = now.replace(minute=0, second=0, microsecond=0)
    old = current - timedelta(days=2)
    upsert_points(MinutePoint, [(series.pk, current, 1.0), (series.pk, old, 2.0)])
    DirtyHour.objects.create(ts=old)
    jobs.rollup(now)
    assert set(HourPoint.objects.values_list("ts", flat=True)) == {current, old}
    assert not DirtyHour.objects.exists()


@pytest.mark.django_db
def test_retention_per_organization(host, org, settings):
    settings.WARDEN_SERVER_MINUTE_RETENTION_DAYS = 7
    settings.WARDEN_SERVER_HOUR_RETENTION_DAYS = 90
    series = _series(host)
    now = timezone.now()
    for days in (1, 8, 100):
        ts = (now - timedelta(days=days)).replace(second=0, microsecond=0)
        MinutePoint.objects.create(series=series, ts=ts, n=1, sum=1, min=1, max=1, last=1)
        HourPoint.objects.create(series=series, ts=ts.replace(minute=0), n=1, sum=1, min=1, max=1, last=1)
    jobs.retention(now)
    assert MinutePoint.objects.count() == 1 and HourPoint.objects.count() == 2
    ServerSettings.objects.create(organization=org, minute_retention_days=30, hour_retention_days=5)
    jobs.retention(now)
    assert HourPoint.objects.count() == 2  # hourly retention is at least the minute retention (30)


@pytest.mark.django_db
def test_retention_forgets_silent_hosts(host, settings):
    settings.WARDEN_SERVER_HOUR_RETENTION_DAYS = 30
    Host.objects.filter(pk=host.pk).update(last_seen=timezone.now() - timedelta(days=31))
    jobs.retention()
    assert not Host.objects.exists()


@pytest.mark.django_db
def test_project_retention_registry_covers_project_points(host, project):
    from warden.retention import project_data

    kinds = {k.name: k for k in project_data()}
    assert "servers.minutes" in kinds and "servers.hours" in kinds
    series = _series(host, "project.cpu", project)
    _series(host)  # host-level: not project data
    MinutePoint.objects.create(series=series, ts=timezone.now(), n=1, sum=1, min=1, max=1, last=1)
    assert kinds["servers.minutes"].for_project(project).count() == 1
