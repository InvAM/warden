// Dev-only in-memory implementation of the Warden API (VITE_MOCK=1).
// Never imported by production builds: main.tsx guards the dynamic import
// with a statically-replaced env flag.
import type {
  EventDetail, EventSummary, Frame, IssueDetail, IssueSummary, Key, Member, OrgSummary, Project, Role, User,
} from "../api";

const HOUR = 3600_000;
const now = Date.now();
const iso = (t: number) => new Date(t).toISOString();

let seed = 7;
const rnd = () => {
  seed = (seed * 16807) % 2147483647;
  return (seed - 1) / 2147483646;
};
const hex = (n: number) => Array.from({ length: n }, () => Math.floor(rnd() * 16).toString(16)).join("");

const user: User = { id: 1, email: "famos@pattern.pe", name: "Fernando Amos", picture: "" };

interface OrgRec { slug: string; name: string; role: Role }
const orgs: OrgRec[] = [
  { slug: "pattern", name: "Pattern", role: "owner" },
  { slug: "cliente-retail", name: "Cliente Retail", role: "member" },
];

const members: Record<string, Member[]> = {
  pattern: [
    { userId: 1, email: user.email, name: user.name, picture: "", role: "owner", joinedAt: iso(now - 90 * 24 * HOUR) },
    { userId: 2, email: "lucia.quispe@pattern.pe", name: "Lucía Quispe", picture: "", role: "admin", joinedAt: iso(now - 60 * 24 * HOUR) },
    { userId: 3, email: "diego.rojas@pattern.pe", name: "Diego Rojas", picture: "", role: "member", joinedAt: iso(now - 12 * 24 * HOUR) },
  ],
  "cliente-retail": [
    { userId: 4, email: "ana.torres@pattern.pe", name: "Ana Torres", picture: "", role: "owner", joinedAt: iso(now - 30 * 24 * HOUR) },
    { userId: 1, email: user.email, name: user.name, picture: "", role: "member", joinedAt: iso(now - 5 * 24 * HOUR) },
  ],
};
const invitations: Record<string, { email: string; role: Role; createdAt: string }[]> = {
  pattern: [{ email: "nuevo.dev@pattern.pe", role: "member", createdAt: iso(now - 26 * HOUR) }],
  "cliente-retail": [],
};

interface ProjectRec { org: string; p: Project; keys: Key[]; counter: number }
let nextProjectId = 10;
let nextKeyId = 100;

function makeKey(projectId: number, label: string): Key {
  const pk = hex(32);
  return { id: nextKeyId++, label, publicKey: pk, dsn: `https://${pk}@warden.patternqa.com/${projectId}`, active: true, createdAt: iso(now - 20 * 24 * HOUR) };
}

const series = (peak: number, n = 24) => Array.from({ length: n }, (_, i) => Math.max(0, Math.round(peak * (0.25 + 0.75 * Math.sin((i / n) * Math.PI)) * rnd() + (i === n - 1 ? peak / 3 : 0))));

function makeProject(org: string, name: string, slug: string, platform: Project["platform"], peak: number): ProjectRec {
  const id = nextProjectId++;
  const s = peak ? series(peak) : Array(24).fill(0);
  const key = makeKey(id, "Default");
  return {
    org,
    counter: 0,
    keys: [key],
    p: { id, slug, name, platform, createdAt: iso(now - 40 * 24 * HOUR), unresolvedCount: 0, events24h: s.reduce((a, b) => a + b, 0), series24h: s, dsn: key.dsn, rateLimitPerMinute: null, defaultRateLimitPerMinute: 600 },
  };
}

const projects: ProjectRec[] = [
  makeProject("pattern", "Backend", "backend", "django", 40),
  makeProject("pattern", "Tienda web", "tienda-web", "react", 22),
  makeProject("pattern", "App móvil", "app-movil", "flutter", 6),
  makeProject("pattern", "Pagos API", "pagos-api", "node", 0),
  makeProject("cliente-retail", "Portal", "portal", "nextjs", 12),
];

interface IssueRec { project: number; issue: IssueDetail; events: EventDetail[] }
const issues: IssueRec[] = [];
let nextIssueId = 1;

