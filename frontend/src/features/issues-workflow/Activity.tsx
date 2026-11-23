import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import { useMe, useOrg, useProject, useCanWrite } from "../../session";
import { useConfirm, useToast } from "../../components/feedback";
import { Icon, type IconName } from "../../components/Icon";
import { EmptyState, ErrorState, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { useAsync } from "../../lib/hooks";
import { displayName, wfApi, type Activity } from "./api";
import { UserAvatar } from "./Assignee";
import { WfIcon, type WfIconName } from "./icons";
import { Markdown } from "./markdown";
import { Button } from "../../components/ui/button";
import { Textarea } from "../../components/ui/textarea";

const MAX_LENGTH = 5000;

/** "Actividad" tab of the issue page: comment composer + timeline (newest first). */
export function IssueActivity({ issueId, onChanged }: { issueId: number; onChanged?: () => void }) {
  const { org } = useOrg();
  const { project } = useProject();
  const canWrite = useCanWrite();
  const state = useAsync(() => wfApi.activity(org.slug, project.slug, issueId), [org.slug, project.slug, issueId]);
  const changed = () => {
    state.reload();
    onChanged?.();
  };

  return (
    <div className="wf-activity">
      {canWrite && <CommentComposer issueId={issueId} onPosted={changed} />}
      {state.error && !state.data ? (
        <ErrorState message={state.error} onRetry={state.reload} />
      ) : !state.data ? (
        <LoadingBlock rows={4} />
      ) : state.data.results.length === 0 ? (
        <EmptyState icon="message" title="Sin actividad todavía">
          Los cambios de estado, asignaciones, fusiones y comentarios aparecerán aquí.
        </EmptyState>
      ) : (
        <ol className="wf-timeline" aria-label="Actividad del issue">
          {state.data.results.map((a) => (
            <ActivityItem key={a.id} activity={a} issueId={issueId} onChanged={changed} />
          ))}
        </ol>
      )}
      {state.data && state.data.total > state.data.results.length && (
        <p className="muted small">Se muestran las {state.data.results.length} entradas más recientes de {state.data.total}.</p>
      )}
    </div>
  );
}

function CommentComposer({ issueId, onPosted }: { issueId: number; onPosted: () => void }) {
  const { org } = useOrg();
  const { project } = useProject();
  const { user } = useMe();
  const toast = useToast();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    if (!text.trim() || busy) return;
    setBusy(true);
    try {
      await wfApi.addComment(org.slug, project.slug, issueId, text);
      setText("");
      onPosted();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      className="wf-composer"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <UserAvatar user={user} size={30} />
      <div className="wf-composer-body">
        <label htmlFor="wf-comment" className="sr-only">
          Escribe un comentario
        </label>
        <Textarea
          id="wf-comment"
          className="wf-textarea"
          rows={3}
          maxLength={MAX_LENGTH}
          placeholder="Escribe un comentario… (los suscritos reciben un correo)"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
              e.preventDefault();
              void submit();
            }
          }}
        />
        <div className="wf-composer-foot">
          <span className="muted small">
            Admite <code className="wf-code">código</code>, bloques ```, enlaces y saltos de línea · Ctrl+Enter para enviar
          </span>
          <Button type="submit" size="sm" disabled={!text.trim() || busy}>
            {busy ? <Spinner size={14} /> : <Icon name="message" size={14} />} Comentar
          </Button>
        </div>
      </div>
    </form>
  );
}

function ActivityItem({ activity: a, issueId, onChanged }: { activity: Activity; issueId: number; onChanged: () => void }) {
  if (a.kind === "note") return <CommentItem activity={a} issueId={issueId} onChanged={onChanged} />;
  const [icon, tone] = KIND_ICON[a.kind] ?? (["dot", ""] as const);
  return (
    <li className={`wf-event ${tone}`}>
      <span className="wf-event-icon" aria-hidden="true">
        {isWf(icon) ? <WfIcon name={icon} size={14} /> : <Icon name={icon} size={14} />}
      </span>
      <p className="wf-event-text">
        {describe(a)} <RelTime value={a.createdAt} className="muted small" />
      </p>
    </li>
  );
}

function CommentItem({ activity: a, issueId, onChanged }: { activity: Activity; issueId: number; onChanged: () => void }) {
  const { org, role } = useOrg();
  const { project } = useProject();
  const { user } = useMe();
  const toast = useToast();
  const confirm = useConfirm();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(a.data.text ?? "");
  const [busy, setBusy] = useState(false);
  const canWrite = useCanWrite();
  const own = canWrite && a.user?.id === user.id;
  const canDelete = canWrite && (own || isAdmin(role));

  const save = async () => {
    if (!draft.trim()) return;
    setBusy(true);
    try {
      await wfApi.editComment(org.slug, project.slug, issueId, a.id, draft);
      setEditing(false);
      onChanged();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    const ok = await confirm({
      title: "¿Eliminar el comentario?",
      body: own ? "No se puede deshacer." : `Eliminarás un comentario de ${displayName(a.user)}. No se puede deshacer.`,
      confirmLabel: "Eliminar",
      danger: true,
    });
    if (!ok) return;
    try {
      await wfApi.deleteComment(org.slug, project.slug, issueId, a.id);
      toast.success("Comentario eliminado");
      onChanged();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <li className="wf-comment">
      {a.user ? <UserAvatar user={a.user} size={30} /> : <span className="avatar avatar-fallback" style={{ width: 30, height: 30 }} />}
      <div className="wf-comment-card">
        <div className="wf-comment-head">
          <strong>{displayName(a.user)}</strong>
          <RelTime value={a.createdAt} className="muted small" />
          {a.editedAt && (
            <span className="muted small" title={`Editado ${new Date(a.editedAt).toLocaleString("es-PE")}`}>
              (editado)
            </span>
          )}
          <span className="wf-comment-tools">
            {own && !editing && (
              <Button type="button" variant="ghost" size="sm" className="h-7 px-2 text-[12.5px]" onClick={() => setEditing(true)}>
                Editar
              </Button>
            )}
            {canDelete && !editing && (
              <Button type="button" variant="ghost" size="sm" className="h-7 px-2 text-[12.5px] text-destructive hover:bg-danger-soft hover:text-destructive" onClick={() => void remove()}>
                Eliminar
              </Button>
            )}
          </span>
        </div>
        {editing ? (
          <div className="wf-comment-edit">
            <Textarea
              className="wf-textarea"
              rows={3}
              maxLength={MAX_LENGTH}
              value={draft}
              aria-label="Editar comentario"
              autoFocus
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) void save();
                if (e.key === "Escape") setEditing(false);
              }}
            />
            <div className="wf-composer-foot">
              <span />
              <span className="wf-row">
                <Button type="button" variant="outline" size="sm" onClick={() => setEditing(false)}>
                  Cancelar
                </Button>
                <Button type="button" size="sm" disabled={busy || !draft.trim()} onClick={() => void save()}>
                  {busy && <Spinner size={14} />} Guardar
                </Button>
              </span>
            </div>
          </div>
        ) : (
          <Markdown text={a.data.text ?? ""} />
        )}
      </div>
    </li>
  );
}

const KIND_ICON: Record<string, readonly [IconName | WfIconName, string]> = {
  first_seen: ["bug", "is-new"],
  regression: ["refresh", "is-danger"],
  set_resolved: ["check", "is-ok"],
  set_unresolved: ["undo", ""],
  set_ignored: ["eyeOff", ""],
  assigned: ["user", ""],
  unassigned: ["user", ""],
  merge: ["merge", ""],
  unmerge: ["split", ""],
  unmerge_from: ["split", ""],
};

const WF_ICONS = new Set<string>(["merge", "split", "userPlus", "star", "bellOff", "pin", "help", "history", "bookmark"]);
const isWf = (name: string): name is WfIconName => WF_ICONS.has(name);

function IssueLink({ brief }: { brief: { id: number; shortId: string } }) {
  const { org } = useOrg();
  const { project } = useProject();
  return (
    <Link className="link mono" to={`/${org.slug}/${project.slug}/issues/${brief.id}`}>
      {brief.shortId}
    </Link>
  );
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

function describe(a: Activity): ReactNode {
  const who = <strong>{displayName(a.user)}</strong>;
  const d = a.data;
  switch (a.kind) {
    case "first_seen":
      return <>Warden vio este issue por primera vez.</>;
    case "regression":
      return <>Regresión: volvió a ocurrir después de marcarse como corregido y se reabrió.</>;
    case "set_resolved":
      return <>{who} lo marcó como corregido.</>;
    case "set_unresolved":
      return <>{who} lo reabrió.</>;
    case "set_ignored":
      return <>{who} lo ignoró.</>;
    case "assigned":
      return d.assignee && a.user && d.assignee.id === a.user.id ? (
        <>{who} se lo asignó.</>
      ) : (
        <>
          {who} lo asignó a <strong>{displayName(d.assignee)}</strong>.
        </>
      );
    case "unassigned":
      return <>{who} quitó la asignación.</>;
    case "merge": {
      const issues = d.issues ?? [];
      return (
        <>
          {who} fusionó {plural(issues.length, "issue", "issues")} en este:{" "}
          {issues.map((i, n) => (
            <span key={i.id}>
              {n > 0 && ", "}
              <span className="mono" title={i.title}>
                {i.shortId}
              </span>
            </span>
          ))}
          .
        </>
      );
    }
    case "unmerge":
      return d.newIssue ? (
        <>
          {who} separó {plural(d.hashes?.length ?? 0, "fingerprint", "fingerprints")} ({plural(d.events ?? 0, "evento", "eventos")}) en{" "}
          <IssueLink brief={d.newIssue} />.
        </>
      ) : (
        <>
          {who} desvinculó {plural(d.hashes?.length ?? 0, "fingerprint", "fingerprints")} sin eventos guardados.
        </>
      );
    case "unmerge_from":
      return (
        <>
          {who} creó este issue separando {plural(d.hashes?.length ?? 0, "fingerprint", "fingerprints")} de{" "}
          {d.source ? <IssueLink brief={d.source} /> : "otro issue"}.
        </>
      );
    default:
      return <>{who}: {a.kind}</>;
  }
}
