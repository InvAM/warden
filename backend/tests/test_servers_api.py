"""Servers feature: web API (hosts, detail, series, project view, alert rules, incidents, settings) and alerts
(evaluation into incidents, notifications through the alert channels)."""

from datetime import timedelta

import pytest
from django.core import mail
from django.utils import timezone

from orgs.models import Membership, Role, Team, TeamMembership
from orgs.services import create_project
from servers import alerting, jobs
from servers.models import Host, HostProject, MinutePoint, ServerAlertRule, ServerIncident, ServerNotification

from .servers_support import body, host_sample, nginx_sample, project_sample, send_metrics, unit

assert send_metrics  # fixture

API = "/api/orgs/pattern"


@pytest.fixture
def loaded(send_metrics, project):
    """A host with an hour of minute data (CPU 20 %, memory 50 %) and the project's units and vhost."""
    now = timezone.now()
    samples = []
    for minutes in range(60, -1, -1):
        ts = (now - timedelta(minutes=minutes)).timestamp()
        samples += [host_sample(ts), nginx_sample(ts, 60, 1)]
    samples.append(project_sample(now.timestamp()))
    assert send_metrics(body(samples)).status_code == 204
    return Host.objects.get()


# --- hosts --------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_list_hosts(api, member, loaded, project):
    response = api(member).get(f"{API}/servers")
    assert response.status_code == 200
    data = response.json()
    assert data["canManage"] is False and data["silentMinutes"] == 5
    host = data["hosts"][0]
    assert host["name"] == "qa-ec2" and host["status"] == "ok"
    assert host["cpu"] == 20.0 and host["memory"] == 50.0 and host["disk"]["usedPercent"] == 40.0
    assert len(host["sparkline"]) == 60 and host["sparkline"][-1] == 20.0
    assert host["projects"] == [{"id": project.pk, "slug": "backend", "name": "Backend", "platform": "django"}]
    assert host["incidents"] == {"critical": 0, "warning": 0}


@pytest.mark.django_db
def test_outsider_gets_404(api, outsider, loaded):
    assert api(outsider).get(f"{API}/servers").status_code == 404
    assert api(outsider).get(f"{API}/servers/{loaded.pk}").status_code == 404
    assert api().get(f"{API}/servers").status_code in (401, 403)


@pytest.mark.django_db
def test_silent_host(api, member, loaded):
    Host.objects.filter(pk=loaded.pk).update(last_seen=timezone.now() - timedelta(minutes=10))
    assert api(member).get(f"{API}/servers").json()["hosts"][0]["status"] == "silent"


@pytest.mark.django_db
def test_host_detail_with_project_usage(api, member, loaded, project):
    data = api(member).get(f"{API}/servers/{loaded.pk}").json()
    assert data["host"]["current"]["mounts"][0]["mount"] == "/"
    assert data["host"]["current"]["net"][0]["iface"] == "ens5"
    [link] = data["projects"]
    assert link["project"]["slug"] == "backend"
    assert [u["name"] for u in link["units"]] == ["tienda-web.service", "tienda-worker.service"]
    assert link["vhosts"]["tienda.example.com"]["requests"] == 60
    usage = link["usage"]
    assert usage["cpu"] == 3.5 and usage["memory"] == 150_000_000
    assert usage["requestsPerMin"] == 60.0 and usage["errors5xx"] == 60 and usage["p95"] == 80.0
    assert usage["diskBytes"] == 5_000_000


@pytest.mark.django_db
def test_project_details_follow_team_visibility(api, make_user, org, loaded, project):
    org.open_membership = False
    org.save()
    viewer = make_user("viewer@pattern.pe")
    Membership.objects.create(organization=org, user=viewer, role=Role.MEMBER)
    data = api(viewer).get(f"{API}/servers/{loaded.pk}").json()
    assert data["projects"] == [] and data["host"]["cpu"] == 20.0  # host-level data stays visible
    assert api(viewer).get(f"{API}/servers").json()["hosts"][0]["projects"] == []
    team = Team.objects.create(organization=org, name="Backend", slug="backend")
    team.projects.add(project)
    TeamMembership.objects.create(team=team, user=viewer)
    assert len(api(viewer).get(f"{API}/servers/{loaded.pk}").json()["projects"]) == 1


