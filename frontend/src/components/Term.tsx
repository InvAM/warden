import type { ReactNode } from "react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "./ui/tooltip";
import { Icon } from "./Icon";

/** Plain-Spanish explanations for the technical words Warden shows to non-developers. */
export const GLOSSARY = {
  p50: "Mediana: la mitad de las peticiones tardó menos que esto.",
  p75: "El 75 % de las peticiones tardó menos que esto.",
  p95: "El 95 % de las peticiones tardó menos que esto. Muestra los casos lentos sin contar los extremos raros.",
  "5xx": "Errores del servidor (códigos HTTP 500 a 599): la petición falló por un problema de la app o del servidor, no del usuario.",
  dsn: "Dirección con clave que tu app usa para enviar errores y datos a este proyecto. No da acceso para leer nada.",
  release: "Versión publicada de tu app (por ejemplo «tienda@2.4.1»). Sirve para saber en qué versión apareció o se corrigió un error.",
  apdex: "Índice de satisfacción de 0 a 1: qué parte de las peticiones fue rápida para el usuario. 1 es perfecto.",
  throughput: "Cuántas peticiones u operaciones atendió la app por minuto.",
  "por minuto": "Cuántas peticiones u operaciones atendió la app por minuto (en inglés, throughput).",
  tpm: "Transacciones por minuto: cuántas peticiones u operaciones atendió la app cada minuto.",
  tokens: "Unidades de texto que cobra el proveedor de IA. Más tokens, más costo.",
  logql: "Lenguaje de consulta de logs (el de Grafana Loki): {etiqueta=\"valor\"} elige las líneas y |= \"texto\" las filtra.",
  sdk: "Librería que instalas en tu app para que envíe errores, logs y tiempos a Warden. Warden usa los SDK oficiales de Sentry.",
  otlp: "OpenTelemetry: estándar abierto para enviar logs, métricas y trazas. Warden lo acepta además del SDK de Sentry.",
  cron: "Tarea programada que corre sola cada cierto tiempo (por ejemplo, un respaldo cada noche).",
  uptime: "Disponibilidad: Warden visita tu sitio cada cierto tiempo y avisa si no responde o responde con error.",
  replay: "Grabación de lo que el usuario vio y tocó en la página (sin textos ni datos sensibles), para entender un error.",
  profiling: "Muestreo del código en ejecución: dice en qué funciones se va el tiempo.",
  flamegraph: "Gráfico de llamas: cada barra es una función; mientras más ancha, más tiempo consumió.",
  pii: "Datos personales (correos, teléfonos, documentos, tarjetas, IPs). Warden los oculta o borra antes de guardarlos.",
  sso: "Inicio de sesión único: entrar con la cuenta de la empresa (Google, SAML) en lugar de una contraseña propia.",
  debugfiles: "Archivos (source maps, símbolos) que traducen el código compilado o minificado a tu código original en los stack traces.",
  ttfb: "Tiempo hasta el primer byte: cuánto tarda el servidor en empezar a responder.",
  paso: "Cada tarea medida dentro de una operación: una consulta a la base de datos, una llamada a otro servicio, una llamada a un modelo de IA… En el SDK y la documentación técnica se llama «span».",
  traza: "El recorrido completo de una petición: todos sus pasos, en orden y con cuánto tardó cada uno. En inglés, «trace».",
} as const;

export type GlossaryKey = keyof typeof GLOSSARY;

/**
 * A technical term with its explanation on hover / focus. Keyboard reachable (it is a button), and the
 * explanation is also exposed to screen readers through the tooltip.
 */
export function Term({ k, children, tip }: { k?: GlossaryKey; tip?: ReactNode; children: ReactNode }) {
  const text = tip ?? (k ? GLOSSARY[k] : null);
  if (!text) return <>{children}</>;
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            className="cursor-help rounded-sm border-0 bg-transparent p-0 font-[inherit] text-[inherit] underline decoration-dotted decoration-from-font underline-offset-[3px] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
          >
            {children}
          </button>
        </TooltipTrigger>
        <TooltipContent>{text}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

/** Just the "?" next to a control that already has its own button (e.g. a sortable column header). */
export function TermIcon({ k, label }: { k: GlossaryKey; label?: string }) {
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            aria-label={`Qué es ${label ?? k}`}
            className="inline-grid size-5 shrink-0 cursor-help place-items-center rounded-full border-0 bg-transparent p-0 text-faint hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
          >
            <Icon name="help" size={13} />
          </button>
        </TooltipTrigger>
        <TooltipContent>{GLOSSARY[k]}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
