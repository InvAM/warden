import { Link } from "react-router-dom";
import type { EventSectionProps } from "../../features";
import { Icon } from "../../components/Icon";
import { Section } from "../../components/event/EventSections";
import { useAsync } from "../../lib/hooks";
import { formatDuration, replaysApi } from "./api";
import { buttonVariants } from "../../components/ui/button";

/** The replay id of an error event: `contexts.replay.replay_id` (set by Warden from the SDK's `replayId` tag too). */
export function eventReplayId(event: EventSectionProps["event"]): string | null {
  const ctx = event.contexts?.replay as { replay_id?: unknown } | undefined;
  if (typeof ctx?.replay_id === "string" && ctx.replay_id) return ctx.replay_id;
  const tag = event.tags.find(([k]) => k === "replayId");
  return tag?.[1] || null;
}

/** "Grabación de sesión" section of an error event: links to the replay, positioned at the error. */
export function EventReplaySection(props: EventSectionProps) {
  const replayId = eventReplayId(props.event);
  if (!replayId) return null;
  return <ReplayLink {...props} replayId={replayId} />;
}

function ReplayLink({ org, project, event, replayId }: EventSectionProps & { replayId: string }) {
  const state = useAsync(() => replaysApi.detail(org.slug, project.slug, replayId), [org.slug, project.slug, replayId]);
  const replay = state.data;
  const at = Date.parse(event.timestamp);
  return (
    <Section id="replay" title="Grabación de sesión" icon="monitor">
      {state.loading && !replay && <p className="muted small">Buscando la grabación…</p>}
      {state.error && !replay && (
        <p className="muted small">
          {state.errorStatus === 404
            ? "Este error ocurrió durante una sesión grabada, pero la grabación no está disponible: no se envió, las grabaciones están desactivadas en el proyecto o ya expiró."
            : "No se pudo consultar la grabación."}
        </p>
      )}
      {replay && (
        <div className="rp-event-link">
          <Link className={buttonVariants({ variant: "outline", size: "sm" })} to={`/${org.slug}/${project.slug}/replays/${replay.id}?t=${at}`}>
            <Icon name="eye" size={14} /> Ver grabación
          </Link>
          <span className="muted small">
            {formatDuration(replay.durationMs)} · {replay.errorCount === 1 ? "1 error" : `${replay.errorCount} errores`}
            {Number.isFinite(at) ? ` · el error ocurre en ${formatDuration(at - Date.parse(replay.startedAt))}` : ""}
          </span>
        </div>
      )}
    </Section>
  );
}
