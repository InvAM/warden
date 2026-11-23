import type { IssueSummary } from "../../api";
import { Icon } from "../../components/Icon";
import type { WorkflowIssue } from "./api";
import { AssigneeChip } from "./Assignee";
import { WfIcon } from "./icons";

/** Favorite star + comment count, shown in the meta line of an issue row. */
export function IssueRowBadges({ issue }: { issue: IssueSummary }) {
  const w = issue as WorkflowIssue;
  return (
    <>
      {w.isBookmarked && (
        <span className="wf-row-badge wf-row-star" title="En tus favoritos">
          <WfIcon name="star" size={13} filled />
          <span className="sr-only">Favorito</span>
        </span>
      )}
      {!!w.numComments && (
        <span className="wf-row-badge" title={`${w.numComments} ${w.numComments === 1 ? "comentario" : "comentarios"}`}>
          <Icon name="message" size={13} /> {w.numComments}
        </span>
      )}
    </>
  );
}

/** "Asignado" column of an issue row. */
export function IssueRowAssignee({ issue }: { issue: IssueSummary }) {
  return (
    <div className="col-assignee">
      <AssigneeChip user={(issue as WorkflowIssue).assignedTo} />
    </div>
  );
}
