// Recommended client-side configuration: the first privacy layer (Warden's server scrubbing is the second).

export const pythonSnippet = (dsn: string) => `import sentry_sdk

# Claves cuyo valor nunca debe salir de la aplicación (prompts y respuestas del LLM, datos del cliente).
SENSITIVE_KEYS = {"prompt", "prompts", "messages", "completion", "input", "output", "email", "phone"}


def _strip(value):
    if isinstance(value, dict):
        return {k: "[filtrado]" if str(k).lower() in SENSITIVE_KEYS else _strip(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def before_send(event, hint):
    user = event.get("user") or {}
    event["user"] = {"id": user["id"]} if user.get("id") else {}  # sólo un id opaco (p. ej. la tienda)
    event["extra"] = _strip(event.get("extra") or {})
    event["contexts"] = _strip(event.get("contexts") or {})
    (event.get("request") or {}).pop("data", None)
    return event


def before_breadcrumb(crumb, hint):
    if crumb.get("data"):
        crumb["data"] = _strip(crumb["data"])
    return crumb


sentry_sdk.init(
    dsn="${dsn}",
    send_default_pii=False,
    include_local_variables=False,
    max_request_body_size="never",
    before_send=before_send,
    before_breadcrumb=before_breadcrumb,
    # sentry-sdk >= 2.72 también acepta:
    # data_collection={"user_info": False, "http_bodies": [], "stack_frame_variables": False,
    #                  "gen_ai": {"inputs": False, "outputs": False}},
)
`;

export const javascriptSnippet = (dsn: string) => `import * as Sentry from "@sentry/node"; // o @sentry/browser, @sentry/react…

// Claves cuyo valor nunca debe salir de la aplicación (prompts y respuestas del LLM, datos del cliente).
const SENSITIVE_KEYS = new Set(["prompt", "prompts", "messages", "completion", "input", "output", "email", "phone"]);

const strip = (value) => {
  if (Array.isArray(value)) return value.map(strip);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value).map(([k, v]) => [k, SENSITIVE_KEYS.has(k.toLowerCase()) ? "[filtrado]" : strip(v)]),
    );
  }
  return value;
};

Sentry.init({
  dsn: "${dsn}",
  sendDefaultPii: false,
  includeLocalVariables: false, // @sentry/node
  integrations: [Sentry.httpIntegration({ maxIncomingRequestBodySize: "none" })], // @sentry/node
  beforeSend(event) {
    event.user = event.user?.id ? { id: event.user.id } : undefined; // sólo un id opaco
    event.extra = strip(event.extra);
    event.contexts = strip(event.contexts);
    if (event.request) delete event.request.data;
    return event;
  },
  beforeBreadcrumb(crumb) {
    if (crumb.data) crumb.data = strip(crumb.data);
    return crumb;
  },
});
`;
