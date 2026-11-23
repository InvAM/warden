import type { Platform } from "../api";

export interface SetupStep {
  title: string;
  description?: string;
  /** Language label shown on the code block (also file name when relevant). */
  lang: string;
  code: string;
}

export interface SetupGuide {
  sdk: string;
  docs: string;
  steps: SetupStep[];
}

const PLACEHOLDER = "https://<clave>@warden.patternqa.com/<id>";

/** Builds the legacy store endpoint + key out of a DSN, for curl tests. */
export function parseDsn(dsn: string): { key: string; storeUrl: string; envelopeUrl: string } | null {
  try {
    const url = new URL(dsn);
    const parts = url.pathname.split("/").filter(Boolean);
    const projectId = parts.pop();
    if (!projectId || !url.username) return null;
    const prefix = parts.length ? `/${parts.join("/")}` : "";
    const base = `${url.protocol}//${url.host}${prefix}/api/${projectId}`;
    return { key: url.username, storeUrl: `${base}/store/`, envelopeUrl: `${base}/envelope/` };
  } catch {
    return null;
  }
}

export function curlTest(dsn: string): string {
  const p = parseDsn(dsn);
  if (!p) return "# Necesitas un DSN válido";
  return [
    `curl -X POST '${p.storeUrl}' \\`,
    `  -H 'Content-Type: application/json' \\`,
    `  -H 'X-Sentry-Auth: Sentry sentry_version=7, sentry_key=${p.key}, sentry_client=curl/1.0' \\`,
    `  -d '{"message": "Hola desde Warden", "level": "info", "platform": "other"}'`,
  ].join("\n");
}

const npm = (pkg: string) => `npm install --save ${pkg}`;

function js(pkg: string, dsn: string, extra = ""): string {
  return `import * as Sentry from "${pkg}";

Sentry.init({
  dsn: "${dsn}",
  environment: "production",
  release: "mi-app@1.0.0",${extra}
});`;
}

const jsVerify = (fn = "Sentry.captureException") => `${fn}(new Error("Prueba de Warden"));`;

