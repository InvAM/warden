"""Seed a local Warden with a dev user, an organization, two projects and ~45 synthetic events.

Events are posted as gzip/plain Sentry envelopes to the real `/api/<id>/envelope/` endpoint, so
they go through the exact same parsing, normalization and grouping as SDK traffic.
"""

import gzip
import json
import random
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test import Client
from django.utils import timezone

from accounts.services import upsert_user
from issues.models import Event, Issue, IssueStatus
from orgs.models import Membership, Organization, Project, Role
from orgs.services import create_project

DEV_EMAIL = "dev@pattern.pe"
NAMESPACE = uuid.UUID("6f1d7c64-3d8f-4f0b-9a55-1b8f8d0e7a11")

USERS = [
    {"id": "1001", "email": "ana.torres@cliente.pe", "username": "atorres", "ip_address": "190.42.17.8"},
    {"id": "1002", "email": "luis.ramos@cliente.pe", "username": "lramos", "ip_address": "181.65.200.14"},
    {"id": "1003", "email": "carla.mendoza@tienda.pe", "username": "cmendoza", "ip_address": "200.37.62.110"},
    {"id": "1004", "email": "jorge.quispe@pattern.pe", "username": "jquispe", "ip_address": "38.25.14.201"},
    {"id": "1005", "email": "sofia.vargas@cliente.pe", "username": "svargas", "ip_address": "179.6.48.33"},
]

BROWSERS = [
    (
        "Chrome",
        "129.0.6668.90",
        "Windows",
        "10",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/129.0.6668.90 Safari/537.36",
    ),
    (
        "Firefox",
        "131.0",
        "Mac OS X",
        "14.6",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.6; rv:131.0) Gecko/20100101 Firefox/131.0",
    ),
    (
        "Safari",
        "17.6",
        "iOS",
        "17.6.1",
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.6 Mobile/15E148 Safari/604.1",
    ),
]


def py_frame(module, function, lineno, context, in_app=True, filename=None, vars=None):
    """A Python frame; `context` is (pre_context, context_line, post_context)."""
    pre, line, post = context
    filename = filename or module.replace(".", "/") + ".py"
    frame = {
        "filename": filename,
        "abs_path": ("/srv/app/" if in_app else "/usr/lib/python3.13/site-packages/") + filename,
        "module": module,
        "function": function,
        "lineno": lineno,
        "in_app": in_app,
        "pre_context": pre,
        "context_line": line,
        "post_context": post,
    }
    if vars:
        frame["vars"] = vars
    return frame


DJANGO_HANDLER = py_frame(
    "django.core.handlers.base",
    "_get_response",
    197,
    (
        [
            "        if response is None:",
            "            wrapped_callback = self.make_view_atomic(callback)",
            "            try:",
        ],
        "                response = wrapped_callback(request, *callback_args, **callback_kwargs)",
        [
            "            except Exception as e:",
            "                response = self.process_exception_by_middleware(e, request)",
        ],
    ),
    in_app=False,
    filename="django/core/handlers/base.py",
)
DJANGO_EXCEPTION = py_frame(
    "django.core.handlers.exception",
    "inner",
    55,
    (
        ["    @wraps(get_response)", "    def inner(request):", "        try:"],
        "            response = get_response(request)",
        ["        except Exception as exc:", "            response = response_for_exception(request, exc)"],
    ),
    in_app=False,
    filename="django/core/handlers/exception.py",
)


def js_frame(function, filename, lineno, colno, in_app=True, context=None):
    frame = {
        "filename": filename,
        "abs_path": filename,
        "function": function,
        "lineno": lineno,
        "colno": colno,
        "in_app": in_app,
    }
    if context:
        frame["pre_context"], frame["context_line"], frame["post_context"] = context
    return frame


