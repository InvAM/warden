// SDK snippet for session replays, with the project's DSN already in place (G1).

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
    default:
      return "@sentry/browser";
  }
}

export function replaySnippet(platform: string | null | undefined, dsn: string): string {
  return `import * as Sentry from "${browserPackage(platform)}";

Sentry.init({
  dsn: "${dsn}",
  integrations: [
    Sentry.replayIntegration({
      // Valores por defecto: no los desactives.
      maskAllText: true,
      maskAllInputs: true,
      blockAllMedia: true,
    }),
  ],
  // Graba el 10 % de las sesiones y todas las sesiones con un error.
  replaysSessionSampleRate: 0.1,
  replaysOnErrorSampleRate: 1.0,
});`;
}
