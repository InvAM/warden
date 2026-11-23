// N2: guided empty state of Servidores (and of a project's "Servidor" tab): the real one-line agent download,
// then the per-project config generator of "Enviar logs y uso", then wait for the first data point.
import { useEffect, useId, useState } from "react";
import { Link } from "react-router-dom";
import { EmptyState } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { buttonVariants } from "../../components/ui/button";
import { NativeSelect } from "../../components/ui/native-select";
import { useOrg } from "../../session";
import { useAsync } from "../../lib/hooks";
import { logsApi } from "../logs/api";
import { agentCommands, defaultAgentForm } from "../logs/agentConfig";

export function AgentGuide({ project, title }: { project?: { slug: string; name: string }; title: string }) {
  const { org, projects } = useOrg();
  const list = projects.data ?? [];
  const [picked, setPicked] = useState<string>(project?.slug ?? "");
  useEffect(() => {
    if (!picked && list[0]) setPicked(list[0].slug);
  }, [picked, list]);
  const slug = project?.slug ?? picked;
  const pickId = useId();
  // The agent's download URL comes from the server settings (WARDEN_PUBLIC_URL); any project gives the same one.
  const settings = useAsync(() => (slug ? logsApi.settings(org.slug, slug) : Promise.resolve(null)), [org.slug, slug]);
  const s = settings.data;
  const agentBase = s ? (s.agentUrl ?? `${s.wardenUrl ?? s.lokiPushUrl.replace(/\/loki\/api\/v1\/push$/, "")}/agent/`) : null;
  const download = agentBase ? agentCommands(defaultAgentForm(slug), [], agentBase).download : null;
  const configHref = slug ? `/${org.slug}/${slug}/logs/settings#agente` : null;
  const chosenName = project?.name ?? list.find((p) => p.slug === slug)?.name ?? slug;

  if (!project && projects.data && list.length === 0) {
    return (
      <EmptyState
        icon="server"
        title={title}
        action={
          <Link className={buttonVariants({ size: "sm" })} to={`/${org.slug}/projects/new`}>
            <Icon name="plus" size={14} /> Crear un proyecto
          </Link>
        }
      >
        <p>El agente de Warden envía las métricas en nombre de un proyecto. Crea el primero y vuelve aquí para instalarlo.</p>
      </EmptyState>
    );
  }

  return (
    <EmptyState
      icon="server"
      beam
      title={title}
      steps={[
        <>
          <strong>Descarga el agente en el servidor.</strong> Un solo archivo de Python, sin dependencias. Copia el comando de abajo y pégalo
          en una terminal del servidor.
        </>,
        <>
          <strong>Genera su configuración</strong>{" "}
          {project ? (
            <>para {project.name}</>
          ) : (
            <>
              para el proyecto que corre ahí:{" "}
              <label htmlFor={pickId} className="sr-only">
                Proyecto
              </label>
              <NativeSelect id={pickId} size="sm" className="srv-guide-pick" value={picked} onChange={(e) => setPicked(e.target.value)}>
                {list.map((p) => (
                  <option key={p.slug} value={p.slug}>
                    {p.name}
                  </option>
                ))}
              </NativeSelect>
            </>
          )}
          . Elige qué logs y métricas enviar y copia los comandos que quedan listos con su clave.
          {configHref && (
            <div className="srv-guide-link">
              <Link className={buttonVariants({ variant: "outline", size: "sm" })} to={configHref}>
                <Icon name="terminal" size={14} /> Configurar el agente de {chosenName}
              </Link>
            </div>
          )}
        </>,
        <>
          <strong>Arranca el servicio.</strong> El servidor aparece aquí con su primer dato (el agente envía cada 15 segundos). Esta página se
          actualiza sola.
        </>,
      ]}
      snippet={download ? { code: download, lang: "bash" } : undefined}
    >
      <p>Mide CPU, memoria, disco y red del servidor, y cuánto usa cada proyecto: sus servicios, peticiones por minuto y carpetas.</p>
    </EmptyState>
  );
}