class Command(BaseCommand):
    help = "Create demo data for local development (dev user, org 'Pattern', projects and events)."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete the demo projects' issues/events first.")
        parser.add_argument("--force", action="store_true", help="Run even when DEBUG is off.")

    def handle(self, *args, reset=False, force=False, **options):
        if not settings.DEBUG and not force:
            raise CommandError("warden_demo is meant for local development (DEBUG=true). Use --force to override.")
        self.rng = random.Random(20261014)
        self.now = timezone.now()

        with transaction.atomic():
            user = upsert_user(DEV_EMAIL, name="Dev Pattern")
            org = Organization.objects.filter(slug="pattern").first() or Organization.objects.create(
                name="Pattern", slug="pattern"
            )
            Membership.objects.update_or_create(organization=org, user=user, defaults={"role": Role.OWNER})
            backend = self._project(org, "backend", "Backend", "django")
            web = self._project(org, "web", "Web", "react")

        if reset:
            for project in (backend, web):
                Issue.objects.filter(project=project).delete()
                Project.objects.filter(pk=project.pk).update(issue_counter=0)

        host = next((h.lstrip(".") for h in settings.ALLOWED_HOSTS if h not in ("*", "")), "localhost")
        self.client = Client(HTTP_HOST=host)
        self.sent = 0

        self._seed_backend(backend)
        self._seed_web(web)

        self.stdout.write(self.style.SUCCESS(f"Demo listo: {self.sent} eventos enviados."))
        self.stdout.write(f"  Usuario: {DEV_EMAIL} (owner de '{org.name}')")
        for project in (backend, web):
            key = project.keys.filter(active=True).first()
            self.stdout.write(
                f"  {project.slug}: {Issue.objects.filter(project=project).count()} issues - DSN {key.dsn}"
            )
        if not settings.WARDEN_DEV_LOGIN:
            self.stdout.write("  Tip: exporta DEBUG=true y WARDEN_DEV_LOGIN=true para entrar con el dev login.")

    # --- helpers --------------------------------------------------------------------------

    def _project(self, org, slug, name, platform) -> Project:
        project = Project.objects.filter(organization=org, slug=slug).first()
        if project is None:
            project = create_project(org, name, platform)
            if project.slug != slug:
                project.slug = slug
                project.save(update_fields=["slug"])
        return project

    def _when(self, max_days: float, min_days: float = 0.0):
        seconds = self.rng.uniform(min_days * 86400, max_days * 86400)
        return self.now - timedelta(seconds=seconds)

    def _event_id(self, project, name: str) -> str:
        return uuid.uuid5(NAMESPACE, f"{project.slug}:{name}").hex

    def _send(self, project, name: str, event: dict, timestamp) -> str:
        key = project.keys.filter(active=True).first()
        event_id = self._event_id(project, name)
        event = {**event, "event_id": event_id, "timestamp": timestamp.timestamp()}
        payload = json.dumps(event).encode()
        header = json.dumps({"event_id": event_id, "sent_at": self.now.isoformat(), "sdk": event.get("sdk")})
        item = json.dumps({"type": "event", "length": len(payload), "content_type": "application/json"})
        body = b"\n".join([header.encode(), item.encode(), payload]) + b"\n"
        extra = {}
        if self.sent % 2 == 0:
            body = gzip.compress(body)
            extra["HTTP_CONTENT_ENCODING"] = "gzip"
        response = self.client.post(
            f"/api/{project.pk}/envelope/",
            data=body,
            content_type="application/x-sentry-envelope",
            HTTP_X_SENTRY_AUTH=f"Sentry sentry_key={key.public_key}, sentry_version=7, sentry_client=warden-demo/1.0",
            **extra,
        )
        if response.status_code != 200:
            raise CommandError(f"Ingest failed ({response.status_code}): {response.content[:200]!r}")
        self.sent += 1
        return event_id

    def _user(self):
        return dict(self.rng.choice(USERS))

    # --- backend (python / django) --------------------------------------------------------

    def _python_base(self, environment, release, transaction_name, url, method="GET"):
        user = self._user()
        return {
            "platform": "python",
            "level": "error",
            "logger": "django.request",
            "environment": environment,
            "release": release,
            "server_name": self.rng.choice(["api-1", "api-2"]) if environment == "production" else "staging-api",
            "transaction": transaction_name,
            "user": user,
            "request": {
                "url": url,
                "method": method,
                "query_string": "page=2&sort=-created",
                "headers": {
                    "Host": "api.pattern.pe",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/129.0 Safari/537.36",
                    "Accept": "application/json",
                    "Authorization": "Bearer should-be-filtered",
                },
                "env": {"REMOTE_ADDR": user["ip_address"]},
            },
            "contexts": {
                "runtime": {"type": "runtime", "name": "CPython", "version": "3.13.1"},
                "os": {"type": "os", "name": "Linux", "version": "6.12"},
            },
            "tags": {"customer_tier": self.rng.choice(["gold", "silver", "free"]), "region": "lima"},
            "sdk": {"name": "sentry.python.django", "version": "2.72.0"},
            "modules": {"django": "6.1.2", "djangorestframework": "3.18.3", "psycopg": "3.3.6"},
            "breadcrumbs": {
                "values": [
                    {
                        "timestamp": (self.now - timedelta(seconds=5)).timestamp(),
                        "type": "default",
                        "category": "django.db.backends",
                        "message": 'SELECT "orders_order"."id" FROM "orders_order" WHERE "orders_order"."id" = 4821',
                        "data": {"duration": 3.2},
                    },
                    {
                        "timestamp": (self.now - timedelta(seconds=3)).timestamp(),
                        "type": "http",
                        "category": "httplib",
                        "level": "info",
                        "data": {"method": "GET", "url": "https://pagos.example.com/v1/status", "status_code": 200},
                    },
                    {
                        "timestamp": (self.now - timedelta(seconds=1)).timestamp(),
                        "type": "log",
                        "category": "orders.services",
                        "level": "warning",
                        "message": "Orden 4821 sin cliente asociado",
                    },
                ]
            },
            "extra": {"order_id": 4821, "retry": False},
        }

    def _seed_backend(self, project):
        releases = ["backend@1.4.0", "backend@1.5.0"]

        # 1. KeyError in in-app code called from Django (line numbers change between releases).
        for n in range(10):
            release = releases[0] if n < 5 else releases[1]
            shift = 0 if release == releases[0] else 7
            env = "production" if n % 3 else "staging"
            event = self._python_base(
                env, release, "/api/orders/{id}/checkout", "https://api.pattern.pe/api/orders/4821/checkout", "POST"
            )
            event["exception"] = {
                "values": [
                    {
                        "type": "KeyError",
                        "value": "'customer_id'",
                        "module": "builtins",
                        "mechanism": {"type": "django", "handled": False},
                        "stacktrace": {
                            "frames": [
                                DJANGO_EXCEPTION,
                                DJANGO_HANDLER,
                                py_frame(
                                    "orders.views",
                                    "checkout",
                                    58 + shift,
                                    (
                                        [
                                            "    order = get_object_or_404(Order, pk=pk)",
                                            "    payload = request.data",
                                            "",
                                        ],
                                        "    invoice = build_invoice(order, payload)",
                                        ["    return Response(InvoiceSerializer(invoice).data)", ""],
                                    ),
                                    vars={"pk": "4821", "request": "<Request: POST '/api/orders/4821/checkout'>"},
                                ),
                                py_frame(
                                    "orders.services",
                                    "build_invoice",
                                    112 + shift,
                                    (
                                        [
                                            "def build_invoice(order, payload):",
                                            '    """Create the invoice for an order."""',
                                            "    totals = compute_totals(order)",
                                        ],
                                        '    customer = payload["customer_id"]',
                                        [
                                            "    return Invoice.objects.create(order=order, customer_id=customer)",
                                            "",
                                        ],
                                    ),
                                    vars={"order": "<Order: 4821>", "payload": {"items": 3, "coupon": None}},
                                ),
                            ]
                        },
                    }
                ]
            }
            self._send(project, f"keyerror-{n}", event, self._when(14))

        # 2. Database connectivity error, mostly library frames.
        for n in range(6):
            event = self._python_base(
                "production",
                releases[n % 2],
                "reports.tasks.generate_monthly_report",
                "https://api.pattern.pe/api/reports/monthly",
            )
            event["level"] = "fatal"
            event["exception"] = {
                "values": [
                    {
                        "type": "OperationalError",
                        "value": 'connection to server at "10.0.3.12", port 5432 failed: Connection refused',
                        "module": "psycopg",
                        "stacktrace": {
                            "frames": [
                                py_frame(
                                    "reports.tasks",
                                    "generate_monthly_report",
                                    41,
                                    (
                                        ["@shared_task", "def generate_monthly_report(month):"],
                                        "    rows = list(Sale.objects.filter(month=month))",
                                        ["    return render_report(rows)"],
                                    ),
                                ),
                                py_frame(
                                    "django.db.backends.base.base",
                                    "ensure_connection",
                                    279,
                                    (
                                        [
                                            "        if self.connection is None:",
                                            "            with self.wrap_database_errors:",
                                        ],
                                        "                self.connect()",
                                        [""],
                                    ),
                                    in_app=False,
                                    filename="django/db/backends/base/base.py",
                                ),
                                py_frame(
                                    "psycopg.connection",
                                    "connect",
                                    119,
                                    (
                                        ["        try:"],
                                        "            rv = cls._wait_conn(gen, timeout=timeout)",
                                        ["        except e._NO_TRACEBACK as ex:"],
                                    ),
                                    in_app=False,
                                    filename="psycopg/connection.py",
                                ),
                            ]
                        },
                    }
                ]
            }
            self._send(project, f"dberror-{n}", event, self._when(10))

        # 3. ZeroDivisionError: resolved a few days ago, then regresses.
        regression_name = "zerodiv-regression"
        regression_exists = Event.objects.filter(
            project=project, event_id=self._event_id(project, regression_name)
        ).exists()

        def zerodiv_event(release):
            event = self._python_base(
                "production", release, "/api/analytics/conversion", "https://api.pattern.pe/api/analytics/conversion"
            )
            event["exception"] = {
                "values": [
                    {
                        "type": "ZeroDivisionError",
                        "value": "division by zero",
                        "module": "builtins",
                        "stacktrace": {
                            "frames": [
                                DJANGO_HANDLER,
                                py_frame(
                                    "analytics.metrics",
                                    "conversion_rate",
                                    23,
                                    (
                                        ["def conversion_rate(visits, orders):", "    # TODO: handle empty days"],
                                        "    return orders / visits * 100",
                                        [""],
                                    ),
                                    vars={"visits": 0, "orders": 0},
                                ),
                            ]
                        },
                    }
                ]
            }
            return event

        for n in range(5):
            self._send(project, f"zerodiv-{n}", zerodiv_event(releases[0]), self._when(14, 6))
        if not regression_exists:
            Issue.objects.filter(project=project, title="ZeroDivisionError: division by zero").update(
                status=IssueStatus.RESOLVED, resolved_at=self.now - timedelta(days=4)
            )
            self._send(project, regression_name, zerodiv_event(releases[1]), self.now - timedelta(hours=2))

        # 4. ValueError in a view.
        for n in range(4):
            event = self._python_base(
                "staging" if n % 2 else "production",
                releases[1],
                "/api/catalog/products/{slug}",
                "https://api.pattern.pe/api/catalog/products/abc",
            )
            event["exception"] = {
                "values": [
                    {
                        "type": "ValueError",
                        "value": "invalid literal for int() with base 10: 'abc'",
                        "module": "builtins",
                        "stacktrace": {
                            "frames": [
                                DJANGO_HANDLER,
                                py_frame(
                                    "catalog.views",
                                    "product_detail",
                                    30,
                                    (
                                        [
                                            "def product_detail(request, slug):",
                                            "    # Legacy URLs still use numeric ids",
                                        ],
                                        "    product = Product.objects.get(pk=int(slug))",
                                        ["    return render(request, 'catalog/detail.html', {'product': product})"],
                                    ),
                                    vars={"slug": "abc"},
                                ),
                            ]
                        },
                    }
                ]
            }
            self._send(project, f"valueerror-{n}", event, self._when(7))

        # 5. A logged message (same template, different params -> one issue).
        for n in range(3):
            seconds = 30 + n * 15
            event = self._python_base(
                "production",
                releases[1],
                "payments.gateway.charge",
                "https://api.pattern.pe/api/payments/charge",
                "POST",
            )
            event.update(
                {
                    "level": "warning",
                    "logger": "payments.gateway",
                    "logentry": {
                        "message": "Payment gateway timeout after %ss",
                        "params": [seconds],
                        "formatted": f"Payment gateway timeout after {seconds}s",
                    },
                }
            )
            self._send(project, f"payment-timeout-{n}", event, self._when(5))

    # --- web (react) ----------------------------------------------------------------------

    def _browser_base(self, environment, release, url, transaction_name):
        name, version, os_name, os_version, ua = self.rng.choice(BROWSERS)
        user = self._user()
        user["ip_address"] = "{{auto}}"
        return {
            "platform": "javascript",
            "level": "error",
            "environment": environment,
            "release": release,
            "transaction": transaction_name,
            "user": user,
            "request": {"url": url, "headers": {"User-Agent": ua, "Referer": "https://app.pattern.pe/"}},
            "contexts": {
                "browser": {"type": "browser", "name": name, "version": version},
                "os": {"type": "os", "name": os_name, "version": os_version},
            },
            "tags": {
                "locale": self.rng.choice(["es-PE", "en-US"]),
                "feature_flag.new_checkout": self.rng.choice(["on", "off"]),
            },
            "sdk": {"name": "sentry.javascript.react", "version": "9.40.0"},
            "breadcrumbs": [
                {
                    "timestamp": (self.now - timedelta(seconds=9)).isoformat(),
                    "type": "navigation",
                    "category": "navigation",
                    "data": {"from": "/", "to": url.split(".pe", 1)[-1]},
                },
                {
                    "timestamp": (self.now - timedelta(seconds=6)).isoformat(),
                    "type": "http",
                    "category": "fetch",
                    "data": {"method": "GET", "url": "/api/products?page=1", "status_code": 200},
                },
                {
                    "timestamp": (self.now - timedelta(seconds=2)).isoformat(),
                    "type": "default",
                    "category": "ui.click",
                    "message": "button.add-to-cart",
                },
                {
                    "timestamp": (self.now - timedelta(seconds=1)).isoformat(),
                    "type": "debug",
                    "category": "console",
                    "level": "warning",
                    "message": 'Warning: Each child in a list should have a unique "key" prop.',
                },
            ],
        }

    def _seed_web(self, project):
        releases = {"web@2.3.0": "DiwrgTda", "web@2.4.0": "B7xk2LpQ"}
        names = list(releases)

        # 6. TypeError in a component; bundle hash changes per release but groups together.
        for n in range(7):
            release = names[0] if n < 3 else names[1]
            bundle = f"https://app.pattern.pe/assets/index-{releases[release]}.js"
            env = "production" if n % 4 else "staging"
            event = self._browser_base(env, release, "https://app.pattern.pe/catalogo", "/catalogo")
            event["exception"] = {
                "values": [
                    {
                        "type": "TypeError",
                        "value": "Cannot read properties of undefined (reading 'map')",
                        "mechanism": {"type": "onerror", "handled": False},
                        "stacktrace": {
                            "frames": [
                                js_frame(
                                    "renderWithHooks",
                                    "https://app.pattern.pe/assets/vendor-react.js",
                                    1,
                                    41210 + n,
                                    in_app=False,
                                ),
                                js_frame(
                                    "beginWork",
                                    "https://app.pattern.pe/assets/vendor-react.js",
                                    1,
                                    63004 + n,
                                    in_app=False,
                                ),
                                js_frame(
                                    "ProductList",
                                    bundle,
                                    27 + (n % 3),
                                    14,
                                    context=(
                                        [
                                            "export function ProductList({ products }: Props) {",
                                            "  const { t } = useTranslation();",
                                            "  return (",
                                        ],
                                        "    <ul>{products.map((p) => <ProductCard key={p.id} product={p} />)}</ul>",
                                        ["  );", "}"],
                                    ),
                                ),
                            ]
                        },
                    }
                ]
            }
            self._send(project, f"typeerror-{n}", event, self._when(14))

        # 7. Chunk load errors after deploys.
        for n in range(3):
            event = self._browser_base("production", names[1], "https://app.pattern.pe/checkout", "/checkout")
            event["exception"] = {
                "values": [
                    {
                        "type": "ChunkLoadError",
                        "value": f"Loading chunk {40 + n} failed.",
                        "mechanism": {"type": "onunhandledrejection", "handled": False},
                    }
                ]
            }
            event["fingerprint"] = ["chunk-load-error"]
            self._send(project, f"chunkload-{n}", event, self._when(3))

        # 8. API failure with a custom fingerprint extending the default grouping.
        for n in range(4):
            env = "production" if n % 2 else "staging"
            event = self._browser_base(env, names[n % 2], "https://app.pattern.pe/checkout", "/checkout")
            event["exception"] = {
                "values": [
                    {
                        "type": "AxiosError",
                        "value": "Request failed with status code 500",
                        "mechanism": {"type": "generic", "handled": True},
                        "stacktrace": {
                            "frames": [
                                js_frame(
                                    "dispatchRequest",
                                    "https://app.pattern.pe/assets/vendor-axios.js",
                                    1,
                                    8812,
                                    in_app=False,
                                ),
                                js_frame(
                                    "submitOrder",
                                    "app:///src/api/client.ts",
                                    44,
                                    9,
                                    context=(
                                        [
                                            "export async function submitOrder(order: Order) {",
                                            "  const payload = toPayload(order);",
                                        ],
                                        "  const { data } = await http.post('/api/orders', payload);",
                                        ["  return data;", "}"],
                                    ),
                                ),
                            ]
                        },
                    }
                ]
            }
            event["fingerprint"] = ["{{ default }}", "checkout-api"]
            event["tags"]["http.status_code"] = "500"
            self._send(project, f"axios-{n}", event, self._when(9))

        # 9. Informational message.
        for n in range(2):
            event = self._browser_base("production", names[1], "https://app.pattern.pe/admin", "/admin")
            event.update({"level": "info", "message": "Usuario sin permisos intentó acceder a /admin"})
            self._send(project, f"admin-message-{n}", event, self._when(6))
