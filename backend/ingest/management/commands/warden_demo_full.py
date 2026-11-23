"""Fill a local Warden with rich, synthetic demo data for every view (issues, performance, AI, logs, servers,
releases, alerts, monitors, replays, profiles, feedback, teams, members, audit, tokens, integrations, privacy).

Local development only: refuses to run unless DEBUG (or --force). Everything is synthetic: example.com hosts
and demo names; the only e-mail domain used for people is @example.com (plus the dev login user).

Events, transactions, AI spans and SDK logs go through the real envelope endpoint, server metrics through the
metrics ingestion, nginx/journald logs through the Loki push endpoint, so the data is processed end to end
(normalization, grouping, privacy scrubbers). Releases, alert rules and history, organization settings and
monitors (via `warden_demo_more`) are written directly.

    manage.py warden_demo_full            # add data (safe to run again: projects are reset first with --reset)
    manage.py warden_demo_full --reset    # wipe the demo projects' issues/events/logs/metrics and rebuild
"""

import base64
import json
import math
import random
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test import Client
from django.utils import timezone

from access.models import AuditLogEntry
from accounts.services import upsert_user
from alerts.models import AlertRule, MetricAlert, MetricAlertSample, MetricIncident, RuleFireHistory
from apitokens.models import OrgAuthToken, UserApiToken
from apitokens.tokens import generate_org_token, generate_user_token, hash_token
from integrations.models import Integration, Provider
from integrations.models import Repository as IntegrationRepository
from issues.models import Issue, IssueStatus
from orgs.models import Invitation, Membership, Organization, Project, Role, Team, TeamMembership, TeamRole
from orgs.services import create_project
from privacy.models import PrivacySettings
from privacy.rules import validate_custom_rules
from releases.models import Deploy
from releases.services import get_or_create_release, set_commits

DEV_EMAIL = "dev@pattern.pe"
PEOPLE = [
    ("Ana Demo", "ana.demo@example.com", Role.ADMIN),
    ("Bruno Demo", "bruno.demo@example.com", Role.MEMBER),
    ("Carla Demo", "carla.demo@example.com", Role.MEMBER),
    ("Diego Demo", "diego.demo@example.com", Role.MEMBER),
    ("Elena Demo", "elena.demo@example.com", Role.OWNER),
]
RELEASES = ["2.3.0", "2.3.4", "2.4.0", "2.4.1"]
ENVIRONMENTS = ["production", "production", "production", "staging"]
BROWSERS = [
    ("Chrome", "129.0", "Windows", "11"),
    ("Firefox", "131.0", "Mac OS X", "14.6"),
    ("Safari", "17.6", "iOS", "17.6"),
]

# (project, exception type, value, level, culprit file, function, platform)
PY_ERRORS = [
    ("ZeroDivisionError", "division by zero", "error", "shop/checkout.py", "split_payment"),
    ("KeyError", "'sku'", "error", "shop/cart.py", "add_item"),
    ("ValueError", "could not convert string to float: 'S/ 12,50'", "error", "shop/pricing.py", "parse_price"),
    ("TimeoutError", "Niubiz no respondió en 15 s", "error", "payments/niubiz.py", "authorize"),
    (
        "IntegrityError",
        'duplicate key value violates unique constraint "orders_number"',
        "fatal",
        "shop/orders.py",
        "create_order",
    ),
    (
        "PermissionError",
        "[Errno 13] Permission denied: '/var/www/html/tienda/media/boletas'",
        "error",
        "billing/pdf.py",
        "save_pdf",
    ),
    ("ConnectionError", "Redis no disponible en redis://cache:6379", "error", "shop/cache.py", "get_cart"),
    ("AttributeError", "'NoneType' object has no attribute 'email'", "error", "accounts/views.py", "profile"),
    ("ValidationError", "El RUC debe tener 11 dígitos", "warning", "billing/forms.py", "clean_ruc"),
    ("RuntimeWarning", "Stock negativo para SKU-1042", "warning", "inventory/sync.py", "apply_delta"),
    ("DeprecationWarning", "Django 7 elimina USE_L10N", "info", "config/settings.py", "<module>"),
    (
        "ProveedorSaturado",
        "529 overloaded: el modelo no tiene capacidad en este momento",
        "error",
        "agents/clasificador.py",
        "chat",
    ),
    ("HerramientaTimeout", "leer_pdf no respondió en 30 s", "error", "agents/tools.py", "leer_pdf"),
    (
        "SMTPRecipientsRefused",
        "{'demo@example.com': (550, b'Mailbox unavailable')}",
        "warning",
        "notifications/mail.py",
        "send",
    ),
    ("OperationalError", "server closed the connection unexpectedly", "error", "shop/reports.py", "monthly_sales"),
    ("MemoryError", "", "fatal", "inventory/import_csv.py", "load_rows"),
    (
        "UnicodeDecodeError",
        "'utf-8' codec can't decode byte 0xf1 in position 22",
        "error",
        "inventory/import_csv.py",
        "parse_line",
    ),
    ("Http404", "No Product matches the given query.", "info", "shop/views.py", "product_detail"),
]
JS_ERRORS = [
    (
        "TypeError",
        "Cannot read properties of undefined (reading 'price')",
        "error",
        "src/components/CartSummary.tsx",
        "CartSummary",
    ),
    ("ReferenceError", "gtag is not defined", "warning", "src/lib/analytics.ts", "track"),
    ("ChunkLoadError", "Loading chunk 412 failed.", "error", "src/router.tsx", "lazyRoute"),
    ("AbortError", "The user aborted a request.", "info", "src/api/client.ts", "request"),
    ("TypeError", "Failed to fetch", "error", "src/api/client.ts", "request"),
    ("RangeError", "Maximum call stack size exceeded", "fatal", "src/hooks/useCatalog.ts", "flatten"),
    (
        "SyntaxError",
        "Unexpected token '<', \"<!doctype \"... is not valid JSON",
        "error",
        "src/api/client.ts",
        "parseJson",
    ),
    ("Error", "Pago rechazado por el banco emisor", "warning", "src/checkout/PaymentForm.tsx", "onSubmit"),
    (
        "TypeError",
        "undefined is not an object (evaluating 'window.ApplePaySession.canMakePayments')",
        "error",
        "src/checkout/ApplePay.tsx",
        "useApplePay",
    ),
    (
        "NotAllowedError",
        "play() failed because the user didn't interact with the document first.",
        "info",
        "src/components/Promo.tsx",
        "autoplay",
    ),
    ("Error", "Hydration failed because the initial UI does not match", "warning", "src/pages/Home.tsx", "Home"),
    (
        "TypeError",
        "Cannot destructure property 'id' of 'user' as it is null.",
        "error",
        "src/pages/Account.tsx",
        "Account",
    ),
    ("QuotaExceededError", "Failed to execute 'setItem' on 'Storage'", "warning", "src/lib/storage.ts", "save"),
    ("Error", "Mapa no disponible: API key inválida", "error", "src/components/StoreMap.tsx", "StoreMap"),
]
TRANSACTIONS = [
    ("GET /api/products", 45, 0.0),
    ("GET /api/products/:id", 30, 0.0),
    ("POST /api/cart", 70, 0.01),
    ("POST /api/checkout", 420, 0.06),
    ("GET /api/orders", 160, 0.0),
    ("POST /api/payments/niubiz", 1800, 0.08),
    ("GET /reports/monthly", 3200, 0.03),
    ("GET /", 120, 0.0),
]
AI_AGENTS = [
    ("clasificador", ["gpt-5-mini"], ["leer_pdf", "buscar_expediente"]),
    ("asistente-ventas", ["claude-sonnet-5-5", "gpt-5-mini"], ["buscar_producto", "consultar_stock"]),
    ("resumidor", ["claude-haiku-5-5"], ["leer_pdf"]),
]