@pytest.mark.django_db
def test_series(api, member, loaded):
    response = api(member).get(f"{API}/servers/{loaded.pk}/series?metrics=cpu.percent,disk.used_percent&period=1h")
    data = response.json()
    assert data["period"] == "1h" and data["step"] == 60
    by_metric = {(s["metric"], s["target"]): s for s in data["series"]}
    cpu = by_metric[("cpu.percent", "")]
    assert cpu["unit"] == "percent" and cpu["agg"] == "gauge" and cpu["label"] == "CPU en uso"
    assert len(cpu["points"]) >= 59 and cpu["points"][-1][1] == 20.0
    assert ("disk.used_percent", "/") in by_metric
    six = api(member).get(f"{API}/servers/{loaded.pk}/series?metrics=cpu.percent&period=6h").json()
    assert six["step"] == 300 and all(p[1] == 20.0 for p in six["series"][0]["points"])


@pytest.mark.django_db
def test_series_of_a_project_and_counts_per_minute(api, member, loaded, project):
    url = f"{API}/servers/{loaded.pk}/series?metrics=http.requests,http.5xx&period=6h&project=backend"
    data = api(member).get(url).json()
    requests = next(s for s in data["series"] if s["metric"] == "http.requests")
    assert requests["perMinute"] is True and requests["project"] == "backend"
    full = [p for p in requests["points"][1:-1]]  # whole 5-minute buckets: 300 requests -> 60 per minute
    assert full and all(p[1] == 60.0 for p in full)
    url = f"{API}/projects/backend/servers/series?host={loaded.pk}&metrics=project.cpu&period=1h"
    assert api(member).get(url).json()["series"][0]["points"][-1][1] == 3.5


@pytest.mark.django_db
@pytest.mark.parametrize(
    "query", ["metrics=cpu.percent&period=2y", "metrics=nada", "period=1h", f"metrics={','.join(['cpu.percent'] * 21)}"]
)
def test_series_validation(api, member, loaded, query):
    assert api(member).get(f"{API}/servers/{loaded.pk}/series?{query}").status_code == 400


@pytest.mark.django_db
def test_delete_host_is_reserved_to_pattern(api, member, admin_user, pattern_admin, loaded):
    assert api(member).delete(f"{API}/servers/{loaded.pk}").status_code == 403
    assert api(admin_user).delete(f"{API}/servers/{loaded.pk}").status_code == 403
    assert api(pattern_admin).delete(f"{API}/servers/{loaded.pk}").status_code == 204
    assert not Host.objects.exists() and not MinutePoint.objects.exists()


@pytest.mark.django_db
def test_project_servers(api, member, loaded, project, org):
    data = api(member).get(f"{API}/projects/backend/servers").json()
    [entry] = data["hosts"]
    assert entry["host"]["name"] == "qa-ec2" and entry["usage"]["requestsPerMin"] == 60.0
    assert entry["project"]["slug"] == "backend"
    create_project(org, "Vacío", "python")
    assert api(member).get(f"{API}/projects/vacio/servers").json()["hosts"] == []


# --- alert rules, incidents, settings ------------------------------------------------------------------------


@pytest.mark.django_db
def test_rules_have_defaults(api, member, org):
    data = api(member).get(f"{API}/servers/alerts").json()
    kinds = [r["kind"] for r in data["rules"]]
    assert kinds == ["cpu", "memory", "disk", "unit_down", "unit_restart", "silent", "http_5xx"]
    cpu = data["rules"][0]
    assert (cpu["threshold"], cpu["warningThreshold"], cpu["minutes"]) == (90.0, 75.0, 5)
    assert cpu["actions"] == [{"type": "email", "target": "admins"}]
    assert cpu["description"] == "CPU sobre 90 % durante 5 min (aviso desde 75 %)"


