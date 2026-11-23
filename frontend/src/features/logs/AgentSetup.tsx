// "Agente de servidor: logs y métricas" panel of Enviar logs y uso: install steps for the Warden agent
// (agent/README.md) and a generator of its TOML config, pre-filled with the project's id, public key and Warden URL.
import { useMemo, useState, type ReactNode } from "react";
import { CodeBlock, Field } from "../../components/ui";
import type { LogSettings } from "./api";
import { CONFIG_PATH, agentCommands, agentConfigLines, defaultAgentForm, hasSource, type AgentForm } from "./agentConfig";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { CheckboxInput } from "../../components/ui/checkbox";

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <li className="agent-step">
      <span className="agent-step-n" aria-hidden="true">
        {n}
      </span>
      <div className="agent-step-body">
        <h3 className="agent-step-title">{title}</h3>
        {children}
      </div>
    </li>
  );
}

type TextKey = "host" | "env" | "app" | "accessLog" | "errorLog" | "units" | "folderGlob" | "vhost" | "sizePaths" | "database";
type CheckKey = "append" | "nginx" | "journald" | "folder" | "multiline" | "metrics";

export function AgentSetup({ settings: s, projectSlug }: { settings: LogSettings; projectSlug: string }) {
  const wardenUrl = s.wardenUrl ?? s.lokiPushUrl.replace(/\/loki\/api\/v1\/push$/, "");
  const agentBase = s.agentUrl ?? `${wardenUrl}/agent/`;
  const [form, setForm] = useState<AgentForm>(() => defaultAgentForm(projectSlug));
  const set = <K extends keyof AgentForm>(key: K, value: AgentForm[K]) => setForm((f) => ({ ...f, [key]: value }));
  const project = useMemo(
    () => ({ wardenUrl, projectId: s.projectId, publicKey: s.publicKey, name: projectSlug.replace(/[^A-Za-z0-9_.-]/g, "-") }),
    [wardenUrl, s.projectId, s.publicKey, projectSlug],
  );
  const lines = useMemo(() => agentConfigLines(form, project), [form, project]);
  const cmd = agentCommands(form, lines, agentBase);
  const step = (n: number) => (form.append ? n - 2 : n);

  const text = (key: TextKey, label: string, placeholder?: string, hint?: string) => (
    <Field label={label} htmlFor={`agent-${key}`} hint={hint}>
      <Input
        id={`agent-${key}`}
        className="font-mono text-[13px]"
        value={form[key]}
        placeholder={placeholder}
        spellCheck={false}
        autoComplete="off"
        onChange={(e) => set(key, e.target.value)}
      />
    </Field>
  );
  const check = (key: CheckKey, title: string, hint: string) => (
    <label className="check-row" htmlFor={`agent-${key}`}>
      <CheckboxInput id={`agent-${key}`} checked={form[key]} onChange={(e) => set(key, e.target.checked)} />
      <span>
        <span className="check-row-title">{title}</span>
        <span className="check-row-hint">{hint}</span>
      </span>
    </label>
  );

  return (
    <section className="panel logs-panel" aria-labelledby="logs-agent-title" id="agente">
      <h2 id="logs-agent-title" className="panel-title">
        Agente de servidor: logs y métricas
      </h2>
      <p className="muted small agent-intro">
        Un programa pequeño (un archivo de Python, sin dependencias) que lee los logs de nginx, de tus servicios systemd y de las carpetas de
        logs de tus apps, y los envía a este proyecto. También mide el servidor (CPU, memoria, discos, red) y lo que usa este proyecto
        (sus servicios, peticiones por minuto, tamaño de sus carpetas): se ve en <strong>Servidores</strong> y en la pestaña{" "}
        <strong>Servidor</strong> del proyecto. Sigue las rotaciones, retoma donde quedó tras un reinicio y guarda en disco lo que no pudo
        enviar si Warden no responde. {s.agentVersion ? <>Versión {s.agentVersion}. </> : null}
        <a href={`${agentBase}README.md`} target="_blank" rel="noreferrer">
          Guía completa
        </a>
        .
      </p>

      <h3 className="logs-subtitle">1. Qué enviar</h3>
      <div className="agent-form">
        <div className="logs-form-grid">
          {text("host", "Servidor (etiqueta host, opcional)", "qa-ec2")}
          {text("env", "Entorno (etiqueta env)", "qa")}
          {text("app", "App (etiqueta app)", projectSlug)}
        </div>
        <div className="check-group">
          {check(
            "nginx",
            "Logs de nginx del vhost",
            "Access log con método, ruta y status (5xx = error, 4xx = aviso) y error log. Si el vhost no tiene archivos propios, agrega access_log y error_log a su bloque server.",
          )}
          {form.nginx && (
            <div className="logs-form-grid agent-sub">
              {text("accessLog", "Access log")}
              {text("errorLog", "Error log")}
            </div>
          )}
          {check("journald", "Servicios systemd (journald)", "Lo que tus servicios escriben en stdout/stderr (gunicorn, workers…).")}
          {form.journald && <div className="agent-sub">{text("units", "Unidades", "miapp-web.service", "Separadas por coma o espacio.")}</div>}
          {check("folder", "Carpeta de logs de la app", "Archivos que escribe la app, p. ej. /var/www/html/<proyecto>/logs/*.log.")}
          {form.folder && (
            <div className="agent-sub">
              {text("folderGlob", "Archivos (patrón)")}
              {check("multiline", "Unir trazas de Python", "Las líneas de un traceback se envían como un solo registro.")}
              <Field label="Formato de las líneas" htmlFor="agent-parser">
                <NativeSelect id="agent-parser" value={form.parser} onChange={(e) => set("parser", e.target.value as AgentForm["parser"])}>
                  <option value="none">Texto (nivel detectado por ERROR, WARN…)</option>
                  <option value="json">JSON por línea</option>
                  <option value="logfmt">logfmt (clave=valor)</option>
                </NativeSelect>
              </Field>
            </div>
          )}
          {check(
            "metrics",
            "Métricas de rendimiento",
            "CPU, memoria, discos y red del servidor cada 15 s; y de este proyecto: CPU y memoria de sus servicios (las unidades de arriba), peticiones por minuto y errores 5xx del access log, y el tamaño de sus carpetas.",
          )}
          {form.metrics && (
            <div className="logs-form-grid agent-sub">
              {text("vhost", "Nombre del sitio (peticiones)", `${projectSlug}.example.com`, "Opcional: el dominio del vhost.")}
              {text("sizePaths", "Carpetas a medir", "", "Separadas por coma; vacío = ninguna.")}
              {text("database", "Base PostgreSQL (opcional)", "", "Necesita psql y un usuario de lectura; ver guía.")}
            </div>
          )}
          {check("append", "El servidor ya tiene el agente", "Agrega este proyecto a la configuración existente en vez de crearla.")}
        </div>
      </div>
      {!s.publicKey && <p className="form-error">El proyecto no tiene claves activas: crea una en la configuración del proyecto.</p>}
      {!hasSource(form) && <p className="form-error">Elige al menos una fuente.</p>}

      <h3 className="logs-subtitle">2. Instalar (comandos de una línea, en el servidor)</h3>
      <ol className="agent-steps">
        {!form.append && (
          <>
            <Step n={1} title="Descargar el agente desde Warden">
              <CodeBlock code={cmd.download} lang="bash" />
            </Step>
            <Step n={2} title="Crear su usuario (lee /var/log/nginx, el journal y los logs de las apps)">
              <CodeBlock code={cmd.user} lang="bash" />
            </Step>
          </>
        )}
        <Step n={step(3)} title={form.append ? "Agregar el proyecto a la configuración" : "Escribir la configuración (contiene la clave: queda con chmod 600)"}>
          <CodeBlock code={cmd.writeConfig} lang="bash" />
          <details className="agent-toml">
            <summary className="small">Ver {CONFIG_PATH}</summary>
            <CodeBlock code={lines.join("\n") + "\n"} lang="toml" />
          </details>
        </Step>
        <Step n={step(4)} title="Verificar configuración, clave y permisos">
          <CodeBlock code={cmd.check} lang="bash" />
          <p className="muted small">Debe terminar con «Todo listo.». Un AVISO indica, por ejemplo, un archivo que aún no existe o sin permiso de lectura.</p>
        </Step>
        <Step n={step(5)} title={form.append ? "Reiniciar el servicio" : "Instalar y arrancar el servicio"}>
          <CodeBlock code={cmd.service} lang="bash" />
          <p className="muted small">
            Su actividad: <code>journalctl -u warden-agent -f</code>. Para actualizarlo repite el paso de descarga y reinicia el servicio.
          </p>
        </Step>
      </ol>
    </section>
  );
}
