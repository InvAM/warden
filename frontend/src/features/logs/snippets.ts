// Code to send logs from an app (Sentry SDK or OpenTelemetry), shared by "Enviar logs y uso" and the empty Logs page.
import type { LogSettings } from "./api";

export type Snippet = "python" | "node" | "otlp";

export const SNIPPETS: { id: Snippet; label: string }[] = [
  { id: "python", label: "Python (Sentry)" },
  { id: "node", label: "Node (Sentry)" },
  { id: "otlp", label: "OpenTelemetry" },
];

export function snippet(kind: Snippet, s: LogSettings, dsn: string | null): { lang: string; code: string; note?: string } {
  const key = s.publicKey ?? "<clave-pública>";
  switch (kind) {
    case "python":
      return {
        lang: "python",
        code: `import logging
import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

sentry_sdk.init(
    dsn="${dsn ?? "<DSN del proyecto>"}",
    enable_logs=True,
    integrations=[LoggingIntegration(sentry_logs_level=logging.INFO)],
)

# API de logs del SDK (atributos estructurados):
sentry_sdk.logger.info("Pedido {order_id} pagado", order_id=55)
# O el logging estándar de Python (INFO o más):
logging.getLogger("tienda").warning("Stock bajo para %s", "SKU-1")`,
        note: "Requiere sentry-sdk 2.35 o superior. Los logs llevan el trace_id de la transacción activa.",
      };
    case "node":
      return {
        lang: "javascript",
        code: `import * as Sentry from "@sentry/node";

Sentry.init({
  dsn: "${dsn ?? "<DSN del proyecto>"}",
  enableLogs: true,
  // Opcional: enviar también console.log/warn/error
  integrations: [Sentry.consoleLoggingIntegration({ levels: ["log", "warn", "error"] })],
});

Sentry.logger.info("Pedido pagado", { orderId: 55 });
Sentry.logger.error(Sentry.logger.fmt\`Fallo al cobrar al cliente \${customerId}\`);`,
        note: "Requiere @sentry/node (o @sentry/browser) 9.41 o superior.",
      };
    case "otlp":
      return {
        lang: "bash",
        code: `# Cualquier SDK de OpenTelemetry (OTLP/HTTP, JSON o protobuf):
export OTEL_LOGS_EXPORTER=otlp
export OTEL_EXPORTER_OTLP_LOGS_ENDPOINT="${s.otlpLogsUrl}"
export OTEL_EXPORTER_OTLP_LOGS_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_LOGS_HEADERS="Authorization=Bearer ${key}"`,
        note: "service.name, deployment.environment y host.name se convierten en etiquetas del stream.",
      };
  }
}

const PYTHON = new Set(["python", "django", "flask", "fastapi"]);
const NODE = new Set(["javascript", "react", "nextjs", "vue", "angular", "node", "express", "react-native"]);

/** The snippet that fits the project's platform best: the Sentry SDK when it can send logs, OpenTelemetry otherwise. */
export function snippetFor(platform: string): Snippet {
  if (PYTHON.has(platform)) return "python";
  if (NODE.has(platform)) return "node";
  return "otlp";
}
