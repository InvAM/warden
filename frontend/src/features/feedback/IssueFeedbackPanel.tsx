import { Link } from "react-router-dom";
import type { IssuePanelProps } from "../../features";
import { RelTime } from "../../components/ui";
import { useAsync } from "../../lib/hooks";
import { feedbackApi } from "./api";
import "./feedback.css";
import { buttonVariants } from "../../components/ui/button";

const SHOWN = 4;

/** Issue sidebar card with the user feedback attached to this issue's events. */
export function IssueFeedbackPanel({ org, project, issue }: IssuePanelProps) {
  const state = useAsync(
    () => feedbackApi.list(org.slug, project.slug, { issue: issue.id, status: "all", limit: SHOWN }),
    [org.slug, project.slug, issue.id],
  );
  const data = state.data;
  const href = `/${org.slug}/${project.slug}/feedback?status=all&issue=${issue.id}`;
  return (
    <section className="side-card" aria-labelledby="fb-panel-title">
      <div className="side-card-head">
        <h2 id="fb-panel-title">
          Feedback de usuarios{data && data.total > 0 ? <span className="tab-count">{data.total}</span> : null}
        </h2>
        {data && data.total > 0 && (
          <Link to={href} className={buttonVariants({ variant: "ghost", size: "sm" })}>
            Ver todo
          </Link>
        )}
      </div>
      {state.error && <p className="muted small">No se pudo cargar el feedback.</p>}
      {!data && !state.error && <p className="muted small">Cargando…</p>}
      {data && data.total === 0 && (
        <p className="muted small">Ningún usuario dejó comentarios sobre este error todavía.</p>
      )}
      {data && data.results.length > 0 && (
        <ul className="fb-mini-list">
          {data.results.map((fb) => (
            <li key={fb.id} className="fb-mini">
              <div className="fb-mini-head">
                <strong>{fb.name || fb.email || "Anónimo"}</strong>
                <RelTime value={fb.createdAt} className="muted small" />
              </div>
              <p className="fb-mini-message">{fb.message}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
