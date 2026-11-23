"""Seed one local project with the data the detail pages need: cron and uptime monitors with history,
session replays, a transaction profile and user feedback.

Local development only (refuses to run unless DEBUG). Replays and the profile are the captured SDK
envelopes under tests/fixtures, posted to the real envelope endpoint so they go through normal ingestion;
monitors, checks and feedback are written directly with synthetic values (no real people or URLs).
"""

import copy
import json
import random
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import Client
from django.utils import timezone

from feedback.models import FeedbackSource, FeedbackStatus, UserFeedback
from issues.models import Issue
from monitors.models import (
    CheckIn,
    CheckInStatus,
    EnvironmentStatus,
    Monitor,
    MonitorEnvironment,
    MonitorIncident,
    UptimeCheck,
    UptimeIncident,
    UptimeMonitor,
    UptimeStatus,
)
from orgs.models import Project
from replays.models import ReplaySettings

FIXTURES = Path(settings.BASE_DIR) / "tests" / "fixtures"


class Command(BaseCommand):
    help = "Add monitors, uptime checks, replays, a profile and feedback to a local demo project."

    def add_arguments(self, parser):
        parser.add_argument("--org", default="pattern")
        parser.add_argument("--project", default="tienda")
        parser.add_argument("--force", action="store_true", help="Run even when DEBUG is off.")

    def handle(self, *args, org, project, force=False, **options):
        if not settings.DEBUG and not force:
            raise CommandError("warden_demo_more is meant for local development (DEBUG=true). Use --force to override.")
        self.project = Project.objects.filter(organization__slug=org, slug=project).first()
        if self.project is None:
            raise CommandError(f"Project {org}/{project} not found (run warden_demo or create it first).")
        self.key = self.project.keys.filter(active=True).first()
        self.rng = random.Random(20261030)
        self.now = timezone.now()
        host = next((h.lstrip(".") for h in settings.ALLOWED_HOSTS if h not in ("*", "")), "localhost")
        self.client = Client(HTTP_HOST=host)

        self._crons()
        self._uptime()
        self._replays()
        self._profile()
        self._feedback()
        self.stdout.write(self.style.SUCCESS(f"Datos de demo agregados a {org}/{project}."))

    # --- monitors -------------------------------------------------------------------------

    def _crons(self):
        specs = [
            ("respaldo-nocturno", "Respaldo nocturno", "0 3 * * *", 24 * 60, 0.0),
            ("sync-inventario", "Sincronizar inventario", "*/15 * * * *", 15, 0.12),
        ]
        for slug, name, crontab, every_min, fail_rate in specs:
            monitor, _ = Monitor.objects.update_or_create(
                project=self.project,
                slug=slug,
                defaults={
                    "name": name,
                    "crontab": crontab,
                    "timezone": "America/Lima",
                    "checkin_margin": 5,
                    "max_runtime": 30,
                },
            )
            env, _ = MonitorEnvironment.objects.get_or_create(monitor=monitor, environment="production")
            monitor.checkins.all().delete()
            monitor.incidents.all().delete()
            span = timedelta(days=7)
            t = self.now - span
            last = None
            incident = None
            while t < self.now:
                roll = self.rng.random()
                status = CheckInStatus.OK
                if roll < fail_rate * 0.6:
                    status = CheckInStatus.ERROR
                elif roll < fail_rate:
                    status = CheckInStatus.MISSED
                duration = None if status == CheckInStatus.MISSED else round(self.rng.uniform(4, 90), 2)
                last = CheckIn.objects.create(
                    monitor=monitor,
                    monitor_environment=env,
                    status=status,
                    duration=duration,
                    expected_time=t,
                    created_at=t,
                    updated_at=t,
                )
                if status != CheckInStatus.OK and incident is None:
                    incident = MonitorIncident.objects.create(
                        monitor=monitor,
                        monitor_environment=env,
                        started_at=t,
                        opening_checkin=last,
                        failure_status=status,
                    )
                elif status == CheckInStatus.OK and incident is not None:
                    incident.resolved_at = t
                    incident.resolving_checkin = last
                    incident.save(update_fields=["resolved_at", "resolving_checkin"])
                    incident = None
                t += timedelta(minutes=every_min)
            env.status = EnvironmentStatus.OK if incident is None else EnvironmentStatus.ERROR
            env.last_checkin = last.created_at if last else None
            env.next_checkin = t
            env.save(update_fields=["status", "last_checkin", "next_checkin"])

    def _uptime(self):
        specs = [
            ("Tienda · página de inicio", "https://tienda.example.com/", 0.0, 180),
            ("API · estado", "https://api.example.com/health", 0.05, 95),
        ]
        for name, url, fail_rate, base_ms in specs:
            monitor, _ = UptimeMonitor.objects.update_or_create(
                project=self.project,
                url=url,
                defaults={
                    "name": name,
                    "interval_minutes": 5,
                    # Seeded history only: keep the worker from probing these example hosts.
                    "next_check_at": self.now + timedelta(days=365),
                    "ssl_expires_at": self.now + timedelta(days=41),
                },
            )
            monitor.checks.all().delete()
            monitor.incidents.all().delete()
            t = self.now - timedelta(days=2)
            incident = None
            last = None
            checks = []
            while t < self.now:
                down = self.rng.random() < fail_rate
                status_code = 503 if down else 200
                if down and incident is None:
                    incident = UptimeIncident.objects.create(
                        monitor=monitor, started_at=t, error="HTTP 503", status_code=503
                    )
                elif not down and incident is not None:
                    incident.resolved_at = t
                    incident.save(update_fields=["resolved_at"])
                    incident = None
                checks.append(
                    UptimeCheck(
                        monitor=monitor,
                        status="down" if down else "up",
                        status_code=status_code,
                        response_time_ms=int(base_ms * self.rng.uniform(0.7, 1.8)),
                        error="HTTP 503" if down else "",
                        checked_at=t,
                    )
                )
                last = t
                t += timedelta(minutes=5)
            UptimeCheck.objects.bulk_create(checks)
            monitor.status = UptimeStatus.DOWN if incident else UptimeStatus.UP
            monitor.last_checked_at = last
            monitor.save(update_fields=["status", "last_checked_at"])

    # --- envelopes ------------------------------------------------------------------------

    def _post(self, body: bytes):
        response = self.client.post(
            f"/api/{self.project.pk}/envelope/",
            data=body,
            content_type="application/x-sentry-envelope",
            HTTP_X_SENTRY_AUTH=(
                f"Sentry sentry_key={self.key.public_key}, sentry_version=7, sentry_client=warden-demo/1.0"
            ),
        )
        if response.status_code != 200:
            raise CommandError(f"Ingest failed ({response.status_code}): {response.content[:200]!r}")

    def _replays(self):
        ReplaySettings.objects.update_or_create(project=self.project, defaults={"enabled": True})
        for kind in ("plain", "buffer"):
            for path in sorted((FIXTURES / "replays" / kind).glob("*.envelope")):
                self._post(path.read_bytes())

    def _profile(self):
        item = json.loads((FIXTURES / "profiling" / "python_transaction_profile.json").read_text(encoding="utf-8"))
        for name in ("POST /api/checkout", "GET /api/products"):
            payload = copy.deepcopy(item["payload"])
            payload["timestamp"] = datetime.now(UTC).isoformat()
            payload["event_id"] = uuid.uuid4().hex
            payload["release"] = "tienda@2.4.1"
            payload["transactions"][0].update(name=name, id=uuid.uuid4().hex, trace_id=uuid.uuid4().hex)
            data = json.dumps(payload).encode()
            header = json.dumps({"type": "profile", "content_type": "application/json", "length": len(data)}).encode()
            self._post(b"\n".join([b"{}", header, data]) + b"\n")

    # --- feedback -------------------------------------------------------------------------

    def _feedback(self):
        issue = Issue.objects.filter(project=self.project).order_by("-last_seen").first()
        rows = [
            (
                "Usuaria demo",
                "demo1@example.com",
                "El pago se quedó cargando y luego salió un error. Intenté dos veces.",
                True,
                FeedbackStatus.UNRESOLVED,
            ),
            ("", "", "No encuentro dónde descargar mi boleta electrónica.", False, FeedbackStatus.UNRESOLVED),
            (
                "Usuario demo",
                "demo2@example.com",
                "El carrito vació los productos al cambiar de página.",
                True,
                FeedbackStatus.UNRESOLVED,
            ),
            ("Cliente demo", "demo3@example.com", "Ya funciona el pago, gracias.", False, FeedbackStatus.RESOLVED),
        ]
        for i, (name, email, message, linked, status) in enumerate(rows):
            UserFeedback.objects.update_or_create(
                project=self.project,
                feedback_id=uuid.uuid5(uuid.NAMESPACE_URL, f"warden-demo-feedback-{i}").hex,
                defaults={
                    "source": FeedbackSource.WIDGET,
                    "status": status,
                    "name": name,
                    "email": email,
                    "message": message,
                    "url": "https://tienda.example.com/checkout",
                    "environment": "production",
                    "release": "tienda@2.4.1",
                    "issue": issue if linked else None,
                    "event_id": issue.events.order_by("-received_at").values_list("event_id", flat=True).first() or ""
                    if (linked and issue)
                    else "",
                    "created_at": self.now - timedelta(hours=self.rng.uniform(1, 40)),
                },
            )
