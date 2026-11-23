// G1: platform-aware SDK snippets for the performance, IA and profiling empty states.
// The DSN goes in already filled (`dsnOrPlaceholder`), so the snippet can be pasted as is.
import type { Platform } from "../../api";

export type SdkFamily = "python" | "node" | "browser";

export interface Snippet {
  code: string;
  lang: string;
  /** Shown under the snippet when the example is not in the project's own language. */
  note?: string;
}

const PYTHON = new Set<string>(["python", "django", "flask", "fastapi"]);
const NODE = new Set<string>(["node", "express"]);
const BROWSER = new Set<string>(["javascript", "react", "nextjs", "vue", "angular", "react-native"]);

/** SDK family whose snippet fits the project's platform; `exact` is false when we fall back to Python. */
export function sdkFamily(platform: Platform | string | null | undefined): { family: SdkFamily; exact: boolean } {
  const p = platform ?? "";
  if (PYTHON.has(p)) return { family: "python", exact: true };
  if (NODE.has(p)) return { family: "node", exact: true };
  if (BROWSER.has(p)) return { family: "browser", exact: true };
  return { family: "python", exact: false };
}

const FALLBACK_NOTE = "Ejemplo en Python: tu SDK de Sentry tiene las mismas opciones con el nombre de su lenguaje.";

function browserPackage(platform: string | null | undefined): string {
  switch (platform) {
    case "react":
      return "@sentry/react";
    case "nextjs":
      return "@sentry/nextjs";
    case "vue":
      return "@sentry/vue";
    case "angular":
      return "@sentry/angular";
    case "react-native":
      return "@sentry/react-native";
    default:
      return "@sentry/browser";
  }
}

export function tracingSnippet(platform: Platform | string | null | undefined, dsn: string): Snippet {
  const { family, exact } = sdkFamily(platform);
  if (family === "node")
    return {
      lang: "javascript",
      code: `const Sentry = require("@sentry/node");

Sentry.init({
  dsn: "${dsn}",
  // Mide el 20 % de las transacciones (usa 1.0 mientras pruebas).
  tracesSampleRate: 0.2,
});`,
    };
  if (family === "browser")
    return {
      lang: "javascript",
      code: `import * as Sentry from "${browserPackage(platform)}";

Sentry.init({
  dsn: "${dsn}",
  integrations: [Sentry.browserTracingIntegration()],
  // Mide el 20 % de las cargas y navegaciones (usa 1.0 mientras pruebas).
  tracesSampleRate: 0.2,
});`,
    };
  return {
    lang: "python",
    note: exact ? undefined : FALLBACK_NOTE,
    code: `import sentry_sdk

sentry_sdk.init(
    dsn="${dsn}",
    # Mide el 20 % de las transacciones (usa 1.0 mientras pruebas).
    traces_sample_rate=0.2,
)`,
  };
}

export function aiSnippet(platform: Platform | string | null | undefined, dsn: string): Snippet {
  const { family, exact } = sdkFamily(platform);
  if (family === "node" || family === "browser")
    return {
      lang: "javascript",
      note: family === "browser" ? "Las llamadas a modelos suelen salir del servidor: instala el SDK de Node donde vive tu agente." : undefined,
      code: `const Sentry = require("@sentry/node");

Sentry.init({
  dsn: "${dsn}",
  tracesSampleRate: 1.0,
  // Mide llamadas, tokens y herramientas del SDK de Anthropic.
  integrations: [Sentry.anthropicAIIntegration()],
});`,
    };
  return {
    lang: "python",
    note: exact ? undefined : FALLBACK_NOTE,
    code: `import sentry_sdk
from sentry_sdk.integrations.anthropic import AnthropicIntegration

sentry_sdk.init(
    dsn="${dsn}",
    traces_sample_rate=1.0,
    # Mide llamadas, tokens y herramientas. Con send_default_pii=True el SDK envía también prompts y
    # respuestas, y Warden los muestra en cada paso (pasan antes por las reglas de privacidad del proyecto).
    send_default_pii=True,
    integrations=[AnthropicIntegration()],
)`,
  };
}

export function profilingSnippet(platform: Platform | string | null | undefined, dsn: string): Snippet {
  const { family, exact } = sdkFamily(platform);
  if (family === "node" || family === "browser")
    return {
      lang: "javascript",
      note: family === "browser" ? "El profiling corre en el servidor: instala el SDK de Node (@sentry/profiling-node) en tu backend." : undefined,
      code: `const Sentry = require("@sentry/node");
const { nodeProfilingIntegration } = require("@sentry/profiling-node");

Sentry.init({
  dsn: "${dsn}",
  integrations: [nodeProfilingIntegration()],
  tracesSampleRate: 1.0,
  // Perfilado continuo: perfila mientras haya spans activos.
  profileSessionSampleRate: 1.0,
  profileLifecycle: "trace",
});`,
    };
  return {
    lang: "python",
    note: exact ? undefined : FALLBACK_NOTE,
    code: `import sentry_sdk

sentry_sdk.init(
    dsn="${dsn}",
    traces_sample_rate=1.0,
    # Perfilado continuo (recomendado, sentry-sdk 2.24+): perfila mientras haya spans activos.
    profile_session_sample_rate=1.0,
    profile_lifecycle="trace",
)`,
  };
}
