import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { errorMessage, type IssueSummary } from "../../api";
import { useToast } from "../../components/feedback";
import { Icon } from "../../components/Icon";
import { LevelBadge, Spinner } from "../../components/ui";
import { formatCount } from "../../lib/format";
import { displayName, wfApi, type WorkflowIssue } from "./api";
import { AssigneeChip, AssigneePicker } from "./Assignee";
import { WfIcon } from "./icons";
import { Button } from "../../components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "../../components/ui/dropdown-menu";

interface Props {
  org: string;
  project: string;
  /** Selected issues (rows of the current page). */
  issues: IssueSummary[];
  disabled?: boolean;
  onDone: () => void;
}

/** Extra buttons for the issues list bulk bar: assign, favorite, merge. */
export function WorkflowBulkActions({ org, project, issues, disabled, onDone }: Props) {
  const toast = useToast();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [merging, setMerging] = useState(false);
  const ids = issues.map((i) => i.id);
  const n = ids.length;
  const allBookmarked = n > 0 && issues.every((i) => (i as WorkflowIssue).isBookmarked);

  const run = async (fn: () => Promise<unknown>, message: string) => {
    setBusy(true);
    try {
      await fn();
      toast.success(message);
      onDone();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <AssigneePicker
        org={org}
        current={null}
        align="start"
        label="Asignar issues seleccionados"
        onPick={(user) =>
          run(
            () => wfApi.bulkUpdate(org, project, ids, { assignedTo: user ? user.id : null }),
            user ? `${n === 1 ? "1 issue asignado" : `${n} issues asignados`} a ${displayName(user)}` : "Asignación quitada",
          )
        }
        trigger={(p) => (
          <Button type="button" variant="outline" size="sm" disabled={disabled || busy} {...p}>
            <WfIcon name="userPlus" size={14} /> Asignar
          </Button>
        )}
      />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button type="button" variant="ghost" size="icon-sm" disabled={disabled || busy} aria-label="Más acciones" title="Más acciones">
            <Icon name="more" size={16} />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" side="top">
          <DropdownMenuItem
            onSelect={() =>
              run(
                () => wfApi.bulkUpdate(org, project, ids, { isBookmarked: !allBookmarked }),
                allBookmarked ? "Quitados de favoritos" : "Añadidos a favoritos",
              )
            }
          >
            <WfIcon name="star" size={14} filled={allBookmarked} /> {allBookmarked ? "Quitar de favoritos" : "Añadir a favoritos"}
          </DropdownMenuItem>
          <DropdownMenuItem disabled={n < 2} onSelect={() => setMerging(true)}>
            <WfIcon name="merge" size={14} /> {n < 2 ? "Fusionar (elige 2 o más)" : `Fusionar ${n} issues`}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      {busy && <Spinner size={14} />}
      {merging && (
        <MergeDialog
          issues={issues}
          onCancel={() => setMerging(false)}
          onConfirm={async (primaryId) => {
            try {
              const res = await wfApi.merge(org, project, ids, primaryId);
              toast.success(`${res.merged === 1 ? "1 issue fusionado" : `${res.merged} issues fusionados`} en ${res.shortId}`);
              setMerging(false);
              onDone();
              navigate(`/${org}/${project}/issues/${res.primaryId}`);
            } catch (err) {
              toast.error(errorMessage(err));
            }
          }}
        />
      )}
    </>
  );
}

function MergeDialog({
  issues,
  onCancel,
  onConfirm,
}: {
  issues: IssueSummary[];
  onCancel: () => void;
  onConfirm: (primaryId: number) => Promise<void>;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const busiest = [...issues].sort((a, b) => b.count - a.count || a.firstSeen.localeCompare(b.firstSeen))[0];
  const [primary, setPrimary] = useState(busiest.id);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const d = ref.current;
    if (d && !d.open) d.showModal();
  }, []);

  return (
    <dialog
      ref={ref}
      className="dialog wf-merge-dialog"
      aria-labelledby="wf-merge-title"
      onCancel={(e) => {
        e.preventDefault();
        onCancel();
      }}
    >
      <form
        className="dialog-body"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          await onConfirm(primary);
          setBusy(false);
        }}
      >
        <h2 id="wf-merge-title">Fusionar {issues.length} issues</h2>
        <div className="dialog-text">
          Elige el issue principal. Los demás se eliminarán: sus eventos, comentarios, favoritos y suscripciones pasan al
          principal, y sus eventos futuros llegarán a él. Puedes deshacerlo desde la pestaña «Agrupación» del principal.
        </div>
        <fieldset className="wf-merge-list">
          <legend className="sr-only">Issue principal</legend>
          {issues.map((i) => {
            const w = i as WorkflowIssue;
            return (
              <label key={i.id} className={`wf-merge-option${primary === i.id ? " is-selected" : ""}`}>
                <input type="radio" name="wf-primary" checked={primary === i.id} onChange={() => setPrimary(i.id)} />
                <span className="wf-merge-main">
                  <span className="wf-merge-title">
                    <strong>{i.metadata?.type || i.title}</strong>
                    {i.metadata?.value && <span className="muted"> {i.metadata.value}</span>}
                  </span>
                  <span className="wf-merge-meta">
                    <LevelBadge level={i.level} />
                    <span className="issue-shortid">{i.shortId}</span>
                    <span className="muted small">
                      {formatCount(i.count)} {i.count === 1 ? "evento" : "eventos"}
                    </span>
                    {primary === i.id && <span className="tag-pill">principal</span>}
                  </span>
                </span>
                <AssigneeChip user={w.assignedTo} />
              </label>
            );
          })}
        </fieldset>
        <div className="dialog-actions">
          <Button type="button" variant="outline" onClick={onCancel} disabled={busy}>
            Cancelar
          </Button>
          <Button type="submit" disabled={busy} autoFocus>
            {busy ? <Spinner size={14} /> : <Icon name="check" size={16} />} Fusionar
          </Button>
        </div>
      </form>
    </dialog>
  );
}