const ISSUE_TEMPLATES: { type: string; value: string; culprit: string; level: string; file: string; fn: string; module: string }[] = [
  { type: "KeyError", value: "'customer_id'", culprit: "apps.orders.services in confirm_order", level: "error", file: "apps/orders/services.py", fn: "confirm_order", module: "apps.orders.services" },
  { type: "IntegrityError", value: 'duplicate key value violates unique constraint "billing_invoice_number_key"', culprit: "apps.billing.views in InvoiceCreate.post", level: "fatal", file: "apps/billing/views.py", fn: "post", module: "apps.billing.views" },
  { type: "TimeoutError", value: "Read timed out after 10s calling https://api.sunat.gob.pe/v1/comprobantes", culprit: "apps.sunat.client in send_invoice", level: "error", file: "apps/sunat/client.py", fn: "send_invoice", module: "apps.sunat.client" },
  { type: "DeprecationWarning", value: "USE_L10N is deprecated", culprit: "warden.settings", level: "warning", file: "warden/settings.py", fn: "<module>", module: "warden.settings" },
  { type: "ValueError", value: "invalid literal for int() with base 10: 'abc'", culprit: "apps.catalog.filters in parse_page", level: "error", file: "apps/catalog/filters.py", fn: "parse_page", module: "apps.catalog.filters" },
  { type: "PermissionDenied", value: "User 4812 cannot access tenant 77", culprit: "apps.core.middleware in TenantMiddleware.__call__", level: "info", file: "apps/core/middleware.py", fn: "__call__", module: "apps.core.middleware" },
  { type: "ZeroDivisionError", value: "division by zero", culprit: "apps.reports.metrics in conversion_rate", level: "error", file: "apps/reports/metrics.py", fn: "conversion_rate", module: "apps.reports.metrics" },
];
const JS_TEMPLATES = [
  { type: "TypeError", value: "Cannot read properties of undefined (reading 'price')", culprit: "src/cart/CartSummary.tsx in CartSummary", level: "error", file: "src/cart/CartSummary.tsx", fn: "CartSummary", module: "" },
  { type: "ChunkLoadError", value: "Loading chunk 412 failed.", culprit: "/checkout", level: "error", file: "webpack/runtime/jsonp", fn: "loadChunk", module: "" },
  { type: "Error", value: "Network request failed: POST /api/cart/items 502", culprit: "src/api/client.ts in request", level: "warning", file: "src/api/client.ts", fn: "request", module: "" },
];

function frames(t: (typeof ISSUE_TEMPLATES)[number], js: boolean): Frame[] {
  const lib = (file: string, fn: string, line: number): Frame => ({
    filename: file, absPath: js ? `https://tienda.pattern.pe/${file}` : `/srv/app/.venv/lib/python3.13/site-packages/${file}`, module: null, function: fn,
    lineno: line, colno: js ? 14 : null, inApp: false, contextLine: null, preContext: [], postContext: [], vars: null,
  });
  if (js) {
    return [
      lib("node_modules/react-dom/cjs/react-dom-client.production.js", "performWorkOnRoot", 11283),
      lib("node_modules/react-dom/cjs/react-dom-client.production.js", "renderWithHooks", 4518),
      { filename: "src/cart/useCart.ts", absPath: "https://tienda.pattern.pe/assets/index-3f2a1b.js", module: null, function: "useCart", lineno: 41, colno: 22, inApp: true,
        contextLine: "  const items = cart.lines.map(toItem);", preContext: ["export function useCart() {", "  const cart = useStore((s) => s.cart);"], postContext: ["  return { items, total: sum(items) };", "}"], vars: null },
      { filename: t.file, absPath: `https://tienda.pattern.pe/assets/index-3f2a1b.js`, module: null, function: t.fn, lineno: 27, colno: 31, inApp: true,
        contextLine: "  const subtotal = items[0].product.price * items[0].qty;",
        preContext: ["export function CartSummary() {", "  const { items } = useCart();", "  const currency = useCurrency();", ""],
        postContext: ["  return (", '    <aside className="summary">', "      <Money value={subtotal} currency={currency} />"], vars: { items: "[]", currency: "'PEN'" } },
    ];
  }
  return [
    lib("django/core/handlers/exception.py", "inner", 55),
    lib("django/core/handlers/base.py", "_get_response", 197),
    lib("django/views/generic/base.py", "view", 104),
    { filename: "apps/orders/views.py", absPath: "/srv/app/apps/orders/views.py", module: "apps.orders.views", function: "OrderConfirmView.post", lineno: 88, colno: null, inApp: true,
      contextLine: "        order = services.confirm_order(request.user, payload)",
      preContext: ["    def post(self, request, pk):", "        payload = OrderConfirmSerializer(data=request.data)", "        payload.is_valid(raise_exception=True)"],
      postContext: ["        return Response(OrderSerializer(order).data)", ""], vars: { pk: "'8812'", request: "<Request: POST '/api/orders/8812/confirm'>", self: "<OrderConfirmView>" } },
    { filename: t.file, absPath: `/srv/app/${t.file}`, module: t.module, function: t.fn, lineno: 212, colno: null, inApp: true,
      contextLine: "    customer = Customer.objects.get(pk=data['customer_id'])",
      preContext: ["def confirm_order(user, payload):", "    data = payload.validated_data", "    order = Order.objects.select_for_update().get(pk=data['order'])", "    # Snapshot the customer at confirmation time"],
      postContext: ["    order.customer_snapshot = customer.to_snapshot()", "    order.status = Order.CONFIRMED", "    order.save()"],
      vars: { data: "{'order': 8812, 'items': [{'sku': 'CAM-001', 'qty': 2}], 'coupon': None}", order: "<Order: #8812>", payload: "<OrderConfirmSerializer>", user: "<User: lucia.quispe@pattern.pe>" } },
  ];
}

