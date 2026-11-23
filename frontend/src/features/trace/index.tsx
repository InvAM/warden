import type { EventSectionProps, Feature } from "../../features";
import { Section } from "../../components/event/EventSections";
import { TrazabilidadPage } from "./TrazabilidadPage";
import { Suggestions } from "./Suggestions";
import type { Suggestion } from "./api";

/** "Mejoras sugeridas" on the issue page (the same rules shown inside Trazabilidad). */
function SuggestionsSection({ org, project, event }: EventSectionProps) {
  const items = (event as typeof event & { suggestions?: Suggestion[] }).suggestions ?? [];
  return (
    <Section id="mejoras" title="Mejoras sugeridas" icon="sparkles">
      <Suggestions org={org.slug} project={project.slug} eventId={event.eventId} items={items} />
    </Section>
  );
}

/** Trazabilidad (everything that ran, in one page) and code-quality suggestions for errors. */
export const traceFeature: Feature = {
  name: "trace",
  projectRoutes: [{ path: "trazabilidad", element: <TrazabilidadPage /> }],
  projectNav: [
    {
      path: "trazabilidad",
      label: "Trazabilidad",
      order: 10,
      group: "monitor",
      icon: "layers",
      description: "Todo lo que corrió: procesos, agentes de IA (uso de modelos, tokens, opiniones) y errores, con su recorrido completo en una sola página.",
    },
  ],
  eventSections: [(props) => <SuggestionsSection {...props} />],
};
