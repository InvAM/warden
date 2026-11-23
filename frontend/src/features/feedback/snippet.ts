// G1: the feedback widget, with the project's DSN already in place and the labels in Spanish.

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

export function feedbackSnippet(platform: string | null | undefined, dsn: string): string {
  return `import * as Sentry from "${browserPackage(platform)}";

Sentry.init({
  dsn: "${dsn}",
  integrations: [
    Sentry.feedbackIntegration({
      colorScheme: "system",
      triggerLabel: "Reportar un problema",
      formTitle: "Reportar un problema",
      messagePlaceholder: "¿Qué pasó? ¿Qué esperabas que pasara?",
      submitButtonLabel: "Enviar",
    }),
  ],
});`;
}