function makeEvent(rec: IssueRec, t: number, i: number, js: boolean, tpl: (typeof ISSUE_TEMPLATES)[number]): EventDetail {
  const env = i % 4 === 0 ? "staging" : "production";
  const release = js ? `tienda-web@2.${4 + (i % 3)}.0` : `backend@1.${18 + (i % 2)}.${i % 5}`;
  const eventId = hex(32);
  return {
    eventId, issueId: rec.issue.id, timestamp: iso(t), receivedAt: iso(t + 380), level: tpl.level, platform: js ? "javascript" : "python",
    environment: env, release, title: `${tpl.type}: ${tpl.value}`, message: "", culprit: tpl.culprit,
    tags: [["environment", env], ["release", release], ["level", tpl.level], ...(js ? ([["browser", "Chrome 129"], ["os", "Android 14"], ["url", "https://tienda.pattern.pe/checkout"]] as [string, string][]) : ([["server_name", "qa-app-1"], ["runtime", "CPython 3.13.1"], ["transaction", "/api/orders/{pk}/confirm"]] as [string, string][]))],
    user: { id: String(4800 + (i % 9)), email: `cliente${i % 9}@correo.pe`, ip_address: `190.236.${i % 200}.12` },
    request: js
      ? { url: "https://tienda.pattern.pe/checkout", method: "GET", headers: { "User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/129.0", Referer: "https://tienda.pattern.pe/carrito" } }
      : { url: "https://api.pattern.pe/api/orders/8812/confirm", method: "POST", query_string: "source=web&retry=0", data: { order: 8812, items: [{ sku: "CAM-001", qty: 2 }], coupon: null }, headers: [["Content-Type", "application/json"], ["X-Request-Id", hex(16)], ["User-Agent", "okhttp/4.12.0"]] },
    contexts: js
      ? { browser: { name: "Chrome", version: "129.0.6668", type: "browser" }, os: { name: "Android", version: "14", type: "os" }, device: { family: "Pixel 7", model: "GVU6C", type: "device" } }
      : { runtime: { name: "CPython", version: "3.13.1", type: "runtime" }, os: { name: "Linux", version: "6.12", kernel_version: "6.12.9-amd64", type: "os" }, trace: { trace_id: hex(32), span_id: hex(16), op: "http.server", status: "internal_error", type: "trace" } },
    sdk: js ? { name: "sentry.javascript.react", version: "9.12.0" } : { name: "sentry.python.django", version: "2.24.1" },
    extra: { "sys.argv": ["gunicorn", "warden.wsgi"], tenant: 77 },
    fingerprint: [], transaction: js ? "/checkout" : "/api/orders/{pk}/confirm", serverName: js ? null : "qa-app-1",
    exception: {
      values: [
        ...(js ? [] : [{ type: "Customer.DoesNotExist", value: "Customer matching query does not exist.", module: "apps.customers.models", mechanism: null, stacktrace: { frames: frames(tpl, js).slice(-1) } }]),
        { type: tpl.type, value: tpl.value, module: tpl.module || null, mechanism: { type: js ? "onerror" : "django", handled: false }, stacktrace: { frames: frames(tpl, js) } },
      ],
    },
    threads: null,
    breadcrumbs: js
      ? [
          { timestamp: (t - 9000) / 1000, type: "navigation", category: "navigation", level: "info", message: null, data: { from: "/carrito", to: "/checkout" } },
          { timestamp: (t - 6400) / 1000, type: "http", category: "fetch", level: "info", message: null, data: { method: "GET", url: "/api/cart", status_code: 200 } },
          { timestamp: (t - 2100) / 1000, type: "default", category: "ui.click", level: "info", message: "button#pay.btn-primary", data: null },
          { timestamp: (t - 900) / 1000, type: "http", category: "fetch", level: "error", message: null, data: { method: "POST", url: "/api/cart/items", status_code: 502 } },
          { timestamp: (t - 200) / 1000, type: "debug", category: "console", level: "warning", message: "Cart is empty after refresh", data: { logger: "console" } },
        ]
      : [
          { timestamp: (t - 1500) / 1000, type: "default", category: "query", level: "info", message: 'SELECT "orders_order"."id" FROM "orders_order" WHERE "orders_order"."id" = 8812 FOR UPDATE', data: null },
          { timestamp: (t - 1200) / 1000, type: "http", category: "httplib", level: "info", message: null, data: { method: "GET", url: "https://api.culqi.com/v2/charges/chr_live_123", status_code: 200 } },
          { timestamp: (t - 300) / 1000, type: "default", category: "apps.orders", level: "warning", message: "Customer snapshot missing, falling back to payload", data: { order: 8812 } },
        ],
    previousEventId: null, nextEventId: null,
  };
}

