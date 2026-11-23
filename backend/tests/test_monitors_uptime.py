"""Uptime checks against local HTTP(S) servers: status/content matching, redirects, SSRF blocking, timeouts,
certificate expiry, incidents and the periodic runner."""

import ipaddress
import shutil
import ssl
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from django.utils import timezone

from monitors import uptime
from monitors.models import MonitorNotification, UptimeCheck, UptimeIncident, UptimeMonitor
from monitors.uptime import (
    CheckResult,
    CheckSpec,
    cert_days_left,
    cert_expiry,
    ip_allowed,
    parse_expected_status,
    record_result,
    run_check,
    run_due_checks,
    ssl_warning_due,
    status_matches,
)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes = b"", headers: dict | None = None):
        self.send_response(code)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _route(self):
        server = self.server
        # Always drain the request body: a redirect that leaves it unread makes Windows reset the connection.
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        path = self.path.split("?", 1)[0]
        if path == "/ok":
            return self._send(200, b"hello warden, all systems nominal")
        if path.startswith("/status/"):
            return self._send(int(path.rsplit("/", 1)[1]), b"status")
        if path == "/redirect":
            return self._send(302, headers={"Location": "/ok"})
        if path == "/redirect-loop":
            return self._send(302, headers={"Location": "/redirect-loop"})
        if path == "/redirect-private":
            return self._send(302, headers={"Location": f"http://127.0.0.2:{server.server_port}/ok"})
        if path == "/redirect-metadata":
            return self._send(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        if path == "/redirect-other-origin":
            return self._send(302, headers={"Location": f"http://localhost:{server.server_port}/echo"})
        if path == "/redirect-same-origin":
            return self._send(307, headers={"Location": "/echo"})
        if path == "/see-other":
            return self._send(303, headers={"Location": "/echo"})
        if path == "/echo":
            auth = self.headers.get("Authorization") or "-"
            return self._send(200, f"{self.command} auth={auth} body={body.decode()}".encode())
        if path == "/slow":
            time.sleep(3)
            return self._send(200, b"late")
        return self._send(404, b"not found")

    do_GET = do_POST = do_HEAD = do_PUT = _route


@pytest.fixture(scope="module")
def http_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def allow_private(settings):
    settings.WARDEN_UPTIME_ALLOW_PRIVATE = True


@pytest.fixture
def block_private(settings):
    settings.WARDEN_UPTIME_ALLOW_PRIVATE = False


# --- evaluation ----------------------------------------------------------------------------------


def test_up_with_content_match(http_server, allow_private):
    result = run_check(CheckSpec(f"{http_server}/ok", response_contains="all systems"))
    assert (result.status, result.status_code, result.error) == ("up", 200, "")
    assert result.response_time_ms is not None


def test_content_mismatch_is_down(http_server, allow_private):
    result = run_check(CheckSpec(f"{http_server}/ok", response_contains="database error"))
    assert result.status == "down" and "texto esperado" in result.error


def test_unexpected_status_is_down_and_custom_expectations(http_server, allow_private):
    result = run_check(CheckSpec(f"{http_server}/status/503"))
    assert (result.status, result.status_code) == ("down", 503)
    assert "503" in result.error
    assert run_check(CheckSpec(f"{http_server}/status/404", expected_status="2xx,404")).status == "up"
    assert run_check(CheckSpec(f"{http_server}/status/201", expected_status="200")).status == "down"


def test_redirects_followed_or_not(http_server, allow_private):
    followed = run_check(CheckSpec(f"{http_server}/redirect"))
    assert followed.status == "up" and followed.final_url.endswith("/ok")
    not_followed = run_check(CheckSpec(f"{http_server}/redirect", follow_redirects=False))
    assert (not_followed.status, not_followed.status_code) == ("down", 302)
    as_expected = run_check(CheckSpec(f"{http_server}/redirect", follow_redirects=False, expected_status="3xx"))
    assert as_expected.status == "up"


def test_redirect_loop_is_down(http_server, allow_private):
    result = run_check(CheckSpec(f"{http_server}/redirect-loop"))
    assert result.status == "down" and "redirecciones" in result.error


def test_method_body_and_redirect_semantics(http_server, allow_private):
    headers = {"Authorization": "Bearer s3cret"}
    same = run_check(
        CheckSpec(
            f"{http_server}/redirect-same-origin",
            "POST",
            headers,
            '{"a":1}',
            response_contains='POST auth=Bearer s3cret body={"a":1}',
        )
    )
    assert same.status == "up", same.error
    see_other = run_check(
        CheckSpec(f"{http_server}/see-other", "POST", {}, "payload", response_contains="GET auth=- body=")
    )
    assert see_other.status == "up", see_other.error


def test_credentials_are_dropped_on_cross_origin_redirect(http_server, allow_private):
    spec = CheckSpec(f"{http_server}/redirect-other-origin", headers={"Authorization": "Bearer s3cret"})
    spec.response_contains = "auth=-"
    result = run_check(spec)
    assert result.status == "up", result.error


def test_timeout(http_server, allow_private):
    started = time.monotonic()
    result = run_check(CheckSpec(f"{http_server}/slow", timeout=1))
    assert result.status == "down" and "Tiempo de espera" in result.error
    assert time.monotonic() - started < 2.5


def test_connection_refused_and_dns_failure(allow_private):
    refused = run_check(CheckSpec("http://127.0.0.1:9/", timeout=2))
    assert refused.status == "down" and refused.error
    dns = run_check(CheckSpec("http://does-not-exist.invalid/", timeout=2))
    assert dns.status == "down" and "DNS" in dns.error


def test_invalid_urls_are_down():
    assert run_check(CheckSpec("ftp://example.com/")).status == "down"
    assert "credenciales" in run_check(CheckSpec("http://user:pw@example.com/")).error


# --- SSRF ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fd00:ec2::254",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
def test_private_addresses_are_blocked(address, block_private):
    assert not ip_allowed(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8"])
def test_public_addresses_are_allowed(address, block_private):
    assert ip_allowed(ipaddress.ip_address(address))


def test_setting_allows_private(allow_private):
    assert ip_allowed(ipaddress.ip_address("10.0.0.1"))


def test_loopback_target_is_refused(http_server, block_private):
    for url in (f"{http_server}/ok", http_server.replace("127.0.0.1", "localhost") + "/ok"):
        result = run_check(CheckSpec(url))
        assert result.status == "down"
        assert "no se permite" in result.error


def test_metadata_ip_is_refused(block_private):
    result = run_check(CheckSpec("http://169.254.169.254/latest/meta-data/", timeout=2))
    assert result.status == "down" and "169.254.169.254" in result.error


def test_redirect_targets_are_rechecked(http_server, block_private, monkeypatch):
    # Pretend only the test server's address is public: the redirect hop to another private address is refused.
    monkeypatch.setattr(uptime, "ip_allowed", lambda ip: str(ip) == "127.0.0.1")
    assert run_check(CheckSpec(f"{http_server}/ok")).status == "up"
    for path in ("/redirect-private", "/redirect-metadata"):
        result = run_check(CheckSpec(f"{http_server}{path}", timeout=2))
        assert result.status == "down"
        assert "no se permite" in result.error


# --- expected status parsing ---------------------------------------------------------------------


def test_parse_expected_status():
    assert parse_expected_status("2xx") == [(200, 299)]
    assert parse_expected_status("200-204, 301,4XX") == [(200, 204), (301, 301), (400, 499)]
    for bad in ("", "abc", "600", "299-200", "6xx"):
        with pytest.raises(ValueError):
            parse_expected_status(bad)
    assert status_matches(204, "200-204") and not status_matches(205, "200-204")


# --- certificates --------------------------------------------------------------------------------


def test_cert_expiry_parsing_and_days_left():
    expires = cert_expiry({"notAfter": "Jun  1 12:00:00 2027 GMT"})
    assert expires == datetime(2027, 6, 1, 12, 0, tzinfo=UTC)
    assert cert_expiry({}) is None and cert_expiry(None) is None and cert_expiry({"notAfter": "garbage"}) is None
    assert cert_days_left(expires, datetime(2027, 5, 22, 12, 0, tzinfo=UTC)) == 10
    assert cert_days_left(expires, datetime(2027, 6, 2, 12, 0, tzinfo=UTC)) == -1


@pytest.fixture
def uptime_monitor(project):
    return UptimeMonitor.objects.create(
        project=project, name="API", url="https://api.example.com/health", notify_all_members=True
    )


def test_ssl_warning_is_sent_once_per_certificate(uptime_monitor, member):
    now = timezone.now()
    soon = now + timedelta(days=5)
    record_result(uptime_monitor, CheckResult("up", 200, 50, ssl_expires_at=soon), now)
    uptime_monitor.refresh_from_db()
    assert uptime_monitor.ssl_expires_at == soon
    assert MonitorNotification.objects.filter(kind="ssl_expiry").count() == 1
    assert not ssl_warning_due(uptime_monitor, now)
    record_result(uptime_monitor, CheckResult("up", 200, 50, ssl_expires_at=soon), now)
    assert MonitorNotification.objects.filter(kind="ssl_expiry").count() == 1
    renewed = now + timedelta(days=90)
    record_result(uptime_monitor, CheckResult("up", 200, 50, ssl_expires_at=renewed), now)
    assert MonitorNotification.objects.filter(kind="ssl_expiry").count() == 1
    uptime_monitor.refresh_from_db()
    uptime_monitor.ssl_warning_days = 0
    assert not ssl_warning_due(uptime_monitor, now)


@pytest.fixture(scope="module")
def https_server(tmp_path_factory):
    if not shutil.which("openssl"):
        pytest.skip("openssl is not installed")
    directory = tmp_path_factory.mktemp("tls")
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(cert),
            "-days", "30", "-subj", "/CN=127.0.0.1",
            "-addext", "subjectAltName=IP:127.0.0.1",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,digitalSignature,keyCertSign",
        ],
        check=True,
        capture_output=True,
        env={"MSYS_NO_PATHCONV": "1", **__import__("os").environ},
    )  # fmt: skip
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{server.server_port}", str(cert)
    server.shutdown()
    server.server_close()


