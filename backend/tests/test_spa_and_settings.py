import os
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command

from issues.models import Event, Issue, IssueStatus
from orgs.models import Membership, Organization
from warden import spa

BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture
def dist(tmp_path, settings):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(
        "<!doctype html><html><head><script>document.documentElement.dataset.theme='dark'</script>"
        '<script type="module" src="/assets/index-abc12345.js"></script></head>'
        '<body><div id="root"></div></body></html>',
        encoding="utf-8",
    )
    settings.FRONTEND_DIST = tmp_path
    spa._cache.clear()
    yield tmp_path
    spa._cache.clear()


def test_spa_fallback_serves_index(client, dist):
    response = client.get("/pattern/backend/issues/12")
    assert response.status_code == 200
    assert b'<div id="root">' in response.content
    assert response["Cache-Control"] == "no-cache"
    csp = response["Content-Security-Policy"]
    assert "script-src 'self' https://accounts.google.com/gsi/client 'sha256-" in csp
    assert "frame-ancestors 'none'" in csp


def test_spa_root_and_login(client, dist):
    assert client.get("/").status_code == 200
    assert client.get("/login").status_code == 200


def test_missing_asset_is_404(client, dist):
    assert client.get("/assets/missing.js").status_code == 404


def test_spa_only_get(client, dist):
    assert client.post("/pattern").status_code == 405


def test_frontend_not_built(client, settings, tmp_path):
    settings.FRONTEND_DIST = tmp_path / "nope"
    spa._cache.clear()
    response = client.get("/pattern")
    assert response.status_code == 200
    assert "no está compilado".encode() in response.content


def test_security_headers(client, dist):
    response = client.get("/")
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["X-Frame-Options"] == "DENY"
    assert response["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert response["Cross-Origin-Opener-Policy"] == "same-origin-allow-popups"


def test_api_is_not_served_by_spa(client):
    response = client.get("/api/unknown/route")
    assert response.status_code == 404
    assert response["Content-Type"].startswith("application/json")


def test_django_admin_mounted(client):
    response = client.get("/django-admin/")
    assert response.status_code == 302
    assert "/django-admin/login/" in response["Location"]


def _run_settings(env: dict) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "DEBUG", "TRUST_PROXY"))}
    clean.update(env)
    code = "import django; django.setup(); from django.conf import settings; print(settings.SESSION_COOKIE_SECURE)"
    return subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND, env=clean, capture_output=True, text=True, timeout=60
    )


def test_secret_key_required_without_debug():
    result = _run_settings({"DJANGO_SETTINGS_MODULE": "warden.settings", "DEBUG": "false"})
    assert result.returncode != 0
    assert "DJANGO_SECRET_KEY is required" in result.stderr


def test_trust_proxy_enables_secure_cookies():
    result = _run_settings(
        {
            "DJANGO_SETTINGS_MODULE": "warden.settings",
            "DEBUG": "false",
            "DJANGO_SECRET_KEY": "x" * 60,
            "TRUST_PROXY": "true",
        }
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"


def test_warden_demo_command(db, django_capture_on_commit_callbacks):
    out = StringIO()
    with django_capture_on_commit_callbacks(execute=True):
        call_command("warden_demo", "--force", stdout=out)
    org = Organization.objects.get(slug="pattern")
    assert Membership.objects.get(organization=org, user__email="dev@pattern.pe").role == "owner"
    assert set(org.projects.values_list("slug", flat=True)) == {"backend", "web"}
    events = Event.objects.count()
    assert 40 <= events <= 50
    assert Issue.objects.filter(project__slug="backend").count() == 5
    assert Issue.objects.filter(project__slug="web").count() == 4
    regressed = Issue.objects.get(title="ZeroDivisionError: division by zero")
    assert regressed.status == IssueStatus.UNRESOLVED
    assert any(n.payload.get("reasons") == ["regression"] for n in regressed.notifications.all())
    assert set(Event.objects.values_list("environment", flat=True)) == {"production", "staging"}

    # Re-running is safe: duplicate event ids are ignored.
    call_command("warden_demo", "--force", stdout=StringIO())
    assert Event.objects.count() == events