function addIssue(projectId: number, tpl: (typeof ISSUE_TEMPLATES)[number], js: boolean, count: number, ageH: number, lastH: number, status: IssueSummary["status"]) {
  const rec = projects.find((p) => p.p.id === projectId)!;
  rec.counter += 1;
  const id = nextIssueId++;
  const s24 = series(Math.max(1, Math.round(count / 30)));
  const issue: IssueDetail = {
    id, shortId: `${rec.p.slug.toUpperCase()}-${rec.counter.toString(36).toUpperCase()}`, title: `${tpl.type}: ${tpl.value}`, culprit: tpl.culprit, level: tpl.level,
    platform: js ? "javascript" : "python", status, firstSeen: iso(now - ageH * HOUR), lastSeen: iso(now - lastH * HOUR), count, userCount: Math.max(1, Math.round(count / 7)),
    metadata: { type: tpl.type, value: tpl.value, filename: tpl.file, function: tpl.fn }, series24h: s24, series14d: series(Math.max(2, count / 6), 14),
    firstRelease: js ? "tienda-web@2.4.0" : "backend@1.18.0", lastRelease: js ? "tienda-web@2.6.0" : "backend@1.19.4",
    environments: [{ name: "production", count: Math.round(count * 0.8) }, { name: "staging", count: Math.round(count * 0.2) }],
    tags: [
      { key: "release", totalValues: count, topValues: [{ value: issueRel(js, 0), count: Math.round(count * 0.55) }, { value: issueRel(js, 1), count: Math.round(count * 0.3) }, { value: issueRel(js, 2), count: Math.round(count * 0.1) }] },
      ...(js
        ? [
            { key: "browser", totalValues: count, topValues: [{ value: "Chrome 129", count: Math.round(count * 0.62) }, { value: "Safari 18", count: Math.round(count * 0.25) }, { value: "Firefox 131", count: Math.round(count * 0.08) }] },
            { key: "os", totalValues: count, topValues: [{ value: "Android 14", count: Math.round(count * 0.5) }, { value: "iOS 18", count: Math.round(count * 0.3) }, { value: "Windows 11", count: Math.round(count * 0.2) }] },
          ]
        : [
            { key: "server_name", totalValues: count, topValues: [{ value: "qa-app-1", count: Math.round(count * 0.5) }, { value: "qa-app-2", count: Math.round(count * 0.5) }] },
            { key: "transaction", totalValues: count, topValues: [{ value: "/api/orders/{pk}/confirm", count }] },
          ]),
      { key: "level", totalValues: count, topValues: [{ value: tpl.level, count }] },
    ],
    latestEventId: null, oldestEventId: null,
  };
  const r: IssueRec = { project: projectId, issue, events: [] };
  const n = Math.min(count, 6);
  for (let i = 0; i < n; i++) r.events.push(makeEvent(r, now - lastH * HOUR - i * 37 * 60_000, i, js, tpl));
  r.events.forEach((e, i) => {
    e.nextEventId = i > 0 ? r.events[i - 1].eventId : null;
    e.previousEventId = i < r.events.length - 1 ? r.events[i + 1].eventId : null;
  });
  issue.latestEventId = r.events[0]?.eventId ?? null;
  issue.oldestEventId = r.events[r.events.length - 1]?.eventId ?? null;
  issues.push(r);
}
function issueRel(js: boolean, i: number) {
  return js ? `tienda-web@2.${6 - i}.0` : `backend@1.19.${4 - i}`;
}

