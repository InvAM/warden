"""Uptime checks: SSRF-safe HTTP(S) requests, result evaluation, incidents and the periodic runner.

SSRF protection happens at connect time, for every connection (including each redirect hop): the host is
resolved, every address must be public (`ipaddress.is_global`, not multicast; IPv4-mapped IPv6 unwrapped) and
the socket connects to the validated address itself, so DNS rebinding between check and connect is not
possible. `WARDEN_UPTIME_ALLOW_PRIVATE=true` disables the check (internal services, tests). Environment
proxies are never used.
"""

import ipaddress
import logging
import re
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urljoin, urlsplit

import certifi
from django.db import transaction
from django.utils import timezone
from urllib3 import HTTPConnectionPool, HTTPSConnectionPool, Timeout
from urllib3 import exceptions as u3exc
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.util import connection as u3connection

from . import conf, notify
from .models import (
    MonitorNotificationKind,
    UptimeCheck,
    UptimeIncident,
    UptimeMonitor,
    UptimeStatus,
)

logger = logging.getLogger("warden.monitors")

MAX_REDIRECTS = 5
MAX_BODY_BYTES = 1024 * 1024
USER_AGENT = "Warden-Uptime/1.0"
REDIRECT_CODES = (301, 302, 303, 307, 308)
SENSITIVE_HEADERS = {"authorization", "cookie", "proxy-authorization"}
FORBIDDEN_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "te", "upgrade"}
_STATUS_TOKEN = re.compile(r"^(?:([1-5])xx|(\d{3})(?:-(\d{3}))?)$", re.IGNORECASE)


# --- SSRF guard ----------------------------------------------------------------------------------


class BlockedAddress(Exception):
    """The target resolves to an address uptime checks may not reach."""


