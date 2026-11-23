import { useEffect, useState } from "react";
import { errorMessage } from "../../api";
import type { IssuePanelProps } from "../../features";
import { useToast } from "../../components/feedback";
import { Icon } from "../../components/Icon";
import { Spinner } from "../../components/ui";
import { displayName, wfApi, type IssueUpdate, type WorkflowIssueDetail } from "./api";
import { AssigneePicker, UserAvatar } from "./Assignee";
import { WfIcon } from "./icons";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/cn";

/** "Asignado a", favorite and subscription toggles in the issue header (registered as an issue action). */
export function WorkflowHeaderActions({ org, project, issue: base, reload }: IssuePanelProps) {
  const issue = base as WorkflowIssueDetail;
  const toast = useToast();
  const [busy, setBusy] = useState<keyof IssueUpdate | null>(null);
  const [local, setLocal] = useState<Partial<WorkflowIssueDetail>>({});
  useEffect(() => setLocal({}), [base]);
  const view = { ...issue, ...local };

  const update = async (body: IssueUpdate, done: string) => {
    const field = Object.keys(body)[0] as keyof IssueUpdate;
    setBusy(field);
    try {
      const updated = await wfApi.updateIssue(org.slug, project.slug, issue.id, body);
      setLocal({ assignedTo: updated.assignedTo, isBookmarked: updated.isBookmarked, isSubscribed: updated.isSubscribed });
      toast.success(done);
      reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const assignee = view.assignedTo ?? null;
  return (
    <div className="wf-header-actions">
      <AssigneePicker
        org={org.slug}
        current={assignee}
        label="Asignar issue"
        onPick={(user) =>
          update({ assignedTo: user ? user.id : null }, user ? `Asignado a ${displayName(user)}` : "Asignación quitada")
        }
        trigger={(p) => (
          <Button
            type="button"
            variant="outline"
            className={cn("wf-assign-btn", assignee && "is-assigned")}
            title={assignee ? `Asignado a ${assignee.email}` : "Asignar este issue"}
            {...p}
          >
            {busy === "assignedTo" ? (
              <Spinner size={14} />
            ) : assignee ? (
              <UserAvatar user={assignee} size={20} />
            ) : (
              <WfIcon name="userPlus" size={16} />
            )}
            <span className="wf-assign-text">
              <span className="wf-assign-k">Asignado a</span>
              <span className="wf-assign-v">{assignee ? displayName(assignee) : "Nadie"}</span>
            </span>
            <Icon name="chevronDown" size={14} />
          </Button>
        )}
      />
      <Button
        type="button"
        variant="outline"
        size="icon"
        className={cn("wf-toggle", view.isBookmarked && "is-on")}
        aria-pressed={!!view.isBookmarked}
        aria-label={view.isBookmarked ? "Quitar de favoritos" : "Marcar como favorito"}
        title={view.isBookmarked ? "Quitar de favoritos" : "Marcar como favorito"}
        disabled={busy === "isBookmarked"}
        onClick={() =>
          update({ isBookmarked: !view.isBookmarked }, view.isBookmarked ? "Quitado de favoritos" : "Añadido a favoritos")
        }
      >
        <WfIcon name="star" size={17} filled={!!view.isBookmarked} />
      </Button>
      <Button
        type="button"
        variant="outline"
        size="icon"
        className={cn("wf-toggle", view.isSubscribed && "is-on")}
        aria-pressed={!!view.isSubscribed}
        aria-label={view.isSubscribed ? "Dejar de seguir" : "Seguir (recibir correos)"}
        title={
          view.isSubscribed
            ? "Suscrito: recibes correos de regresiones y comentarios. Clic para dejar de seguir."
            : "Seguir: recibe correos de regresiones y comentarios"
        }
        disabled={busy === "isSubscribed"}
        onClick={() =>
          update(
            { isSubscribed: !view.isSubscribed },
            view.isSubscribed ? "Ya no recibirás correos de este issue" : "Recibirás correos de este issue",
          )
        }
      >
        {view.isSubscribed ? <Icon name="bell" size={17} /> : <WfIcon name="bellOff" size={17} />}
      </Button>
    </div>
  );
}