const backend = projects[0].p.id;
const web = projects[1].p.id;
const mobile = projects[2].p.id;
const counts = [1834, 412, 97, 63, 22, 9, 3];
const ages = [[300, 0.05], [72, 0.4], [26, 1.2], [500, 3], [6, 0.2], [200, 30], [40, 39]];
ISSUE_TEMPLATES.forEach((t, i) => addIssue(backend, t, false, counts[i], ages[i][0], ages[i][1], i === 5 ? "ignored" : i === 6 ? "resolved" : "unresolved"));
JS_TEMPLATES.forEach((t, i) => addIssue(web, t, true, [920, 140, 58][i], [48, 10, 300][i], [0.1, 2, 6][i], "unresolved"));
addIssue(mobile, { ...JS_TEMPLATES[0], type: "StateError", value: "Bad state: No element", culprit: "lib/cart/cart_repository.dart in CartRepository.first", file: "lib/cart/cart_repository.dart", fn: "first" }, true, 14, 20, 1, "unresolved");
// Pad the backend with extra issues to exercise pagination.
for (let i = 0; i < 24; i++) {
  addIssue(backend, { ...ISSUE_TEMPLATES[i % 7], value: `${ISSUE_TEMPLATES[i % 7].value} (#${i + 2})` }, false, 2 + ((i * 7) % 30), 100 + i, 5 + i, "unresolved");
}

function refreshCounts() {
  for (const pr of projects) pr.p.unresolvedCount = issues.filter((i) => i.project === pr.p.id && i.issue.status === "unresolved").length;
}
refreshCounts();

// ---------------------------------------------------------------- routing

class HttpError {
  constructor(public status: number, public detail: string) {}
}
const json = (status: number, body: unknown) =>
  new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const SESSION_KEY = "warden-mock-session";
const loggedIn = () => {
  if (new URLSearchParams(window.location.search).get("mockauth") === "out") return false;
  try {
    return sessionStorage.getItem(SESSION_KEY) !== "out";
  } catch {
    return true;
  }
};
const setLogged = (v: boolean) => {
  try {
    sessionStorage.setItem(SESSION_KEY, v ? "in" : "out");
  } catch {
    /* ignore */
  }
};

function summary(i: IssueDetail): IssueSummary {
  const { firstRelease, lastRelease, environments, tags, series14d, latestEventId, oldestEventId, ...rest } = i;
  void firstRelease; void lastRelease; void environments; void tags; void series14d; void latestEventId; void oldestEventId;
  return rest;
}

function findOrg(slug: string): OrgRec {
  const o = orgs.find((x) => x.slug === slug);
  if (!o) throw new HttpError(404, "Organización no encontrada.");
  return o;
}
function findProject(org: string, slug: string): ProjectRec {
  const p = projects.find((x) => x.org === org && x.p.slug === slug);
  if (!p) throw new HttpError(404, "Proyecto no encontrado.");
  return p;
}
function requireAdmin(o: OrgRec) {
  if (o.role === "member") throw new HttpError(403, "Necesitas ser administrador para esta acción.");
}
function projectView(pr: ProjectRec): Project {
  return { ...pr.p, dsn: pr.keys.find((k) => k.active)?.dsn ?? null };
}

