"""End-to-end: the real warden-agent process (`--once`, `--check`) against a live Warden, and the `/agent/` files."""

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from logs.models import LogEntry, LogStream
from orgs.models import Membership, Organization, Role
from orgs.services import create_project

from .agent_support import AGENT_DIR, AGENT_PATH, wa
from .test_agent_metrics import root, systemctl

assert root and systemctl  # fixtures (fake /proc + cgroup tree, fake systemctl)


@pytest.fixture
def warden(live_server):
    org = Organization.objects.create(name="Pattern")
    project = create_project(org, "Tienda", "python")
    user = User.objects.create_user(email="owner@pattern.pe", name="Olga")
    Membership.objects.create(organization=org, user=user, role=Role.OWNER)
    key = project.keys.get()
    client = APIClient()
    client.force_login(user)
    return {"url": live_server.url, "project": project, "key": key.public_key, "org": org, "api": client}


def write_config(tmp_path, warden, sources: str, key: str | None = None) -> str:
    host = warden["url"].split("://", 1)[1]
    text = f"""
state_dir = "{(tmp_path / "state").as_posix()}"
[labels]
host = "srv-qa-1"
env = "qa"
[delivery]
batch_max_wait = 0.2
backoff_base = 0.05
backoff_max = 0.2
[[projects]]
name = "tienda"
dsn = "http://{key or warden["key"]}@{host}/{warden["project"].pk}"
labels = {{ app = "tienda" }}
{sources}
"""
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def run_agent(config: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(AGENT_PATH), "--config", config, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},  # Windows consoles default to cp1252; servers run in UTF-8
        timeout=120,
    )


@pytest.mark.django_db(transaction=True)
def test_agent_once_ships_files_to_warden(tmp_path, warden):
    access = tmp_path / "warden.access.log"
    access.write_bytes(
        b'203.0.113.9 - - [28/Oct/2026:10:00:00 -0500] "GET /api/0/projects/?q=1 HTTP/1.1" 200 512 "-" "curl/8"\n'
        b'203.0.113.9 - - [28/Oct/2026:10:00:01 -0500] "POST /api/7/envelope/ HTTP/1.1" 502 157 "-" "sentry"\n'
    )
    app_log = tmp_path / "app.log"
    app_log.write_bytes(
        b"2026-10-28 10:00:02 INFO Pedido 55 pagado por ana@pattern.pe\n"
        b"2026-10-28 10:00:03 ERROR Fallo al cobrar\n"
        b"Traceback (most recent call last):\n"
        b'  File "pagos.py", line 3, in cobrar\n'
        b"ValueError: tarjeta\n"
        b"2026-10-28 10:00:04 INFO password=hunter2 fin\n"
    )
    sources = f"""
  [[projects.sources]]
  name = "nginx-access"
  type = "file"
  paths = ["{access.as_posix()}"]
  parser = "nginx_combined"
  from_beginning = true
  labels = {{ source = "nginx", log = "access" }}

  [[projects.sources]]
  name = "app"
  type = "file"
  paths = ["{(tmp_path / "*.log").as_posix()}"]
  exclude = ["*.access.log"]
  multiline = true
  from_beginning = true
  redact = ["password=\\\\S+"]
"""
    config = write_config(tmp_path, warden, sources)
    result = run_agent(config, "--once")
    assert result.returncode == 0, result.stderr
    assert "enviadas=" in result.stderr

    rows = list(LogEntry.objects.filter(project=warden["project"]).select_related("stream").order_by("id"))
    by_body = {row.body: row for row in rows}
    assert len(rows) == 5, [r.body for r in rows]
    nginx_ok = next(r for r in rows if " 200 " in r.body)
    assert nginx_ok.severity == "info" and nginx_ok.attributes["path"] == "/api/0/projects/"  # no query string
    error_502 = next(r for r in rows if " 502 " in r.body)
    assert error_502.severity == "error"
    assert error_502.attributes["status"] == "502" and error_502.attributes["path"] == "/api/7/envelope/"
    assert error_502.stream.labels == {
        "host": "srv-qa-1",
        "env": "qa",
        "app": "tienda",
        "source": "nginx",
        "log": "access",
    }
    assert error_502.environment == "qa" and error_502.source == "loki"

    traceback = next(r for r in rows if r.body.startswith("2026-10-28 10:00:03"))
    assert traceback.body.endswith("ValueError: tarjeta") and traceback.body.count("\n") == 3
    assert traceback.severity == "error"
    assert traceback.attributes["filename"] == str(app_log.as_posix()) or traceback.attributes["filename"].endswith(
        "app.log"
    )
    assert traceback.stream.labels["source"] == "app"
    assert "2026-10-28 10:00:02 INFO Pedido 55 pagado por [email]" in by_body  # Warden's own scrubber
    assert "2026-10-28 10:00:04 INFO [REDACTED] fin" in by_body  # agent-side redaction
    assert LogStream.objects.filter(project=warden["project"]).count() == 2

    # The web API sees them, filtered by the agent's labels.
    org, slug = warden["org"].slug, warden["project"].slug
    response = warden["api"].get(
        f"/api/orgs/{org}/projects/{slug}/logs", {"query": '{source="nginx"} |= "502"', "period": "30d"}
    )
    assert response.status_code == 200
    assert [r["body"] for r in response.json()["results"]] == [error_502.body]

    # A second run ships only what was appended (positions persisted, no duplicates).
    with open(app_log, "ab") as fh:
        fh.write(b"2026-10-28 10:00:05 WARN nueva\n")
    assert run_agent(config, "--once").returncode == 0
    assert LogEntry.objects.filter(project=warden["project"]).count() == 6
    assert LogEntry.objects.get(body="2026-10-28 10:00:05 WARN nueva").severity == "warn"