@pytest.mark.django_db
def test_update_rules(api, member, admin_user, org):
    url = f"{API}/servers/alerts"
    change = {"rules": [{"kind": "cpu", "threshold": 95, "warningThreshold": 85, "minutes": 10}]}
    assert api(member).put(url, change, format="json").status_code == 403
    response = api(admin_user).put(url, change, format="json")
    assert response.status_code == 200
    rule = ServerAlertRule.objects.get(organization=org, kind="cpu")
    assert (rule.threshold, rule.warning_threshold, rule.minutes) == (95, 85, 10)
    slack = {"type": "slack", "url": "https://hooks.slack.com/services/T/B/secret"}
    api(admin_user).put(url, {"rules": [{"kind": "disk", "enabled": False, "actions": [slack]}]}, format="json")
    disk = ServerAlertRule.objects.get(organization=org, kind="disk")
    assert not disk.enabled and disk.actions == [slack]
    member_view = api(member).get(url).json()["rules"][2]
    assert member_view["actions"][0]["url"] == "https://hooks.slack.com/…"  # members never see webhook secrets


@pytest.mark.django_db
@pytest.mark.parametrize(
    "rule",
    [
        {"kind": "cpu", "threshold": 150},
        {"kind": "cpu", "warningThreshold": 95},  # above the critical threshold (90)
        {"kind": "silent", "threshold": 0},
        {"kind": "nada"},
        {"kind": "cpu", "actions": [{"type": "email", "target": "emails", "emails": ["no-es-correo"]}]},
        {"kind": "cpu", "enabled": "sí"},
    ],
)
def test_update_rules_validation(api, admin_user, org, rule):
    assert api(admin_user).put(f"{API}/servers/alerts", {"rules": [rule]}, format="json").status_code == 400


@pytest.mark.django_db
def test_test_notification(api, admin_user, owner, org):
    response = api(admin_user).post(f"{API}/servers/alerts/test", {}, format="json")
    assert response.status_code == 202
    assert alerting.process_notifications() == 1
    assert len(mail.outbox) == 1
    assert sorted(mail.outbox[0].to) == ["admin@pattern.pe", "owner@pattern.pe"]  # admins and owners
    assert "Prueba" in mail.outbox[0].subject


@pytest.mark.django_db
def test_settings(api, member, admin_user, settings):
    settings.WARDEN_SERVER_MINUTE_RETENTION_DAYS = 7
    url = f"{API}/servers/settings"
    data = api(member).get(url).json()
    assert data["minuteRetentionDays"] is None and data["defaults"]["minuteRetentionDays"] == 7
    assert api(member).put(url, {"minuteRetentionDays": 14}, format="json").status_code == 403
    response = api(admin_user).put(url, {"minuteRetentionDays": 14}, format="json")
    assert response.status_code == 200 and response.json()["minuteRetentionDays"] == 14
    bad = api(admin_user).put(url, {"minuteRetentionDays": 30, "hourRetentionDays": 10}, format="json")
    assert bad.status_code == 400


# --- alert evaluation ---------------------------------------------------------------------------------------


def _hot_host(send_metrics, minutes=6, cpu=95.0, mem=50.0, disk=40.0, units=None, s5xx=0):
    now = timezone.now()
    samples = []
    for m in range(minutes, -1, -1):
        ts = (now - timedelta(minutes=m)).timestamp()
        samples += [host_sample(ts, cpu=cpu, mem=mem, disk=disk), nginx_sample(ts, 100, s5xx)]
    samples.append(project_sample(now.timestamp(), units=units))
    assert send_metrics(body(samples)).status_code == 204
    return Host.objects.get()


@pytest.mark.django_db
def test_cpu_incident_opens_escalates_and_resolves(send_metrics, org, admin_user, project):
    host = _hot_host(send_metrics, cpu=80.0)
    assert alerting.evaluate(org) == {"opened": 1, "escalated": 0, "resolved": 0}
    incident = ServerIncident.objects.get()
    assert incident.rule.kind == "cpu" and incident.severity == "warning" and incident.last_value == 80.0
    _hot_host(send_metrics, cpu=97.0)
    MinutePoint.objects.filter(series__metric="cpu.percent").update(n=1, sum=97.0)
    assert alerting.evaluate(org)["escalated"] == 1
    MinutePoint.objects.filter(series__metric="cpu.percent").update(n=1, sum=10.0)
    assert alerting.evaluate(org)["resolved"] == 1
    kinds = list(ServerNotification.objects.values_list("kind", flat=True))
    assert kinds == ["opened", "escalated", "resolved"]
    alerting.process_notifications()
    assert len(mail.outbox) == 3
    assert mail.outbox[0].subject == "[Warden] qa-ec2 · CPU alta"
    assert "CPU alta en qa-ec2" in mail.outbox[0].body
    assert mail.outbox[2].subject.startswith("[Warden] qa-ec2 · Resuelto: CPU alta")
    assert host.pk == ServerIncident.objects.get().host_id


