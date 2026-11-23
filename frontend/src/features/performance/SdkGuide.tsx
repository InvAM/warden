import type { ReactNode } from "react";
import { EmptyState } from "../../components/ui";
import type { IconName } from "../../components/Icon";
import { dsnOrPlaceholder, useProject } from "../../session";
import { platformInfo } from "../../lib/platforms";
import type { Snippet } from "./snippets";

/**
 * G1 / A5: the "nothing here yet" moment of a feature page. Steps 1-2-3, the snippet with the project's real DSN and
 * a link to Ajustes → Instalación. The beam sweeps while we wait for the first data.
 */
export function SdkGuide({
  icon,
  title,
  intro,
  snippet,
  steps,
  action,
  docsHref,
}: {
  icon: IconName;
  title: string;
  intro: ReactNode;
  snippet: (platform: string, dsn: string) => Snippet;
  /** Steps after "install the SDK with this snippet". The first step is added for you. */
  steps: ReactNode[];
  action?: ReactNode;
  docsHref?: string;
}) {
  const { project } = useProject();
  const sn = snippet(project.platform, dsnOrPlaceholder(project.dsn));
  const platform = platformInfo(project.platform).label;
  return (
    <EmptyState
      icon={icon}
      title={title}
      beam
      className="perf-guide"
      setupLink
      docsHref={docsHref}
      action={action}
      snippet={{ code: sn.code, lang: sn.lang }}
      steps={[
        <>
          <strong>Configura el SDK</strong> de {platform} con el fragmento de abajo
          {project.dsn ? ", que ya lleva el DSN de este proyecto." : ". Reemplaza el DSN por el de Configuración del proyecto → Claves y DSN."}
          {sn.note && <span className="perf-guide-note">{sn.note}</span>}
        </>,
        ...steps,
      ]}
    >
      {intro}
    </EmptyState>
  );
}