def ip_allowed(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if conf.uptime_allow_private():
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def resolve_safe(host: str, port: int) -> list[tuple[int, str]]:
    """Resolve `host` and return [(family, ip)]; raise BlockedAddress if any address is not allowed."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise u3exc.NameResolutionError(host, None, exc) from exc  # type: ignore[arg-type]
    out: list[tuple[int, str]] = []
    for family, _, _, _, sockaddr in infos:
        address = sockaddr[0].split("%", 1)[0]
        ip = ipaddress.ip_address(address)
        if not ip_allowed(ip):
            raise BlockedAddress(f"La dirección {ip} de {host} es privada o interna; no se permite.")
        if (family, address) not in out:
            out.append((family, address))
    return out


class _SafeConnectMixin:
    def _new_conn(self):  # noqa: D401 (urllib3 hook)
        last_error: OSError | None = None
        for _family, address in resolve_safe(self._dns_host, self.port):
            try:
                sock = u3connection.create_connection(
                    (address, self.port),
                    self.timeout,
                    source_address=self.source_address,
                    socket_options=self.socket_options,
                )
            except TimeoutError as exc:
                raise u3exc.ConnectTimeoutError(self, f"Connection to {self.host} timed out.") from exc
            except OSError as exc:
                last_error = exc
                continue
            return sock
        raise u3exc.NewConnectionError(self, f"Failed to establish a new connection: {last_error}")


class SafeHTTPConnection(_SafeConnectMixin, HTTPConnection):
    pass


class SafeHTTPSConnection(_SafeConnectMixin, HTTPSConnection):
    peer_cert: dict | None = None

    def connect(self):
        super().connect()
        try:
            self.peer_cert = self.sock.getpeercert()
        except (AttributeError, ValueError, OSError):
            self.peer_cert = None


class SafeHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = SafeHTTPConnection


class SafeHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = SafeHTTPSConnection


# --- expected status codes -----------------------------------------------------------------------


def parse_expected_status(spec: str) -> list[tuple[int, int]]:
    """ "2xx", "200-299,301", "200, 204" -> [(lo, hi)]. Raises ValueError (Spanish message)."""
    ranges = []
    for token in (spec or "").replace(" ", "").split(","):
        if not token:
            continue
        match = _STATUS_TOKEN.match(token)
        if not match:
            raise ValueError(f"Código de estado esperado inválido: {token}.")
        klass, lo, hi = match.groups()
        if klass:
            ranges.append((int(klass) * 100, int(klass) * 100 + 99))
        else:
            low, high = int(lo), int(hi or lo)
            if not 100 <= low <= high <= 599:
                raise ValueError(f"Rango de códigos inválido: {token}.")
            ranges.append((low, high))
    if not ranges:
        raise ValueError("Indica al menos un código de estado esperado (p. ej. 2xx).")
    return ranges


def status_matches(code: int, spec: str) -> bool:
    try:
        return any(lo <= code <= hi for lo, hi in parse_expected_status(spec))
    except ValueError:
        return 200 <= code < 300


# --- certificate expiry --------------------------------------------------------------------------


def cert_expiry(peer_cert: dict | None) -> datetime | None:
    """`notAfter` of a peer certificate (as returned by `SSLSocket.getpeercert()`) as an aware datetime."""
    if not peer_cert or not peer_cert.get("notAfter"):
        return None
    try:
        return datetime.fromtimestamp(ssl.cert_time_to_seconds(peer_cert["notAfter"]), tz=UTC)
    except (ValueError, OverflowError):
        return None


def cert_days_left(expires_at: datetime | None, now: datetime | None = None) -> int | None:
    if expires_at is None:
        return None
    now = now or timezone.now()
    return int((expires_at - now).total_seconds() // 86400)


def ssl_warning_due(monitor: UptimeMonitor, now: datetime | None = None) -> bool:
    """True when the certificate expires within `ssl_warning_days` and we have not warned for this cert yet."""
    days = cert_days_left(monitor.ssl_expires_at, now)
    if days is None or monitor.ssl_warning_days <= 0:
        return False
    return days <= monitor.ssl_warning_days and monitor.ssl_notified_for != monitor.ssl_expires_at


# --- running a check -----------------------------------------------------------------------------


@dataclass
class CheckSpec:
    url: str
    method: str = "GET"
    headers: dict = field(default_factory=dict)
    body: str = ""
    timeout: float = 10
    expected_status: str = "2xx"
    response_contains: str = ""
    follow_redirects: bool = True

    @classmethod
    def from_monitor(cls, monitor: UptimeMonitor) -> "CheckSpec":
        return cls(
            url=monitor.url,
            method=monitor.method,
            headers=dict(monitor.headers or {}),
            body=monitor.body,
            timeout=monitor.timeout_seconds,
            expected_status=monitor.expected_status,
            response_contains=monitor.response_contains,
            follow_redirects=monitor.follow_redirects,
        )


@dataclass
class CheckResult:
    status: str  # "up" | "down"
    status_code: int | None = None
    response_time_ms: int | None = None
    error: str = ""
    final_url: str = ""
    ssl_expires_at: datetime | None = None


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port


def _open(url: str, method: str, headers: dict, body: bytes | None, timeout: float):
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Solo se permiten URLs http:// o https://.")
    if parts.username or parts.password:
        raise ValueError("La URL no puede incluir credenciales.")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    kwargs = {"maxsize": 1, "retries": False, "timeout": Timeout(connect=min(timeout, 10), read=timeout)}
    if parts.scheme == "https":
        pool = SafeHTTPSConnectionPool(
            parts.hostname, port, cert_reqs="CERT_REQUIRED", ca_certs=certifi.where(), **kwargs
        )
    else:
        pool = SafeHTTPConnectionPool(parts.hostname, port, **kwargs)
    response = pool.urlopen(
        method, path, body=body, headers=headers, redirect=False, preload_content=False, assert_same_host=False
    )
    return pool, response


def _error_message(exc: Exception) -> str:
    if isinstance(exc, BlockedAddress | ValueError):
        return str(exc)
    if isinstance(exc, u3exc.NameResolutionError):
        return "No se pudo resolver el nombre del host (DNS)."
    if isinstance(exc, u3exc.ConnectTimeoutError):
        return "Tiempo de espera agotado al conectar."
    if isinstance(exc, u3exc.ReadTimeoutError | TimeoutError):
        return "Tiempo de espera agotado esperando la respuesta."
    if isinstance(exc, u3exc.SSLError):
        reason = str(exc.args[0] if exc.args else exc)
        if "CERTIFICATE_VERIFY_FAILED" in reason or "certificate" in reason.lower():
            return f"Certificado SSL inválido: {reason[:200]}"
        return f"Error SSL: {reason[:200]}"
    if isinstance(exc, u3exc.NewConnectionError):
        return "No se pudo conectar con el servidor (conexión rechazada o inalcanzable)."
    if isinstance(exc, u3exc.ProtocolError):
        return "La conexión se cerró de forma inesperada."
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def run_check(spec: CheckSpec) -> CheckResult:
    """Perform one check (no database access: safe to run in worker threads)."""
    started = time.monotonic()
    url, method = spec.url, (spec.method or "GET").upper()
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    headers.update({str(k): str(v) for k, v in (spec.headers or {}).items()})
    body = spec.body.encode() if spec.body and method not in ("GET", "HEAD") else None
    first_origin = _origin(url)
    ssl_expires_at = None
    redirects = 0
    response = pool = None
    try:
        while True:
            pool, response = _open(url, method, headers, body, spec.timeout)
            if urlsplit(url).scheme == "https" and _origin(url) == first_origin and ssl_expires_at is None:
                ssl_expires_at = cert_expiry(getattr(response.connection, "peer_cert", None))
            location = response.headers.get("Location")
            if not (spec.follow_redirects and response.status in REDIRECT_CODES and location):
                break
            response.drain_conn()
            response.release_conn()
            pool.close()
            redirects += 1
            if redirects > MAX_REDIRECTS:
                return CheckResult(
                    "down",
                    response.status,
                    int((time.monotonic() - started) * 1000),
                    "Demasiadas redirecciones.",
                    url,
                    ssl_expires_at,
                )
            next_url = urljoin(url, location)
            if response.status == 303 or (response.status in (301, 302) and method not in ("GET", "HEAD")):
                method = "GET" if method != "HEAD" else "HEAD"
                body = None
                headers.pop("Content-Type", None)
            if _origin(next_url) != _origin(url):
                # Never forward credentials to another origin.
                headers = {k: v for k, v in headers.items() if k.lower() not in SENSITIVE_HEADERS}
            url = next_url

        content = b""
        if spec.response_contains and method != "HEAD":
            content = response.read(MAX_BODY_BYTES, decode_content=True) or b""
        elapsed = int((time.monotonic() - started) * 1000)
        code = response.status
        result = CheckResult("up", code, elapsed, "", url, ssl_expires_at)
        if not status_matches(code, spec.expected_status):
            result.status = "down"
            result.error = f"Código HTTP {code} no esperado (se esperaba {spec.expected_status})."
        elif spec.response_contains and spec.response_contains not in content.decode("utf-8", errors="replace"):
            result.status = "down"
            result.error = "La respuesta no contiene el texto esperado."
        return result
    except Exception as exc:  # every failure is a "down" result, never an exception for the worker
        return CheckResult(
            "down",
            None,
            int((time.monotonic() - started) * 1000),
            _error_message(exc)[:500],
            url,
            ssl_expires_at,
        )
    finally:
        if response is not None:
            try:
                response.release_conn()
            except Exception:  # pragma: no cover
                pass
        if pool is not None:
            pool.close()


# --- recording results ---------------------------------------------------------------------------


def _format_duration(seconds: int) -> str:
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {secs} s"
    return f"{secs} s"


def _monitor_info(monitor: UptimeMonitor) -> dict:
    return {"id": monitor.pk, "name": monitor.name, "url": monitor.url, "environment": monitor.environment or None}


def record_result(monitor: UptimeMonitor, result: CheckResult, now: datetime | None = None) -> UptimeCheck:
    """Store a check result and open/resolve incidents (with notifications)."""
    now = now or timezone.now()
    with transaction.atomic():
        monitor = UptimeMonitor.objects.select_for_update().select_related("project__organization").get(pk=monitor.pk)
        check = UptimeCheck.objects.create(
            monitor=monitor,
            status=result.status,
            status_code=result.status_code,
            response_time_ms=result.response_time_ms,
            error=result.error[:500],
            final_url=result.final_url[:2000],
            checked_at=now,
        )
        monitor.last_checked_at = now
        fields = ["last_checked_at", "status"]
        if urlsplit(monitor.url).scheme == "https" and result.ssl_expires_at is not None:
            monitor.ssl_expires_at = result.ssl_expires_at
            fields.append("ssl_expires_at")

        need_down = max(1, monitor.failure_threshold)
        need_up = max(1, monitor.recovery_threshold)
        recent = list(
            UptimeCheck.objects.filter(monitor=monitor)
            .order_by("-checked_at", "-id")
            .values_list("status", "checked_at")[: max(need_down, need_up)]
        )
        incident = UptimeIncident.objects.filter(monitor=monitor, resolved_at__isnull=True).first()
        if incident is None:
            window = recent[:need_down]
            if len(window) == need_down and all(s == "down" for s, _ in window):
                incident = UptimeIncident.objects.create(
                    monitor=monitor,
                    started_at=min(t for _, t in window),
                    error=result.error[:500],
                    status_code=result.status_code,
                )
                monitor.status = UptimeStatus.DOWN
                _notify_down(monitor, incident, result)
            elif result.status == "up" or monitor.status == UptimeStatus.DOWN:
                # Failures below the threshold keep the previous state (pending stays pending).
                monitor.status = UptimeStatus.UP
        else:
            window = recent[:need_up]
            if len(window) == need_up and all(s == "up" for s, _ in window):
                incident.resolved_at = now
                incident.save(update_fields=["resolved_at"])
                monitor.status = UptimeStatus.UP
                _notify_up(monitor, incident)
            else:
                monitor.status = UptimeStatus.DOWN

        if ssl_warning_due(monitor, now):
            _notify_ssl(monitor, now)
            monitor.ssl_notified_for = monitor.ssl_expires_at
            fields.append("ssl_notified_for")
        monitor.save(update_fields=fields)
    return check


def _notify_down(monitor: UptimeMonitor, incident: UptimeIncident, result: CheckResult) -> None:
    notify.queue(
        MonitorNotificationKind.UPTIME_DOWN,
        monitor,
        subject=f"[Warden] {monitor.project.name} · Caído: {monitor.name}",
        headline=f"«{monitor.name}» está caído",
        details=[
            ("Proyecto", monitor.project.name),
            ("URL", monitor.url),
            ("Entorno", monitor.environment or "-"),
            ("Error", result.error or "-"),
            ("Código HTTP", str(result.status_code) if result.status_code else "-"),
        ],
        url=notify.uptime_url(monitor),
        extra={
            "monitor": _monitor_info(monitor),
            "incident": {"id": incident.pk, "startedAt": incident.started_at.isoformat(), "resolvedAt": None},
        },
    )


def _notify_up(monitor: UptimeMonitor, incident: UptimeIncident) -> None:
    downtime = incident.downtime_seconds
    notify.queue(
        MonitorNotificationKind.UPTIME_UP,
        monitor,
        subject=f"[Warden] {monitor.project.name} · Recuperado: {monitor.name}",
        headline=f"«{monitor.name}» volvió a estar disponible",
        details=[
            ("Proyecto", monitor.project.name),
            ("URL", monitor.url),
            ("Entorno", monitor.environment or "-"),
            ("Tiempo caído", _format_duration(downtime)),
        ],
        url=notify.uptime_url(monitor),
        extra={
            "monitor": _monitor_info(monitor),
            "incident": {
                "id": incident.pk,
                "startedAt": incident.started_at.isoformat(),
                "resolvedAt": incident.resolved_at.isoformat() if incident.resolved_at else None,
                "downtimeSeconds": downtime,
            },
        },
    )


def _notify_ssl(monitor: UptimeMonitor, now: datetime) -> None:
    days = cert_days_left(monitor.ssl_expires_at, now)
    when = "ya venció" if days is not None and days < 0 else f"vence en {days} días"
    notify.queue(
        MonitorNotificationKind.SSL_EXPIRY,
        monitor,
        subject=f"[Warden] {monitor.project.name} · Certificado SSL por vencer: {monitor.name}",
        headline=f"El certificado SSL de «{monitor.name}» {when}",
        details=[
            ("Proyecto", monitor.project.name),
            ("URL", monitor.url),
            ("Vence", monitor.ssl_expires_at.strftime("%Y-%m-%d %H:%M UTC") if monitor.ssl_expires_at else "-"),
        ],
        url=notify.uptime_url(monitor),
        extra={"monitor": _monitor_info(monitor), "sslDaysLeft": days},
    )


# --- periodic runner -----------------------------------------------------------------------------


def _claim_due(now: datetime) -> list[UptimeMonitor]:
    with transaction.atomic():
        due = list(
            UptimeMonitor.objects.select_for_update(skip_locked=True)
            .filter(active=True, next_check_at__lte=now)
            .order_by("next_check_at", "id")[: conf.uptime_batch()]
        )
        for monitor in due:
            monitor.next_check_at = now + timedelta(minutes=max(1, monitor.interval_minutes))
            UptimeMonitor.objects.filter(pk=monitor.pk).update(next_check_at=monitor.next_check_at)
    return due


def run_due_checks(now: datetime | None = None) -> int:
    """Run the due checks concurrently (bounded pool, HTTP only in threads) and record them here."""
    now = now or timezone.now()
    due = _claim_due(now)
    if not due:
        return 0
    specs = [CheckSpec.from_monitor(m) for m in due]
    with ThreadPoolExecutor(max_workers=min(conf.uptime_workers(), len(specs)), thread_name_prefix="uptime") as pool:
        results = list(pool.map(run_check, specs))
    for monitor, result in zip(due, results, strict=True):
        try:
            record_result(monitor, result)
        except Exception:
            logger.exception("could not record uptime check for monitor %s", monitor.pk)
    return len(due)