@pytest.mark.django_db
def test_short_spike_does_not_alert(send_metrics, org, project):
    _hot_host(send_metrics, minutes=1, cpu=99.0)  # 2 minutes of data, the rule needs ~5
    assert alerting.evaluate(org)["opened"] == 0


@pytest.mark.django_db
def test_disk_unit_down_and_5xx(send_metrics, org, project):
    _hot_host(
        send_metrics, cpu=10.0, disk=91.0, units=[unit(), unit("tienda-worker.service", active="failed")], s5xx=10
    )
    alerting.evaluate(org)
    found = {(i.rule.kind, i.target, i.severity) for i in ServerIncident.objects.select_related("rule")}
    assert found == {
        ("disk", "/", "critical"),
        ("unit_down", "tienda-worker.service", "critical"),
        ("http_5xx", "tienda.example.com", "critical"),
    }
    assert ServerIncident.objects.get(rule__kind="http_5xx").project == project


@pytest.mark.django_db
def test_silent_host_alert(send_metrics, org, project):
    host = _hot_host(send_metrics, cpu=10.0)
    Host.objects.filter(pk=host.pk).update(last_seen=timezone.now() - timedelta(minutes=12))
    alerting.evaluate(org)
    incident = ServerIncident.objects.get()
    assert incident.rule.kind == "silent" and incident.last_value >= 12


@pytest.mark.django_db
def test_disabled_rule_resolves_quietly(send_metrics, org, project):
    _hot_host(send_metrics, cpu=10.0, disk=91.0)
    alerting.evaluate(org)
    ServerAlertRule.objects.filter(organization=org, kind="disk").update(enabled=False)
    assert alerting.evaluate(org)["resolved"] == 1
    assert list(ServerNotification.objects.values_list("kind", flat=True)) == ["opened"]


@pytest.mark.django_db
def test_rule_without_actions_does_not_notify(send_metrics, org, project):
    alerting.ensure_rules(org)
    ServerAlertRule.objects.filter(organization=org).update(actions=[])
    _hot_host(send_metrics, cpu=10.0, disk=91.0)
    alerting.evaluate(org)
    assert ServerIncident.objects.count() == 1 and not ServerNotification.objects.exists()


@pytest.mark.django_db
def test_incidents_api_and_host_status(api, member, send_metrics, org, project):
    _hot_host(send_metrics, cpu=10.0, disk=91.0)
    jobs.evaluate_alerts()
    data = api(member).get(f"{API}/servers/incidents").json()
    assert [i["title"] for i in data["results"]] == ["Disco / casi lleno"]
    assert api(member).get(f"{API}/servers").json()["hosts"][0]["status"] == "critical"


@pytest.mark.django_db
def test_webhook_channel(send_metrics, org, project, monkeypatch):
    sent = []
    monkeypatch.setattr(alerting, "post_json", lambda url, payload: sent.append((url, payload)))
    alerting.ensure_rules(org)
    ServerAlertRule.objects.filter(organization=org, kind="disk").update(
        actions=[{"type": "webhook", "url": "https://example.com/hook"}]
    )
    _hot_host(send_metrics, cpu=10.0, disk=91.0)
    alerting.evaluate(org)
    alerting.process_notifications()
    [(url, payload)] = sent
    assert url == "https://example.com/hook"
    assert payload["event"] == "server_opened" and payload["server"]["Servidor"] == "qa-ec2"


@pytest.mark.django_db
def test_host_project_link_is_per_project(send_metrics, org, project):
    _hot_host(send_metrics)
    assert HostProject.objects.get().project == project


@pytest.mark.django_db
def test_project_disk_adds_every_folder(api, member, send_metrics, project):
    folders = [
        {"path": "/var/www/html/tienda", "bytes": 5_000_000, "files": 10, "partial": False},
        {"path": "/srv/tienda-media", "bytes": 7_000_000, "files": 20, "partial": False},
    ]
    send_metrics(body([project_sample(paths=folders)]))
    [entry] = api(member).get(f"{API}/projects/backend/servers").json()["hosts"]
    assert entry["usage"]["diskBytes"] == 12_000_000
