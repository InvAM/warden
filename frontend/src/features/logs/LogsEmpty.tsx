// N1: the Logs page before the project ever received a line: a guided start with the project's real DSN,
// instead of "no lines in this range".
import { Link } from "react-router-dom";
import { EmptyState } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Button, buttonVariants } from "../../components/ui/button";
import { platformInfo } from "../../lib/platforms";
import type { LogSettings } from "./api";
import { SNIPPETS, snippet, snippetFor } from "./snippets";

export function LogsGettingStarted({
  projectName,
  platform,
  dsn,
  settings,
  base,
  onLive,
}: {
  projectName: string;
  platform: string;
  dsn: string | null;
  settings: LogSettings;
  base: string;
  onLive: () => void;
}) {
  const kind = snippetFor(platform);
  const code = snippet(kind, settings, dsn);
  const label = SNIPPETS.find((s) => s.id === kind)?.label ?? kind;
  const sdk = kind !== "otlp";
  return (
    <EmptyState
      icon="logs"
      beam
      title={`Aún no llegan logs a ${projectName}`}
      steps={[
        <>
          <strong>Desde tu app ({sdk ? platformInfo(platform).label : label}).</strong> Pega el código de abajo donde inicializas la app
          {sdk ? "; ya lleva el DSN de este proyecto." : "; ya lleva la clave de este proyecto."}
          {code.note && <span className="muted"> {code.note}</span>}
        </>,
        <>
          <strong>Desde tus servidores.</strong> Para nginx, systemd o archivos de log, instala el agente de Warden:{" "}
          <Link className="link" to={`${base}/logs/settings#agente`}>
            Enviar logs y uso → Desde tus servidores
          </Link>
          .
        </>,
        <>
          <strong>Míralos llegar.</strong> Activa <em>Ver en vivo</em> y las líneas aparecerán aquí en cuanto lleguen, sin recargar.
        </>,
      ]}
      snippet={{ code: code.code, lang: code.lang }}
      action={
        <div className="flex flex-wrap gap-2">
          <Button type="button" size="sm" onClick={onLive}>
            <span className="logs-live-dot" aria-hidden="true" /> Ver en vivo
          </Button>
          <Link className={buttonVariants({ variant: "outline", size: "sm" })} to={`${base}/logs/settings`}>
            <Icon name="settings" size={14} /> Más formas de enviar logs
          </Link>
        </div>
      }
    >
      <p>Todo lo que escriban tus apps y servidores se verá aquí, con búsqueda por texto, nivel y etiqueta.</p>
    </EmptyState>
  );
}