class Command(BaseCommand):
    help = "Rich synthetic demo data for every Warden view (local development only)."

    def add_arguments(self, parser):
        parser.add_argument("--org", default="pattern")
        parser.add_argument("--reset", action="store_true", help="Delete the demo projects' data before seeding.")
        parser.add_argument("--force", action="store_true", help="Run even when DEBUG is off.")
        parser.add_argument("--quick", action="store_true", help="Fewer events (for tests).")
        parser.add_argument(
            "--live",
            action="store_true",
            help="After seeding, keep sending one server sample per minute so the demo hosts stay fresh.",
        )
        parser.add_argument(
            "--only-live", action="store_true", help="Skip seeding; just keep the demo servers' metrics fresh."
        )

    def handle(self, *args, org, reset=False, force=False, quick=False, live=False, only_live=False, **options):
        if not settings.DEBUG and not force:
            raise CommandError("warden_demo_full is meant for local development (DEBUG=true). Use --force to override.")
        self.rng = random.Random(20261030)
        self.now = timezone.now()
        self.quick = quick
        host = next((h.lstrip(".") for h in settings.ALLOWED_HOSTS if h not in ("*", "")), "localhost")
        self.client = Client(HTTP_HOST=host)
        self.sent = 0

        with transaction.atomic():
            self.dev = upsert_user(DEV_EMAIL, name="Dev")
            self.org = Organization.objects.filter(slug=org).first() or Organization.objects.create(
                name="Pattern", slug=org
            )
            Membership.objects.update_or_create(organization=self.org, user=self.dev, defaults={"role": Role.OWNER})
            self.tienda = self._project("tienda", "Tienda", "django")
            self.web = self._project("web", "Web", "react")
            self.blog = self._project("blog", "Blog", "django")
        if only_live:
            self._live()
            return
        if reset:
            self._reset()

        self.people = self._people()
        self.releases = self._releases()
        self._issues()
        self._transactions()
        self._ai()
        self._logs()
        self._servers()
        self._alerts()
        self._org_settings()
        call_command("warden_demo_more", org=self.org.slug, project=self.tienda.slug, force=force, stdout=self.stdout)
        self.stdout.write(
            self.style.SUCCESS(
                f"Demo completo: {self.sent} envelopes · "
                f"{Issue.objects.filter(project__organization=self.org).count()} issues."
            )
        )
        if live:
            self._live()

    def _live(self):
        import time

        self.stdout.write("Enviando métricas de servidor y logs cada minuto (Ctrl+C para terminar)…")
        self._logs(total=240, max_days=0.25)  # fill the last 6 h, which a long pause may have left empty
        try:
            while True:
                self.now = timezone.now()
                # A trickle of fresh log lines, so "Últimos 1 h" and "Ver en vivo" always have something to show.
                self._logs(total=self.rng.randint(8, 20), max_days=1 / 1440)
                time.sleep(60)
                self.now = timezone.now()
                self._servers(minutes_back=1, finalize=False)
        except KeyboardInterrupt:
            pass

    # --- setup ----------------------------------------------------------------------------

    def _project(self, slug, name, platform) -> Project:
        project = Project.objects.filter(organization=self.org, slug=slug).first()
        if project is None:
            project = create_project(self.org, name, platform)
            if project.slug != slug:
                project.slug = slug
                project.save(update_fields=["slug"])
        return project

    def _reset(self):
        from logs.models import LogEntry
        from performance import models as perf_models

        for project in (self.tienda, self.web, self.blog):
            Issue.objects.filter(project=project).delete()
            Project.objects.filter(pk=project.pk).update(issue_counter=0)
            LogEntry.objects.filter(project=project).delete()
            for name in dir(perf_models):
                model = getattr(perf_models, name)
                if hasattr(model, "objects") and any(f.name == "project" for f in model._meta.fields):
                    model.objects.filter(project=project).delete()
            AlertRule.objects.filter(project=project).delete()
            MetricAlert.objects.filter(project=project).delete()

    def _people(self):
        users = []
        for name, email, role in PEOPLE:
            user = upsert_user(email, name=name)
            Membership.objects.update_or_create(organization=self.org, user=user, defaults={"role": role})
            users.append(user)
        for email, role in (("nuevo.dev@example.com", Role.MEMBER), ("lider.producto@example.com", Role.ADMIN)):
            Invitation.objects.get_or_create(
                organization=self.org, email=email, defaults={"role": role, "invited_by": self.dev}
            )
        backend, _ = Team.objects.get_or_create(organization=self.org, slug="backend", defaults={"name": "Backend"})
        producto, _ = Team.objects.get_or_create(organization=self.org, slug="producto", defaults={"name": "Producto"})
        backend.projects.set([self.tienda, self.blog])
        producto.projects.set([self.web, self.tienda])
        for user, team, role in (
            (users[0], backend, TeamRole.ADMIN),
            (users[1], backend, TeamRole.MEMBER),
            (users[3], backend, TeamRole.MEMBER),
            (users[2], producto, TeamRole.ADMIN),
            (users[4], producto, TeamRole.MEMBER),
        ):
            TeamMembership.objects.get_or_create(team=team, user=user, defaults={"role": role})
        return users

    def _releases(self):
        out = {}
        authors = [(u.name, u.email) for u in self.people[:4]]
        files = [e[3] for e in PY_ERRORS] + [e[3] for e in JS_ERRORS]
        for i, version in enumerate(RELEASES):
            for project, prefix in ((self.tienda, "tienda"), (self.web, "web")):
                full = f"{prefix}@{version}"
                when = self.now - timedelta(days=(len(RELEASES) - i) * 2 - 1, hours=3)
                release, _ = get_or_create_release(self.org, full, [project], created_by=self.dev, date_released=when)
                if release.date_released is None:
                    release.date_released = when
                    release.save(update_fields=["date_released"])
                commits = []
                for c in range(self.rng.randint(3, 7)):
                    author = self.rng.choice(authors)
                    changed = self.rng.sample(files, 2)
                    commits.append(
                        {
                            "id": uuid.uuid5(uuid.NAMESPACE_URL, f"{full}-{c}").hex[:40].ljust(40, "0"),
                            "repository": f"pattern-demo/{prefix}",
                            "message": self.rng.choice(
                                [
                                    "Corrige cálculo de IGV",
                                    "Agrega reintentos a Niubiz",
                                    "Refactor del carrito",
                                    "Mejora el import de inventario",
                                    "Actualiza dependencias",
                                    "Nuevo flujo de checkout",
                                    "Cache de catálogo",
                                ]
                            ),
                            "author_name": author[0],
                            "author_email": author[1],
                            "timestamp": (when - timedelta(hours=c * 3)).isoformat(),
                            "patch_set": [{"path": f, "type": "M"} for f in changed],
                        }
                    )
                set_commits(release, commits)
                Deploy.objects.get_or_create(
                    release=release, environment="staging", defaults={"date_finished": when - timedelta(hours=2)}
                )
                if i < len(RELEASES) - 1 or project is self.tienda:
                    Deploy.objects.get_or_create(
                        release=release, environment="production", defaults={"date_finished": when}
                    )
                out[(project.pk, version)] = full
        return out

    # --- envelopes ------------------------------------------------------------------------

    def _post(self, project, items, header=None):
        key = project.keys.filter(active=True).first()
        lines = [json.dumps(header or {"sent_at": self.now.isoformat()}).encode()]
        for item_header, payload in items:
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            lines.append(json.dumps({**item_header, "length": len(data)}).encode())
            lines.append(data)
        response = self.client.post(
            f"/api/{project.pk}/envelope/",
            data=b"\n".join(lines) + b"\n",
            content_type="application/x-sentry-envelope",
            HTTP_X_SENTRY_AUTH=f"Sentry sentry_key={key.public_key}, sentry_version=7, sentry_client=warden-demo/1.0",
        )
        if response.status_code != 200:
            raise CommandError(f"Ingest failed ({response.status_code}): {response.content[:200]!r}")
        self.sent += 1

    def _when(self, max_days=7.0, min_days=0.0):
        return self.now - timedelta(seconds=self.rng.uniform(min_days * 86400, max_days * 86400))

    def _release_for(self, project, ts):
        prefix = "tienda" if project is self.tienda else "web"
        # releases are spaced two days apart; newer timestamps get newer releases
        days_ago = (self.now - ts).total_seconds() / 86400
        idx = max(0, min(len(RELEASES) - 1, len(RELEASES) - 1 - int(days_ago // 2)))
        return f"{prefix}@{RELEASES[idx]}"

    def _user(self, i):
        return {
            "id": f"u-{1000 + i}",
            "username": f"cliente{i}",
            "email": f"cliente{i}@example.com",
            "ip_address": "{{auto}}",
        }

    # --- issues ---------------------------------------------------------------------------

    def _py_event(self, spec, ts, i):
        etype, value, level, filename, function = spec
        module = filename.replace("/", ".").removesuffix(".py")
        frames = [
            {
                "filename": "django/core/handlers/base.py",
                "module": "django.core.handlers.base",
                "function": "_get_response",
                "lineno": 197,
                "in_app": False,
            },
            {
                "filename": "shop/views.py",
                "module": "shop.views",
                "function": "dispatch",
                "lineno": 41,
                "in_app": True,
                "context_line": "    return handler(request, *args, **kwargs)",
                "pre_context": ["def dispatch(request, *args, **kwargs):"],
                "post_context": [""],
            },
            {
                "filename": filename,
                "module": module,
                "function": function,
                "lineno": 20 + i % 60,
                "in_app": True,
                "context_line": f"    result = {function}(payload)",
                "pre_context": ["    payload = request.data", "    # demo"],
                "post_context": ["    return result"],
                "vars": {"payload": "{'items': 3, 'total': '120.00'}", "attempt": i % 3},
            },
        ]
        browser = self.rng.choice(BROWSERS)
        return {
            "platform": "python",
            "level": level,
            "logger": module,
            "exception": {
                "values": [
                    {
                        "type": etype,
                        "value": value,
                        "module": module,
                        "stacktrace": {"frames": frames},
                        "mechanism": {"type": "django", "handled": level != "fatal"},
                    }
                ]
            },
            "request": {
                "method": self.rng.choice(["GET", "POST"]),
                "url": f"https://tienda.example.com/{function.replace('_', '-')}",
                "headers": {"User-Agent": f"Mozilla/5.0 ({browser[2]}) {browser[0]}/{browser[1]}"},
            },
            "contexts": {
                "browser": {"name": browser[0], "version": browser[1]},
                "os": {"name": browser[2], "version": browser[3]},
                "runtime": {"name": "CPython", "version": "3.13.15"},
            },
            "tags": {
                "store_id": str(self.rng.randint(1, 12)),
                "payment_method": self.rng.choice(["tarjeta", "yape", "plin"]),
            },
            "user": self._user(self.rng.randint(1, 40)),
            "breadcrumbs": {
                "values": [
                    {
                        "timestamp": (ts - timedelta(seconds=9)).timestamp(),
                        "category": "http",
                        "type": "http",
                        "data": {"method": "GET", "url": "/api/cart", "status_code": 200},
                    },
                    {
                        "timestamp": (ts - timedelta(seconds=5)).timestamp(),
                        "category": "query",
                        "message": "SELECT ... FROM shop_product WHERE id = %s",
                    },
                    {
                        "timestamp": (ts - timedelta(seconds=1)).timestamp(),
                        "category": "tienda.checkout",
                        "level": "warning",
                        "message": f"reintentando {function}",
                    },
                ]
            },
            "sdk": {"name": "sentry.python.django", "version": "2.72.0"},
            "server_name": "web-1",
        }

    def _js_event(self, spec, ts, i):
        etype, value, level, filename, function = spec
        browser = self.rng.choice(BROWSERS)
        frames = [
            {
                "filename": "node_modules/react-dom/cjs/react-dom.production.js",
                "function": "commitRoot",
                "lineno": 1,
                "colno": 220,
                "in_app": False,
            },
            {
                "filename": filename,
                "function": function,
                "lineno": 10 + i % 40,
                "colno": 14,
                "in_app": True,
                "context_line": f"  const total = {function}(props);",
            },
        ]
        return {
            "platform": "javascript",
            "level": level,
            "exception": {
                "values": [
                    {
                        "type": etype,
                        "value": value,
                        "stacktrace": {"frames": frames},
                        "mechanism": {"type": "onerror", "handled": False},
                    }
                ]
            },
            "request": {
                "url": "https://www.example.com/checkout",
                "headers": {"User-Agent": f"{browser[0]}/{browser[1]}"},
            },
            "contexts": {
                "browser": {"name": browser[0], "version": browser[1]},
                "os": {"name": browser[2], "version": browser[3]},
            },
            "tags": {"route": self.rng.choice(["/", "/checkout", "/cuenta", "/catalogo"])},
            "user": self._user(self.rng.randint(1, 40)),
            "breadcrumbs": {
                "values": [
                    {
                        "timestamp": (ts - timedelta(seconds=4)).timestamp(),
                        "category": "ui.click",
                        "message": "button#pagar",
                    },
                    {
                        "timestamp": (ts - timedelta(seconds=2)).timestamp(),
                        "category": "fetch",
                        "type": "http",
                        "data": {"method": "POST", "url": "/api/checkout", "status_code": 502},
                    },
                ]
            },
            "sdk": {"name": "sentry.javascript.react", "version": "10.4.0"},
        }

    def _issues(self):
        per_issue = (2, 4) if self.quick else (3, 14)
        specs = [(self.tienda, s, self._py_event) for s in PY_ERRORS] + [
            (self.web, s, self._js_event) for s in JS_ERRORS
        ]
        for idx, (project, spec, build) in enumerate(specs):
            first_days = self.rng.uniform(1, 7)
            for n in range(self.rng.randint(*per_issue)):
                ts = self._when(first_days, 0) if n else self.now - timedelta(days=first_days)
                event = build(spec, ts, idx * 31 + n)
                trace_id = uuid.uuid4().hex
                event.update(
                    event_id=uuid.uuid4().hex,
                    timestamp=ts.timestamp(),
                    release=self._release_for(project, ts),
                    environment=self.rng.choice(ENVIRONMENTS),
                )
                event["contexts"]["trace"] = {
                    "trace_id": trace_id,
                    "span_id": uuid.uuid4().hex[:16],
                    "op": "http.server",
                }
                self._post(project, [({"type": "event", "content_type": "application/json"}, event)])
                if n == 0 and idx % 4 == 0:
                    # a few errors carry their trace's logs
                    self._sdk_logs(project, trace_id, ts, spec[1])
        # statuses, assignees, regressions
        issues = list(Issue.objects.filter(project__in=[self.tienda, self.web]).order_by("id"))
        for i, issue in enumerate(issues):
            fields = []
            if i % 3 == 0:
                issue.assigned_to = self.people[i % len(self.people)]
                fields.append("assigned_to")
            if i % 7 == 3:
                issue.status = IssueStatus.RESOLVED
                fields.append("status")
            elif i % 9 == 5:
                issue.status = IssueStatus.IGNORED
                fields.append("status")
            if fields:
                issue.save(update_fields=fields)
        # two regressions: resolve, then a new event reopens them
        for issue in issues[1:3]:
            Issue.objects.filter(pk=issue.pk).update(status=IssueStatus.RESOLVED)
            spec = next((s for s in PY_ERRORS + JS_ERRORS if s[0] in issue.title), None)
            if spec is None:
                continue
            build = self._py_event if issue.project_id == self.tienda.pk else self._js_event
            event = build(spec, self.now, 7)
            event.update(
                event_id=uuid.uuid4().hex,
                timestamp=self.now.timestamp(),
                release=self._release_for(issue.project, self.now),
                environment="production",
            )
            event["contexts"]["trace"] = {"trace_id": uuid.uuid4().hex, "span_id": uuid.uuid4().hex[:16]}
            self._post(issue.project, [({"type": "event", "content_type": "application/json"}, event)])

    def _sdk_logs(self, project, trace_id, ts, message):
        items = []
        for k, (level, body) in enumerate(
            [
                ("info", "pedido recibido"),
                ("warn", "pago lento proveedor=niubiz ms=2400"),
                ("error", f"fallo: {message}"),
            ]
        ):
            items.append(
                {
                    "timestamp": (ts - timedelta(seconds=3 - k)).timestamp(),
                    "trace_id": trace_id,
                    "level": level,
                    "body": body,
                    "attributes": {
                        "sentry.environment": {"value": "production", "type": "string"},
                        "sentry.release": {"value": self._release_for(project, ts), "type": "string"},
                    },
                }
            )
        self._post(
            project,
            [
                (
                    {"type": "log", "item_count": len(items), "content_type": "application/vnd.sentry.items.log+json"},
                    {"items": items},
                )
            ],
        )

    # --- performance ----------------------------------------------------------------------

    def _span(self, trace_id, parent, op, desc, start, dur_ms, status="ok", data=None):
        sid = uuid.uuid4().hex[:16]
        return sid, {
            "span_id": sid,
            "parent_span_id": parent,
            "trace_id": trace_id,
            "op": op,
            "description": desc,
            "start_timestamp": start,
            "timestamp": start + dur_ms / 1000,
            "status": status,
            "data": data or {},
        }

    def _transactions(self):
        count = 40 if self.quick else 520
        for _ in range(count):
            name, base_ms, fail = self.rng.choice(TRANSACTIONS)
            ts = self._when(7)
            dur = max(5.0, self.rng.lognormvariate(math.log(base_ms), 0.45))
            start = ts.timestamp() - dur / 1000
            trace_id = uuid.uuid4().hex
            root = uuid.uuid4().hex[:16]
            failed = self.rng.random() < fail
            spans = []
            t = start + 0.002
            n_db = self.rng.randint(1, 4) if "reports" not in name else 12
            for _ in range(n_db):
                d = dur * self.rng.uniform(0.05, 0.25) / n_db * 3
                _, sp = self._span(trace_id, root, "db", "SELECT ... FROM shop_order WHERE customer_id = %s", t, d)
                spans.append(sp)
                t += d / 1000
            if "niubiz" in name or "checkout" in name:
                _, sp = self._span(
                    trace_id,
                    root,
                    "http.client",
                    "POST https://api.niubiz.example.com/authorize",
                    t,
                    dur * 0.6,
                    "internal_error" if failed else "ok",
                )
                spans.append(sp)
            project = self.tienda if self.rng.random() < 0.7 else self.web
            self._post(
                project,
                [
                    (
                        {"type": "transaction", "content_type": "application/json"},
                        {
                            "type": "transaction",
                            "event_id": uuid.uuid4().hex,
                            "transaction": name,
                            "platform": "python",
                            "start_timestamp": start,
                            "timestamp": ts.timestamp(),
                            "release": self._release_for(project, ts),
                            "environment": self.rng.choice(ENVIRONMENTS),
                            "contexts": {
                                "trace": {
                                    "trace_id": trace_id,
                                    "span_id": root,
                                    "op": "http.server",
                                    "status": "internal_error" if failed else "ok",
                                }
                            },
                            "spans": spans,
                            "tags": {"store_id": str(self.rng.randint(1, 12))},
                            "sdk": {"name": "sentry.python.django", "version": "2.72.0"},
                        },
                    )
                ],
            )

    def _ai(self):
        runs = 30 if self.quick else 260
        for _ in range(runs):
            agent, models, tools = self.rng.choice(AI_AGENTS)
            ts = self._when(7)
            trace_id = uuid.uuid4().hex
            root = uuid.uuid4().hex[:16]
            start = ts.timestamp() - 8
            spans = []
            agent_id, agent_span = self._span(
                trace_id,
                root,
                "gen_ai.invoke_agent",
                f"invoke_agent {agent}",
                start,
                0,
                data={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": agent},
            )
            t = start + 0.05
            failed = ""
            for _step in range(self.rng.randint(1, 4)):
                model = self.rng.choice(models)
                d = self.rng.uniform(400, 2600)
                model_fail = self.rng.random() < (0.06 if model.startswith("gpt") else 0.02)
                cached = self.rng.choice([0, 0, 800, 1500])
                _, chat = self._span(
                    trace_id,
                    agent_id,
                    "gen_ai.chat",
                    f"chat {model}",
                    t,
                    d,
                    "internal_error" if model_fail else "ok",
                    {
                        "gen_ai.operation.name": "chat",
                        "gen_ai.request.model": model,
                        "gen_ai.response.model": model,
                        "gen_ai.usage.input_tokens": cached + self.rng.randint(600, 9000),
                        "gen_ai.usage.input_tokens.cached": cached,
                        "gen_ai.usage.output_tokens": self.rng.randint(80, 900),
                        "gen_ai.response.finish_reasons": ["tool_use"],
                        "gen_ai.response.time_to_first_token": round(self.rng.uniform(0.2, 0.9), 3),
                    },
                )
                spans.append(chat)
                t += d / 1000
                if model_fail:
                    failed = "ProveedorSaturado"
                    break
                tool = self.rng.choice(tools)
                d = self.rng.uniform(80, 900)
                tool_fail = self.rng.random() < 0.05
                tool_id, tsp = self._span(
                    trace_id,
                    agent_id,
                    "gen_ai.execute_tool",
                    f"execute_tool {tool}",
                    t,
                    d,
                    "deadline_exceeded" if tool_fail else "ok",
                    {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool},
                )
                spans.append(tsp)
                # What the tool did inside: a few queries and, sometimes, a call to another service.
                inner_t = t + 0.005
                for _q in range(self.rng.randint(1, 3)):
                    qd = d * self.rng.uniform(0.1, 0.25)
                    _, q = self._span(trace_id, tool_id, "db", "SELECT ... FROM catalogo WHERE sku = %s", inner_t, qd)
                    spans.append(q)
                    inner_t += qd / 1000
                if self.rng.random() < 0.4:
                    hd = max(1.0, (t + d / 1000 - inner_t) * 1000 * 0.8)
                    _, h = self._span(
                        trace_id,
                        tool_id,
                        "http.client",
                        "GET https://inventario.interno/api/stock",
                        inner_t,
                        hd,
                        "deadline_exceeded" if tool_fail else "ok",
                    )
                    spans.append(h)
                t += d / 1000
                if tool_fail:
                    failed = "HerramientaTimeout"
                    break
            if not failed and agent == "asistente-ventas" and self.rng.random() < 0.3:
                # Delegates the final check to a second agent.
                d = self.rng.uniform(300, 900)
                sub_id, sub = self._span(
                    trace_id,
                    agent_id,
                    "gen_ai.invoke_agent",
                    "invoke_agent verificador",
                    t,
                    d,
                    data={"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "verificador"},
                )
                _, sub_chat = self._span(
                    trace_id,
                    sub_id,
                    "gen_ai.chat",
                    "chat claude-haiku-5-5",
                    t + 0.01,
                    d - 20,
                    "ok",
                    {
                        "gen_ai.operation.name": "chat",
                        "gen_ai.request.model": "claude-haiku-5-5",
                        "gen_ai.response.model": "claude-haiku-5-5",
                        "gen_ai.usage.input_tokens": self.rng.randint(400, 1500),
                        "gen_ai.usage.output_tokens": self.rng.randint(40, 200),
                        "gen_ai.response.finish_reasons": ["end_turn"],
                        "gen_ai.response.time_to_first_token": round(self.rng.uniform(0.15, 0.4), 3),
                    },
                )
                spans += [sub, sub_chat]
                t += d / 1000
            if not failed:
                # Final answer to the user.
                model = self.rng.choice(models)
                d = self.rng.uniform(300, 1800)
                long_answer = self.rng.random() < 0.04
                _, final = self._span(
                    trace_id,
                    agent_id,
                    "gen_ai.chat",
                    f"chat {model}",
                    t,
                    d,
                    "ok",
                    {
                        "gen_ai.operation.name": "chat",
                        "gen_ai.request.model": model,
                        "gen_ai.response.model": model,
                        "gen_ai.usage.input_tokens": self.rng.randint(900, 6000),
                        "gen_ai.usage.output_tokens": 4096 if long_answer else self.rng.randint(120, 700),
                        "gen_ai.response.finish_reasons": ["max_tokens" if long_answer else "end_turn"],
                        "gen_ai.response.time_to_first_token": round(self.rng.uniform(0.2, 0.8), 3),
                    },
                )
                spans.append(final)
                t += d / 1000
            agent_span["timestamp"] = t
            agent_span["status"] = "internal_error" if failed else "ok"
            spans.insert(0, agent_span)
            self._post(
                self.tienda,
                [
                    (
                        {"type": "transaction", "content_type": "application/json"},
                        {
                            "type": "transaction",
                            "event_id": uuid.uuid4().hex,
                            "transaction": f"{agent}.atender",
                            "platform": "python",
                            "start_timestamp": start,
                            "timestamp": t + 0.01,
                            "release": self._release_for(self.tienda, ts),
                            "environment": "production",
                            "contexts": {
                                "trace": {
                                    "trace_id": trace_id,
                                    "span_id": root,
                                    "op": "task",
                                    "status": "internal_error" if failed else "ok",
                                }
                            },
                            "spans": spans,
                            "sdk": {"name": "sentry.python", "version": "2.72.0"},
                        },
                    )
                ],
            )

    # --- logs (Loki push) -----------------------------------------------------------------

    def _logs(self, total=None, max_days=7.0):
        """Push synthetic nginx/journald lines through the Loki endpoint (`total` lines over `max_days`)."""
        key = self.tienda.keys.filter(active=True).first()
        auth = base64.b64encode(f"{self.tienda.pk}:{key.public_key}".encode()).decode()
        if total is None:
            total = 400 if self.quick else 4200
        paths = ["/", "/api/products", "/api/cart", "/api/checkout", "/static/app.js", "/api/orders"]
        streams: dict[tuple, list] = {}
        for _ in range(total):
            ts = self._when(max_days)
            ns = str(int(ts.timestamp() * 1e9))
            kind = self.rng.random()
            if kind < 0.55:
                status = self.rng.choices([200, 200, 200, 304, 404, 499, 502], k=1)[0]
                path = self.rng.choice(paths)
                line = (
                    f"10.0.{self.rng.randint(0, 9)}.{self.rng.randint(1, 250)} - - [{ts:%d/%b/%Y:%H:%M:%S +0000}] "
                    f'"GET {path} HTTP/1.1" {status} {self.rng.randint(200, 90000)} "-" "Mozilla/5.0" '
                    f"rt={self.rng.uniform(0.01, 1.8):.3f}"
                )
                level = "error" if status >= 500 else "warning" if status >= 400 else "info"
                labels = (
                    ("source", "nginx"),
                    ("log", "access"),
                    ("host", self.rng.choice(["web-1", "web-2"])),
                    ("level", level),
                )
            elif kind < 0.65:
                line = self.rng.choice(
                    [
                        "upstream timed out (110: Connection timed out) while reading response header from upstream",
                        "connect() failed (111: Connection refused) while connecting to upstream",
                        "client intended to send too large body: 12582912 bytes",
                    ]
                )
                labels = (("source", "nginx"), ("log", "error"), ("host", "web-1"), ("level", "error"))
            else:
                unit = self.rng.choice(["tienda-web.service", "tienda-worker.service", "postgresql.service"])
                # the level matches what the line says
                level, line = self.rng.choice(
                    [
                        ("info", "[INFO] Booting worker with pid 2817"),
                        ("info", "[INFO] tarea sync_inventario completada en 4.2 s"),
                        ("info", "LOG:  checkpoint complete: wrote 812 buffers"),
                        ("warning", "[WARNING] cola de correos con 120 pendientes"),
                        ("error", "[ERROR] Redis no disponible, reintentando en 5 s"),
                        ("debug", "[DEBUG] cache hit catalogo:v12"),
                    ]
                )
                labels = (("source", "journald"), ("unit", unit), ("host", "web-1"), ("level", level))
            streams.setdefault(labels, []).append([ns, line])
        batch = []
        for labels, values in streams.items():
            batch.append({"stream": dict(labels), "values": sorted(values)})
        for i in range(0, len(batch), 4):
            response = self.client.post(
                "/loki/api/v1/push",
                data=json.dumps({"streams": batch[i : i + 4]}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Basic {auth}",
            )
            if response.status_code not in (200, 204):
                raise CommandError(f"Log push failed ({response.status_code}): {response.content[:200]!r}")

    # --- servers --------------------------------------------------------------------------

    def _servers(self, minutes_back=None, finalize=True):
        from ingest.hooks import IngestContext
        from servers import alerting, jobs
        from servers.ingestion import store

        hosts = [
            ("web-1", 8_000_000_000, 38, 88.5, [self.tienda, self.web]),
            ("web-2", 8_000_000_000, 22, 54.0, [self.tienda]),
            ("blog-1", 2_000_000_000, 9, 41.0, [self.blog]),
        ]
        total_minutes = minutes_back if minutes_back is not None else (6 if self.quick else 24 * 7) * 60
        for hname, mem_total, base_cpu, disk, projects in hosts:
            host = {
                "name": hname,
                "hostname": f"ip-{hname}",
                "os": "Debian GNU/Linux 13 (trixie)",
                "kernel": "6.12.48+deb13-cloud-amd64",
                "cpuCount": 4,
                "memTotal": mem_total,
                "bootTime": int((self.now - timedelta(days=21)).timestamp()),
                "labels": {"env": "production"},
                "agentVersion": "1.1.0",
            }
            for project in projects:
                batch = []
                for minutes in range(total_minutes, -1, -1):
                    # one point per minute for the last 24 h, one every 10 min before that
                    if minutes > 24 * 60 and minutes % 10:
                        continue
                    t = (self.now - timedelta(minutes=minutes)).timestamp()
                    wave = math.sin(minutes / 90) + 0.5 * math.sin(minutes / 700)
                    cpu = max(1.0, base_cpu + 14 * wave + self.rng.uniform(-4, 4))
                    mem = max(5.0, min(97.0, 52 + 9 * wave + (14 if hname == "web-1" and minutes < 40 else 0)))
                    req = max(0, int(90 + 50 * wave + self.rng.uniform(0, 25)))
                    s5 = self.rng.choice([0, 0, 0, 1, 3]) if hname == "web-1" else 0
                    slug = project.slug
                    samples = [
                        {
                            "kind": "project",
                            "ts": t,
                            "units": [
                                self._unit(f"{slug}-web.service", round(cpu * 0.4, 2), 310_000_000),
                                self._unit(
                                    f"{slug}-worker.service",
                                    round(cpu * 0.1, 2),
                                    140_000_000,
                                    "failed" if hname == "web-2" and minutes < 3 else "active",
                                ),
                            ],
                            "paths": [
                                {
                                    "path": f"/var/www/html/{slug}",
                                    "bytes": 734_003_200,
                                    "files": 41234,
                                    "partial": False,
                                }
                            ],
                            "databases": [
                                {
                                    "name": slug,
                                    "size": 152_428_800,
                                    "connections": 6,
                                    "commitsPerSec": 3.2,
                                    "rollbacksPerSec": 0.0,
                                    "deadlocks": 0,
                                }
                            ],
                        },
                        {
                            "kind": "nginx",
                            "ts": int(t // 60 * 60),
                            "vhost": f"{slug}.example.com",
                            "requests": req,
                            "status": {"2xx": max(0, req - s5 - 4), "3xx": 2, "4xx": 2, "5xx": s5},
                            "bytes": req * 2300,
                            "latency": {
                                "p50": 40 + self.rng.uniform(0, 20),
                                "p95": 220 + 80 * wave + self.rng.uniform(0, 40),
                                "max": 900.0,
                            },
                        },
                    ]
                    if project is projects[0]:
                        samples.insert(0, self._host_sample(t, round(cpu, 1), round(mem, 1), disk))
                    batch += samples
                    if len(batch) >= 180:
                        store(IngestContext(project=project), {"host": host, "samples": batch})
                        batch = []
                if batch:
                    store(IngestContext(project=project), {"host": host, "samples": batch})
        if finalize:
            jobs.rollup()
        alerting.evaluate(self.org)

    def _unit(self, name, cpu, mem, active="active"):
        return {
            "name": name,
            "load": "loaded",
            "active": active,
            "sub": "running" if active == "active" else "failed",
            "restarts": 0 if active == "active" else 2,
            "startedAt": int((self.now - timedelta(days=2)).timestamp()),
            "cpu": cpu,
            "cpuCores": cpu / 50,
            "memory": mem,
            "memoryPeak": mem * 1.4,
            "ioReadBps": 0.0,
            "ioWriteBps": 1200.0,
            "pids": 5,
        }

    def _host_sample(self, ts, cpu, mem_pct, disk):
        r = self.rng
        return {
            "kind": "host",
            "ts": ts,
            "cpu": {"percent": cpu, "user": cpu * 0.7, "system": cpu * 0.25, "iowait": 0.6, "steal": 0.1},
            "cpuCount": 4,
            "load": [cpu / 25, cpu / 30, cpu / 35],
            "memory": {
                "total": 8_000_000_000,
                "available": int(8e9 * (1 - mem_pct / 100)),
                "used": int(8e9 * mem_pct / 100),
                "usedPercent": mem_pct,
                "swapTotal": 1e9,
                "swapUsed": 1e8,
                "swapUsedPercent": 10.0,
            },
            "mounts": [
                {
                    "mount": "/",
                    "fstype": "ext4",
                    "total": 64e9,
                    "used": 64e9 * disk / 100,
                    "free": 64e9 * (1 - disk / 100),
                    "usedPercent": disk,
                    "inodesUsedPercent": 7.2,
                },
                {
                    "mount": "/data",
                    "fstype": "xfs",
                    "total": 200e9,
                    "used": 80e9,
                    "free": 120e9,
                    "usedPercent": 40.0,
                    "inodesUsedPercent": 1.0,
                },
            ],
            "disks": [
                {
                    "device": "nvme0n1",
                    "readBps": r.uniform(0, 4e5),
                    "writeBps": r.uniform(1e4, 2e6),
                    "util": r.uniform(0, 12),
                }
            ],
            "net": [
                {"iface": "ens5", "rxBps": r.uniform(2e4, 3e5), "txBps": r.uniform(5e4, 9e5), "errors": 0, "drops": 0}
            ],
            "uptime": 21 * 86400,
            "processes": {"total": 214, "running": 2, "blocked": 0},
            "fds": {"used": 1820, "max": 9223372036854775807, "usedPercent": 0.0},
        }

    # --- alerts ---------------------------------------------------------------------------

    def _alerts(self):
        email_all = [{"type": "email", "target": "all_members"}]
        rules = [
            (
                "Nuevos errores en producción",
                [{"type": "first_seen"}],
                [{"type": "environment", "value": "production"}],
            ),
            ("Regresiones", [{"type": "regression"}], []),
            ("Más de 50 eventos en una hora", [{"type": "event_frequency", "value": 50, "interval": "1h"}], []),
        ]
        issues = list(Issue.objects.filter(project=self.tienda).order_by("-last_seen")[:12])
        for name, conditions, filters in rules:
            rule, _ = AlertRule.objects.update_or_create(
                project=self.tienda,
                name=name,
                defaults={
                    "conditions": conditions,
                    "filters": filters,
                    "actions": email_all,
                    "frequency": 30,
                    "created_by": self.dev,
                },
            )
            rule.fires.all().delete()
            for issue in self.rng.sample(issues, min(len(issues), self.rng.randint(3, 8))):
                RuleFireHistory.objects.create(
                    rule=rule, project=self.tienda, issue=issue, fired_at=self._when(7), reasons=[conditions[0]["type"]]
                )
            last = rule.fires.order_by("-fired_at").first()
            AlertRule.objects.filter(pk=rule.pk).update(last_fired_at=last.fired_at if last else None)
        alert, _ = MetricAlert.objects.update_or_create(
            project=self.tienda,
            name="Pico de errores en checkout",
            defaults={
                "time_window": 5,
                "critical_threshold": 40,
                "warning_threshold": 25,
                "actions": email_all,
                "created_by": self.dev,
            },
        )
        alert.samples.all().delete()
        alert.incidents.all().delete()
        samples = []
        for minutes in range(24 * 60, -1, -5):
            at = self.now - timedelta(minutes=minutes)
            value = max(
                0.0, 12 + 10 * math.sin(minutes / 120) + (35 if 300 < minutes < 340 else 0) + self.rng.uniform(-3, 3)
            )
            samples.append(MetricAlertSample(alert=alert, at=at, value=round(value, 1)))
        MetricAlertSample.objects.bulk_create(samples)
        MetricIncident.objects.create(
            alert=alert,
            severity="critical",
            started_at=self.now - timedelta(minutes=340),
            resolved_at=self.now - timedelta(minutes=300),
            peak_value=49.0,
        )
        MetricAlert.objects.filter(pk=alert.pk).update(
            status="ok", last_value=samples[-1].value, last_evaluated_at=self.now
        )

    # --- organization settings ------------------------------------------------------------

    def _org_settings(self):
        OrgAuthToken.objects.filter(organization=self.org, name__startswith="Demo").delete()
        for name in ("Demo · CI de tienda", "Demo · sentry-cli local"):
            token = generate_org_token(self.org.slug)
            OrgAuthToken.objects.create(
                organization=self.org,
                name=name,
                scopes=["org:ci"],
                token_hash=hash_token(token),
                token_last_chars=token[-4:],
                created_by=self.dev,
            )
        UserApiToken.objects.filter(user=self.dev, name__startswith="Demo").delete()
        token = generate_user_token()
        UserApiToken.objects.create(
            user=self.dev,
            name="Demo · panel de build-ia",
            scopes=["project:read"],
            token_hash=hash_token(token),
            token_last_chars=token[-4:],
        )
        integration, _ = Integration.objects.get_or_create(
            organization=self.org,
            provider=Provider.GITHUB,
            name="pattern-demo",
            defaults={"config": {"account": "pattern-demo", "demo": True}, "created_by": self.dev},
        )
        repo, _ = IntegrationRepository.objects.get_or_create(
            organization=self.org,
            integration=integration,
            full_name="pattern-demo/tienda",
            defaults={"url": "https://github.example.com/pattern-demo/tienda", "default_branch": "main"},
        )
        repo.projects.add(self.tienda)
        privacy, _ = PrivacySettings.objects.get_or_create(project=self.tienda)
        privacy.custom_rules = validate_custom_rules(
            [{"name": "Número de pedido", "pattern": r"PED-\d{6}", "replacement": "[pedido]", "enabled": True}]
        )
        privacy.retention_days = 30
        privacy.save(update_fields=["custom_rules", "retention_days"])
        AuditLogEntry.objects.filter(organization=self.org, data__demo=True).delete()
        actions = [
            ("member.invite", "member", "nuevo.dev@example.com"),
            ("member.role_change", "member", "ana.demo@example.com"),
            ("project.create", "project", "Web"),
            ("key.create", "key", "Default"),
            ("team.create", "team", "Producto"),
            ("privacy.update", "project", "Tienda"),
            ("token.create", "token", "Demo · CI de tienda"),
            ("data.purge", "project", "Blog"),
        ]
        for i in range(24):
            action, target_type, label = actions[i % len(actions)]
            actor = self.rng.choice([self.dev, *self.people[:2]])
            AuditLogEntry.objects.create(
                organization=self.org,
                actor=actor,
                actor_label=actor.email,
                action=action,
                target_type=target_type,
                target_label=label,
                data={"demo": True},
                ip="190.0.2.10",
                user_agent="Mozilla/5.0 (demo)",
                created_at=self._when(14),
            )