export function setupGuide(platform: Platform | string, dsnOrNull: string | null): SetupGuide {
  const dsn = dsnOrNull || PLACEHOLDER;
  switch (platform) {
    case "javascript":
      return {
        sdk: "@sentry/browser",
        docs: "https://docs.sentry.io/platforms/javascript/",
        steps: [
          { title: "Instala el SDK", lang: "bash", code: npm("@sentry/browser") },
          { title: "Inicialízalo lo antes posible al cargar tu app", lang: "js", code: js("@sentry/browser", dsn) },
          { title: "Envía un error de prueba", lang: "js", code: jsVerify() },
        ],
      };
    case "react":
      return {
        sdk: "@sentry/react",
        docs: "https://docs.sentry.io/platforms/javascript/guides/react/",
        steps: [
          { title: "Instala el SDK", lang: "bash", code: npm("@sentry/react") },
          {
            title: "Inicialízalo en tu punto de entrada",
            description: "Hazlo antes de renderizar la app, por ejemplo en main.tsx.",
            lang: "main.tsx",
            code: `import * as Sentry from "@sentry/react";
import { createRoot } from "react-dom/client";
import App from "./App";

Sentry.init({
  dsn: "${dsn}",
  environment: "production",
  release: "mi-app@1.0.0",
});

createRoot(document.getElementById("root")!).render(
  <Sentry.ErrorBoundary fallback={<p>Algo salió mal.</p>}>
    <App />
  </Sentry.ErrorBoundary>,
);`,
          },
          { title: "Envía un error de prueba", lang: "tsx", code: `<button onClick={() => { throw new Error("Prueba de Warden"); }}>\n  Romper la app\n</button>` },
        ],
      };
    case "nextjs":
      return {
        sdk: "@sentry/nextjs",
        docs: "https://docs.sentry.io/platforms/javascript/guides/nextjs/",
        steps: [
          { title: "Instala el SDK", lang: "bash", code: npm("@sentry/nextjs") },
          {
            title: "Inicializa el cliente",
            lang: "instrumentation-client.ts",
            code: `import * as Sentry from "@sentry/nextjs";

Sentry.init({
  dsn: "${dsn}",
  environment: process.env.NODE_ENV,
});

export const onRouterTransitionStart = Sentry.captureRouterTransitionStart;`,
          },
          {
            title: "Inicializa el servidor",
            lang: "instrumentation.ts",
            code: `import * as Sentry from "@sentry/nextjs";

export async function register() {
  if (process.env.NEXT_RUNTIME === "nodejs" || process.env.NEXT_RUNTIME === "edge") {
    Sentry.init({ dsn: "${dsn}", environment: process.env.NODE_ENV });
  }
}

export const onRequestError = Sentry.captureRequestError;`,
          },
        ],
      };
    case "vue":
      return {
        sdk: "@sentry/vue",
        docs: "https://docs.sentry.io/platforms/javascript/guides/vue/",
        steps: [
          { title: "Instala el SDK", lang: "bash", code: npm("@sentry/vue") },
          {
            title: "Inicialízalo junto con tu app",
            lang: "main.ts",
            code: `import { createApp } from "vue";
import * as Sentry from "@sentry/vue";
import App from "./App.vue";

const app = createApp(App);

Sentry.init({
  app,
  dsn: "${dsn}",
  environment: "production",
});

app.mount("#app");`,
          },
          { title: "Envía un error de prueba", lang: "js", code: jsVerify() },
        ],
      };
    case "angular":
      return {
        sdk: "@sentry/angular",
        docs: "https://docs.sentry.io/platforms/javascript/guides/angular/",
        steps: [
          { title: "Instala el SDK", lang: "bash", code: npm("@sentry/angular") },
          {
            title: "Inicialízalo antes de arrancar la app",
            lang: "main.ts",
            code: `import { bootstrapApplication } from "@angular/platform-browser";
import * as Sentry from "@sentry/angular";
import { AppComponent } from "./app/app.component";
import { appConfig } from "./app/app.config";

Sentry.init({
  dsn: "${dsn}",
  environment: "production",
});

bootstrapApplication(AppComponent, appConfig);`,
          },
          {
            title: "Registra el manejador de errores",
            lang: "app.config.ts",
            code: `import { ApplicationConfig, ErrorHandler } from "@angular/core";
import * as Sentry from "@sentry/angular";

export const appConfig: ApplicationConfig = {
  providers: [{ provide: ErrorHandler, useValue: Sentry.createErrorHandler() }],
};`,
          },
        ],
      };
    case "node":
    case "express": {
      const steps: SetupStep[] = [
        { title: "Instala el SDK", lang: "bash", code: npm("@sentry/node") },
        {
          title: "Crea instrument.js",
          description: "Este archivo debe cargarse antes que cualquier otro módulo.",
          lang: "instrument.js",
          code: `const Sentry = require("@sentry/node");

Sentry.init({
  dsn: "${dsn}",
  environment: process.env.NODE_ENV || "production",
  release: process.env.APP_VERSION,
});`,
        },
      ];
      if (platform === "express") {
        steps.push({
          title: "Captura los errores de Express",
          lang: "app.js",
          code: `require("./instrument");
const Sentry = require("@sentry/node");
const express = require("express");

const app = express();
// ... tus rutas

Sentry.setupExpressErrorHandler(app);
app.listen(3000);`,
        });
      } else {
        steps.push({
          title: "Cárgalo al iniciar y prueba",
          lang: "bash",
          code: `node --require ./instrument.js app.js`,
        });
      }
      return { sdk: "@sentry/node", docs: "https://docs.sentry.io/platforms/javascript/guides/node/", steps };
    }
    case "python":
    case "django":
    case "flask":
    case "fastapi": {
      const extra = platform === "python" ? "" : `[${platform}]`;
      const where =
        platform === "django"
          ? "settings.py"
          : platform === "flask"
            ? "app.py (antes de crear la app)"
            : platform === "fastapi"
              ? "main.py (antes de crear la app)"
              : "al inicio de tu programa";
      return {
        sdk: "sentry-sdk",
        docs: `https://docs.sentry.io/platforms/python/${platform === "python" ? "" : `integrations/${platform}/`}`,
        steps: [
          { title: "Instala el SDK", lang: "bash", code: `pip install --upgrade "sentry-sdk${extra}"` },
          {
            title: `Inicialízalo en ${where}`,
            description:
              platform === "python" ? undefined : "La integración se activa sola al detectar el framework.",
            lang: "python",
            code: `import sentry_sdk

sentry_sdk.init(
    dsn="${dsn}",
    environment="production",
    release="mi-app@1.0.0",
    send_default_pii=False,
)`,
          },
          { title: "Envía un error de prueba", lang: "python", code: `division_by_zero = 1 / 0` },
        ],
      };
    }
    case "php":
      return {
        sdk: "sentry/sentry",
        docs: "https://docs.sentry.io/platforms/php/",
        steps: [
          { title: "Instala el SDK", lang: "bash", code: `composer require sentry/sentry` },
          {
            title: "Inicialízalo al arrancar",
            lang: "php",
            code: `<?php
\\Sentry\\init([
    'dsn' => '${dsn}',
    'environment' => 'production',
]);`,
          },
          {
            title: "Envía un error de prueba",
            lang: "php",
            code: `try {
    throw new Exception('Prueba de Warden');
} catch (\\Throwable $e) {
    \\Sentry\\captureException($e);
}`,
          },
        ],
      };
    case "laravel":
      return {
        sdk: "sentry/sentry-laravel",
        docs: "https://docs.sentry.io/platforms/php/guides/laravel/",
        steps: [
          { title: "Instala el SDK", lang: "bash", code: `composer require sentry/sentry-laravel` },
          {
            title: "Publica la configuración con tu DSN",
            lang: "bash",
            code: `php artisan sentry:publish --dsn=${dsn}`,
          },
          {
            title: "Reporta las excepciones",
            lang: "bootstrap/app.php",
            code: `use Illuminate\\Foundation\\Configuration\\Exceptions;
use Sentry\\Laravel\\Integration;

return Application::configure(basePath: dirname(__DIR__))
    // ...
    ->withExceptions(function (Exceptions $exceptions) {
        Integration::handles($exceptions);
    })->create();`,
          },
          { title: "Prueba la conexión", lang: "bash", code: `php artisan sentry:test` },
        ],
      };
    case "java":
      return {
        sdk: "io.sentry:sentry",
        docs: "https://docs.sentry.io/platforms/java/",
        steps: [
          { title: "Agrega la dependencia", lang: "build.gradle.kts", code: `implementation("io.sentry:sentry:8.+")` },
          {
            title: "Inicialízalo al arrancar",
            lang: "java",
            code: `import io.sentry.Sentry;

Sentry.init(options -> {
    options.setDsn("${dsn}");
    options.setEnvironment("production");
});`,
          },
          {
            title: "Envía un error de prueba",
            lang: "java",
            code: `try {
    throw new Exception("Prueba de Warden");
} catch (Exception e) {
    Sentry.captureException(e);
}`,
          },
        ],
      };
    case "spring":
      return {
        sdk: "sentry-spring-boot-starter-jakarta",
        docs: "https://docs.sentry.io/platforms/java/guides/spring-boot/",
        steps: [
          {
            title: "Agrega el starter",
            lang: "build.gradle.kts",
            code: `implementation("io.sentry:sentry-spring-boot-starter-jakarta:8.+")`,
          },
          {
            title: "Configura el DSN",
            lang: "application.properties",
            code: `sentry.dsn=${dsn}
sentry.environment=production
sentry.send-default-pii=false`,
          },
        ],
      };
    case "dotnet":
      return {
        sdk: "Sentry",
        docs: "https://docs.sentry.io/platforms/dotnet/",
        steps: [
          { title: "Instala el paquete", lang: "bash", code: `dotnet add package Sentry.AspNetCore` },
          {
            title: "Inicialízalo en Program.cs",
            lang: "csharp",
            code: `var builder = WebApplication.CreateBuilder(args);

builder.WebHost.UseSentry(o =>
{
    o.Dsn = "${dsn}";
    o.Environment = "production";
});`,
          },
          {
            title: "Para apps de consola",
            lang: "csharp",
            code: `using (SentrySdk.Init(o => { o.Dsn = "${dsn}"; }))
{
    // tu aplicación
}`,
          },
        ],
      };
    case "go":
      return {
        sdk: "sentry-go",
        docs: "https://docs.sentry.io/platforms/go/",
        steps: [
          { title: "Instala el SDK", lang: "bash", code: `go get github.com/getsentry/sentry-go` },
          {
            title: "Inicialízalo en main",
            lang: "go",
            code: `import (
    "log"
    "time"

    "github.com/getsentry/sentry-go"
)

func main() {
    err := sentry.Init(sentry.ClientOptions{
        Dsn:         "${dsn}",
        Environment: "production",
    })
    if err != nil {
        log.Fatalf("sentry.Init: %s", err)
    }
    defer sentry.Flush(2 * time.Second)

    sentry.CaptureMessage("Prueba de Warden")
}`,
          },
        ],
      };
    case "ruby":
      return {
        sdk: "sentry-ruby",
        docs: "https://docs.sentry.io/platforms/ruby/",
        steps: [
          { title: "Agrega las gemas", lang: "Gemfile", code: `gem "sentry-ruby"\ngem "sentry-rails" # sólo si usas Rails` },
          {
            title: "Inicialízalo",
            lang: "config/initializers/sentry.rb",
            code: `Sentry.init do |config|
  config.dsn = "${dsn}"
  config.environment = "production"
  config.breadcrumbs_logger = [:active_support_logger, :http_logger]
end`,
          },
          { title: "Envía un error de prueba", lang: "ruby", code: `Sentry.capture_message("Prueba de Warden")` },
        ],
      };
    case "react-native":
      return {
        sdk: "@sentry/react-native",
        docs: "https://docs.sentry.io/platforms/react-native/",
        steps: [
          { title: "Instala el SDK", lang: "bash", code: `npm install --save @sentry/react-native\ncd ios && pod install` },
          {
            title: "Inicialízalo y envuelve tu app",
            lang: "App.tsx",
            code: `import * as Sentry from "@sentry/react-native";

Sentry.init({
  dsn: "${dsn}",
  environment: __DEV__ ? "development" : "production",
});

function App() {
  // ...
}

export default Sentry.wrap(App);`,
          },
        ],
      };
    case "flutter":
      return {
        sdk: "sentry_flutter",
        docs: "https://docs.sentry.io/platforms/dart/guides/flutter/",
        steps: [
          { title: "Agrega el paquete", lang: "bash", code: `flutter pub add sentry_flutter` },
          {
            title: "Inicialízalo en main.dart",
            lang: "dart",
            code: `import 'package:flutter/widgets.dart';
import 'package:sentry_flutter/sentry_flutter.dart';

Future<void> main() async {
  await SentryFlutter.init(
    (options) {
      options.dsn = '${dsn}';
      options.environment = 'production';
    },
    appRunner: () => runApp(const MyApp()),
  );
}`,
          },
        ],
      };
    case "android":
      return {
        sdk: "sentry-android",
        docs: "https://docs.sentry.io/platforms/android/",
        steps: [
          { title: "Agrega la dependencia", lang: "app/build.gradle.kts", code: `implementation("io.sentry:sentry-android:8.+")` },
          {
            title: "Configura el DSN",
            lang: "AndroidManifest.xml",
            code: `<application>
  <meta-data android:name="io.sentry.dsn" android:value="${dsn}" />
  <meta-data android:name="io.sentry.environment" android:value="production" />
</application>`,
          },
          {
            title: "Envía un error de prueba",
            lang: "kotlin",
            code: `import io.sentry.Sentry

Sentry.captureException(RuntimeException("Prueba de Warden"))`,
          },
        ],
      };
    case "apple":
      return {
        sdk: "sentry-cocoa",
        docs: "https://docs.sentry.io/platforms/apple/",
        steps: [
          {
            title: "Agrega el paquete con Swift Package Manager",
            lang: "Package.swift",
            code: `.package(url: "https://github.com/getsentry/sentry-cocoa", from: "8.0.0")`,
          },
          {
            title: "Inicialízalo al arrancar",
            lang: "swift",
            code: `import Sentry

SentrySDK.start { options in
    options.dsn = "${dsn}"
    options.environment = "production"
}`,
          },
          { title: "Envía un error de prueba", lang: "swift", code: `SentrySDK.capture(message: "Prueba de Warden")` },
        ],
      };
    default:
      return {
        sdk: "SDK oficial de Sentry",
        docs: "https://docs.sentry.io/platforms/",
        steps: [
          {
            title: "Usa el SDK oficial de Sentry para tu lenguaje",
            description: "Warden es compatible con el protocolo de Sentry: sólo cambia el DSN.",
            lang: "env",
            code: `SENTRY_DSN=${dsn}`,
          },
          { title: "Prueba la conexión con curl", lang: "bash", code: curlTest(dsn) },
        ],
      };
  }
}