async function handle(method: string, path: string, query: URLSearchParams, body: Record<string, unknown>): Promise<Response> {
  const seg = path.replace(/^\/api\/?/, "").replace(/\/$/, "").split("/").map(decodeURIComponent);

  if (path === "/api/auth/config") return json(200, { googleClientId: "", allowedDomains: ["pattern.pe"], devLogin: true });
  if (path === "/api/auth/dev-login") {
    setLogged(true);
    return json(200, { user });
  }
  if (path === "/api/auth/logout") {
    setLogged(false);
    return json(204, undefined);
  }
  if (!loggedIn()) throw new HttpError(401, "Inicia sesión para continuar.");
  if (path === "/api/me") return json(200, { user, organizations: orgs.map(({ slug, name, role }): OrgSummary => ({ slug, name, role })) });

  if (seg[0] !== "orgs") throw new HttpError(404, "No encontrado.");
  if (seg.length === 1 && method === "POST") {
    const name = String(body.name ?? "").trim();
    const slug = name.toLowerCase().normalize("NFD").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    const o: OrgRec = { slug, name, role: "owner" };
    orgs.push(o);
    members[slug] = [{ userId: 1, email: user.email, name: user.name, picture: "", role: "owner", joinedAt: iso(Date.now()) }];
    invitations[slug] = [];
    return json(201, o);
  }
  const o = findOrg(seg[1]);
  if (seg.length === 2) {
    if (method === "PATCH") {
      requireAdmin(o);
      o.name = String(body.name);
    }
    if (method === "DELETE") {
      orgs.splice(orgs.indexOf(o), 1);
      return json(204, undefined);
    }
    return json(200, o);
  }
  if (seg[2] === "members") {
    if (seg.length === 3) return json(200, { members: members[o.slug], invitations: invitations[o.slug] });
    const uid = Number(seg[3]);
    const m = members[o.slug].find((x) => x.userId === uid);
    if (!m) throw new HttpError(404, "Miembro no encontrado.");
    if (method === "PATCH") {
      m.role = body.role as Role;
      return json(200, m);
    }
    members[o.slug] = members[o.slug].filter((x) => x !== m);
    if (uid === user.id) orgs.splice(orgs.indexOf(o), 1);
    return json(204, undefined);
  }
  if (seg[2] === "invitations") {
    requireAdmin(o);
    if (method === "POST") {
      const email = String(body.email);
      if (!email.endsWith("@pattern.pe")) throw new HttpError(400, "Sólo se permiten correos @pattern.pe.");
      const inv = { email, role: body.role as Role, createdAt: iso(Date.now()) };
      invitations[o.slug].push(inv);
      return json(201, { invitation: inv });
    }
    invitations[o.slug] = invitations[o.slug].filter((i) => i.email !== seg[3]);
    return json(204, undefined);
  }
  if (seg[2] !== "projects") throw new HttpError(404, "No encontrado.");
  if (seg.length === 3) {
    if (method === "POST") {
      requireAdmin(o);
      const name = String(body.name);
      const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
      const pr = makeProject(o.slug, name, slug, body.platform as Project["platform"], 0);
      projects.push(pr);
      return json(201, projectView(pr));
    }
    return json(200, projects.filter((p) => p.org === o.slug).map((p) => { const { dsn, ...rest } = projectView(p); void dsn; return rest; }));
  }
  const pr = findProject(o.slug, seg[3]);
  if (seg.length === 4) {
    if (method === "PATCH") {
      requireAdmin(o);
      Object.assign(pr.p, body);
    }
    if (method === "DELETE") {
      requireAdmin(o);
      projects.splice(projects.indexOf(pr), 1);
      return json(204, undefined);
    }
    return json(200, projectView(pr));
  }
  const sub = seg[4];
  if (sub === "keys") {
    if (seg.length === 5 && method === "POST") {
      requireAdmin(o);
      const k = makeKey(pr.p.id, String(body.label));
      k.createdAt = iso(Date.now());
      pr.keys.push(k);
      return json(201, k);
    }
    if (seg.length === 5) return json(200, pr.keys);
    const k = pr.keys.find((x) => x.id === Number(seg[5]));
    if (!k) throw new HttpError(404, "Clave no encontrada.");
    requireAdmin(o);
    if (method === "DELETE") {
      pr.keys = pr.keys.filter((x) => x !== k);
      return json(204, undefined);
    }
    Object.assign(k, body);
    return json(200, k);
  }
  if (sub === "environments") return json(200, ["production", "staging"]);
  if (sub === "releases") {
    const vs = pr.p.platform === "react" ? ["tienda-web@2.6.0", "tienda-web@2.5.0", "tienda-web@2.4.0"] : ["backend@1.19.4", "backend@1.19.3", "backend@1.18.0"];
    return json(200, vs.map((v, i) => ({ version: v, firstSeen: iso(now - (i + 1) * 72 * HOUR), lastSeen: iso(now - i * 72 * HOUR), eventCount: 300 - i * 80 })));
  }
  if (sub !== "issues") throw new HttpError(404, "No encontrado.");
  const projIssues = issues.filter((i) => i.project === pr.p.id);
  if (seg.length === 5) {
    if (method === "PATCH") {
      const ids = body.ids as number[];
      projIssues.forEach((i) => ids.includes(i.issue.id) && (i.issue.status = body.status as IssueSummary["status"]));
      refreshCounts();
      return json(200, { updated: ids.length });
    }
    const status = query.get("status") || "unresolved";
    const q = (query.get("query") || "").toLowerCase();
    const level = query.get("level");
    const sort = query.get("sort") || "lastSeen";
    const page = Number(query.get("page") || 1);
    const limit = Number(query.get("limit") || 25);
    let list = projIssues.map((i) => i.issue).filter((i) => status === "all" || i.status === status);
    if (q) list = list.filter((i) => i.title.toLowerCase().includes(q) || i.culprit.toLowerCase().includes(q) || i.shortId.toLowerCase() === q);
    if (level) list = list.filter((i) => i.level === level);
    if (query.get("environment") === "staging") list = list.filter((i) => i.id % 3 === 0);
    const key = { lastSeen: (i: IssueDetail) => -Date.parse(i.lastSeen), firstSeen: (i: IssueDetail) => -Date.parse(i.firstSeen), count: (i: IssueDetail) => -i.count, users: (i: IssueDetail) => -i.userCount }[sort as "count"];
    list.sort((a, b) => key(a) - key(b));
    const pages = Math.max(1, Math.ceil(list.length / limit));
    return json(200, { results: list.slice((page - 1) * limit, page * limit).map(summary), total: list.length, page, pages });
  }
  const rec = projIssues.find((i) => String(i.issue.id) === seg[5]);
  if (!rec) throw new HttpError(404, "Issue no encontrado.");
  if (seg.length === 6) {
    if (method === "PATCH") {
      rec.issue.status = body.status as IssueSummary["status"];
      refreshCounts();
    }
    if (method === "DELETE") {
      issues.splice(issues.indexOf(rec), 1);
      refreshCounts();
      return json(204, undefined);
    }
    return json(200, rec.issue);
  }
  if (seg[6] === "events") {
    if (seg.length === 7) {
      const results: EventSummary[] = rec.events.map((e) => ({ eventId: e.eventId, timestamp: e.timestamp, title: e.title, level: e.level, environment: e.environment, release: e.release, user: e.user }));
      return json(200, { results, total: results.length, page: 1, pages: 1 });
    }
    const ref = seg[7];
    const ev = ref === "latest" ? rec.events[0] : ref === "oldest" ? rec.events[rec.events.length - 1] : rec.events.find((e) => e.eventId === ref);
    if (!ev) throw new HttpError(404, "Evento no encontrado.");
    return json(200, ev);
  }
  throw new HttpError(404, "No encontrado.");
}

export function installMock() {
  const realFetch = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url, window.location.origin);
    if (!url.pathname.startsWith("/api/")) return realFetch(input, init);
    const method = (init?.method || "GET").toUpperCase();
    let body: Record<string, unknown> = {};
    if (typeof init?.body === "string") {
      try {
        body = JSON.parse(init.body);
      } catch {
        body = {};
      }
    }
    await new Promise((r) => setTimeout(r, 120 + Math.random() * 180));
    try {
      return await handle(method, url.pathname, url.searchParams, body);
    } catch (err) {
      if (err instanceof HttpError) return json(err.status, { detail: err.detail });
      console.error(err);
      return json(500, { detail: "Error del mock." });
    }
  };
  document.cookie = "csrftoken=mock-token; path=/";
  const theme = new URLSearchParams(window.location.search).get("mocktheme");
  if (theme === "light" || theme === "dark") {
    try {
      localStorage.setItem("warden-theme", theme);
    } catch {
      /* ignore */
    }
    document.documentElement.setAttribute("data-theme", theme);
  }
  console.info("[warden] API simulada activa (VITE_MOCK=1)");
}