@pytest.mark.django_db(transaction=True)
def test_agent_check_reports_ok_and_bad_key(tmp_path, warden):
    log = tmp_path / "app.log"
    log.write_bytes(b"")
    sources = f"""
  [[projects.sources]]
  type = "file"
  paths = ["{log.as_posix()}"]
"""
    ok = run_agent(write_config(tmp_path, warden, sources), "--check")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "OK     proyecto 'tienda'" in ok.stdout and "Warden aceptó la clave" in ok.stdout
    assert warden["key"] not in ok.stdout  # the key is masked
    assert "Todo listo." in ok.stdout
    bad = run_agent(write_config(tmp_path, warden, sources, key="f" * 32), "--check")
    assert bad.returncode == 1
    assert "ERROR  proyecto 'tienda'" in bad.stdout and "401" in bad.stdout
    assert not LogEntry.objects.exists()


def test_agent_files_are_served(client):
    response = client.get("/agent/warden_agent.py")
    assert response.status_code == 200
    script = (AGENT_DIR / "warden_agent.py").read_bytes()
    assert response.content == script
    assert response["Content-Type"] == "text/plain; charset=utf-8"
    assert response["X-Warden-Agent-Version"] == wa.__version__
    assert response["X-Warden-Agent-Sha256"] == hashlib.sha256(script).hexdigest()
    for name in ("warden-agent.example.toml", "warden-agent.service", "README.md"):
        served = client.get(f"/agent/{name}")
        assert served.status_code == 200 and served.content == (AGENT_DIR / name).read_bytes()
    assert client.get("/agent/version").json() == {
        "version": wa.__version__,
        "sha256": response["X-Warden-Agent-Sha256"],
    }
    assert client.get("/agent/settings.py").status_code == 404
    assert b"DJANGO_SETTINGS_MODULE" not in client.get("/agent/..%2Fbackend%2Fmanage.py").content
    assert client.post("/agent/warden_agent.py").status_code == 405
    assert client.head("/agent/warden_agent.py").status_code == 200


def test_agent_files_missing_directory(client, settings, tmp_path):
    settings.WARDEN_AGENT_DIR = tmp_path / "nada"
    assert client.get("/agent/warden_agent.py").status_code == 404
    assert client.get("/agent/version").status_code == 404


@pytest.mark.django_db
def test_logs_settings_expose_agent_urls(api, owner, project, settings):
    settings.WARDEN_PUBLIC_URL = "https://warden.example.com"
    data = api(owner).get(f"/api/orgs/{project.organization.slug}/projects/{project.slug}/logs/settings").json()
    assert data["wardenUrl"] == "https://warden.example.com"
    assert data["agentUrl"] == "https://warden.example.com/agent/"
    assert data["agentVersion"] == wa.__version__


@pytest.mark.django_db(transaction=True)
def test_agent_once_ships_metrics_to_warden(tmp_path, warden, root, systemctl):
    """The real agent (`--once`) with metrics read from a fixture /proc + cgroup tree, into Warden's servers app."""
    from servers.models import Host, HostProject, MinutePoint

    access = tmp_path / "tienda.access.log"
    stamp = time.strftime("%d/%b/%Y:%H:%M:%S +0000", time.gmtime(time.time() - 5))
    access.write_text(
        f'203.0.113.9 - - [{stamp}] "GET / HTTP/1.1" 200 512 "-" "curl/8" rt=0.120\n'
        f'203.0.113.9 - - [{stamp}] "GET /x HTTP/1.1" 502 10 "-" "curl/8" rt=2.000\n',
        encoding="utf-8",
    )
    systemctl_toml = ", ".join(f'"{Path(p).as_posix()}"' for p in systemctl)
    sources = f"""
  [projects.metrics]
  units = ["tienda-*"]
  nginx_vhost = "tienda.example.com"
  paths = ["{(root / "etc").as_posix()}"]

  [[projects.sources]]
  name = "nginx-access"
  type = "file"
  paths = ["{access.as_posix()}"]
  parser = "nginx_combined"
  from_beginning = true

[metrics]
root = "{root.as_posix()}"
systemctl = [{systemctl_toml}]
"""
    config = write_config(tmp_path, warden, sources)
    check = run_agent(config, "--check")
    assert check.returncode == 0, check.stdout + check.stderr
    assert "Warden acepta métricas" in check.stdout and "servidor 'srv-qa-1'" in check.stdout
    result = run_agent(config, "--once")
    assert result.returncode == 0, result.stderr
    assert "métricas: enviadas=" in result.stderr

    host = Host.objects.get(organization=warden["org"])
    assert host.name == "srv-qa-1" and host.os == "Debian GNU/Linux 13 (trixie)" and host.cpu_count == 2
    assert host.agent_version == wa.__version__ and host.current["memory"]["usedPercent"] == 75.0
    link = HostProject.objects.get(host=host)
    assert link.project == warden["project"]
    assert [u["name"] for u in link.current["units"]] == ["tienda-web.service", "tienda-worker.service"]
    points = MinutePoint.objects.filter(series__host=host)
    assert points.filter(series__metric="mem.used_percent").exists()
    requests = points.filter(series__metric="http.requests", series__target="tienda.example.com")
    series = sorted(set(points.values_list("series__metric", "series__target")))
    assert [p.sum for p in requests] == [2], (series, result.stderr)
    assert points.get(series__metric="http.5xx").sum == 1
    assert points.get(series__metric="http.max").last == 2000.0

    org, slug = warden["org"].slug, warden["project"].slug
    data = warden["api"].get(f"/api/orgs/{org}/projects/{slug}/servers").json()
    assert data["hosts"][0]["host"]["name"] == "srv-qa-1"
    assert data["hosts"][0]["usage"]["errors5xx"] == 1