def test_https_certificate_expiry_is_read(https_server, allow_private, monkeypatch):
    url, cert_path = https_server
    untrusted = run_check(CheckSpec(f"{url}/ok"))
    assert untrusted.status == "down" and "SSL" in untrusted.error

    monkeypatch.setattr(uptime.certifi, "where", lambda: cert_path)
    result = run_check(CheckSpec(f"{url}/ok"))
    assert result.status == "up", result.error
    days = cert_days_left(result.ssl_expires_at)
    assert days in (29, 30)


# --- incidents and the runner --------------------------------------------------------------------


def test_incident_thresholds_and_downtime(uptime_monitor, member):
    uptime_monitor.failure_threshold = 2
    uptime_monitor.save()
    t0 = timezone.now() - timedelta(minutes=30)
    record_result(uptime_monitor, CheckResult("down", 500, 10, "HTTP 500"), t0)
    uptime_monitor.refresh_from_db()
    assert uptime_monitor.status == "pending" and not UptimeIncident.objects.exists()
    record_result(uptime_monitor, CheckResult("down", 500, 10, "HTTP 500"), t0 + timedelta(minutes=1))
    incident = UptimeIncident.objects.get()
    assert incident.started_at == t0
    uptime_monitor.refresh_from_db()
    assert uptime_monitor.status == "down"
    record_result(uptime_monitor, CheckResult("up", 200, 10), t0 + timedelta(minutes=11))
    incident.refresh_from_db()
    assert incident.downtime_seconds == 660
    uptime_monitor.refresh_from_db()
    assert uptime_monitor.status == "up"
    assert list(MonitorNotification.objects.order_by("id").values_list("kind", flat=True)) == [
        "uptime_down",
        "uptime_up",
    ]


def test_run_due_checks_concurrently(project, http_server, allow_private, settings):
    settings.WARDEN_UPTIME_WORKERS = 4
    monitors = [
        UptimeMonitor.objects.create(project=project, name=f"m{i}", url=f"{http_server}/ok", interval_minutes=5)
        for i in range(6)
    ]
    UptimeMonitor.objects.create(project=project, name="down", url=f"{http_server}/status/500")
    UptimeMonitor.objects.create(project=project, name="inactive", url=f"{http_server}/ok", active=False)
    assert run_due_checks() == 7
    assert UptimeCheck.objects.filter(status="up").count() == 6
    assert UptimeCheck.objects.filter(status="down").count() == 1
    assert UptimeIncident.objects.count() == 1
    assert run_due_checks() == 0  # not due again before the interval
    monitors[0].refresh_from_db()
    assert monitors[0].next_check_at > timezone.now() + timedelta(minutes=4)
