import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { errorMessage } from "../../api";
import { useOrg, useProject, useCanWrite } from "../../session";
import { useConfirm, useToast } from "../../components/feedback";
import { CopyButton, EmptyState, ErrorState, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { useAsync } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { wfApi } from "./api";
import { WfIcon } from "./icons";
import { Button } from "../../components/ui/button";
import { CheckboxInput } from "../../components/ui/checkbox";

/** "Agrupación" tab: grouping hashes of the issue (own fingerprint + merged ones) and unmerge. */
export function IssueFingerprints({ issueId, onChanged }: { issueId: number; onChanged?: () => void }) {
  const { org } = useOrg();
  const { project } = useProject();
  const canWrite = useCanWrite();
  const navigate = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const state = useAsync(() => wfApi.hashes(org.slug, project.slug, issueId), [org.slug, project.slug, issueId]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);

  if (state.error && !state.data) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={3} />;
  const rows = state.data.results;
  if (!rows.length) return <EmptyState icon="layers" title="Sin fingerprints" />;

  const toggle = (hash: string) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(hash)) n.delete(hash);
      else n.add(hash);
      return n;
    });
  const all = selected.size >= rows.length;
  const moving = rows.filter((r) => selected.has(r.hash)).reduce((n, r) => n + r.eventCount, 0);

  const split = async () => {
    const ok = await confirm({
      title: `¿Separar ${selected.size === 1 ? "1 fingerprint" : `${selected.size} fingerprints`}?`,
      body: (
        <>
          Se creará un issue nuevo con {moving === 1 ? "1 evento" : `${formatCount(moving)} eventos`} y los eventos futuros con esos
          fingerprints irán a él. Los comentarios y el historial se quedan en este issue.
        </>
      ),
      confirmLabel: "Separar en un issue nuevo",
    });
    if (!ok) return;
    setBusy(true);
    try {
      const res = await wfApi.unmerge(org.slug, project.slug, issueId, [...selected]);
      setSelected(new Set());
      if (res.newIssueId) {
        toast.success(`Se creó ${res.shortId} con ${formatCount(res.moved)} ${res.moved === 1 ? "evento" : "eventos"}`);
        navigate(`/${org.slug}/${project.slug}/issues/${res.newIssueId}`);
      } else {
        toast.success("Fingerprints desvinculados (no tenían eventos guardados)");
        state.reload();
        onChanged?.();
      }
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="wf-hashes">
      <p className="muted small wf-hashes-intro">
        Cada evento se agrupa por un <em>fingerprint</em>. Al fusionar issues, sus fingerprints quedan aquí; selecciona los que
        quieras separar en un issue nuevo (con sus eventos).
      </p>
      <div className="table-scroll">
        <table className="data-table wf-hash-table">
          <thead>
            <tr>
              <th scope="col" className="wf-col-check">
                <span className="sr-only">Seleccionar</span>
              </th>
              <th scope="col">Fingerprint</th>
              <th scope="col">Ejemplo</th>
              <th scope="col" className="align-end">
                Eventos
              </th>
              <th scope="col">Último</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.hash} className={selected.has(r.hash) ? "is-selected" : undefined}>
                <td className="wf-col-check">
                  <label className="check">
                    <CheckboxInput
                      checked={selected.has(r.hash)}
                      onChange={() => toggle(r.hash)}
                      aria-label={`Seleccionar fingerprint ${r.hash.slice(0, 12)}`}
                    />
                  </label>
                </td>
                <td>
                  <span className="wf-hash">
                    <code title={r.hash}>{r.hash.slice(0, 12)}</code>
                    <CopyButton text={r.hash} compact label="Copiar fingerprint" />
                    {r.isPrimary && <span className="tag-pill">principal</span>}
                  </span>
                </td>
                <td className="truncate wf-hash-title">
                  {r.latestEventId ? (
                    <Link className="link" to={`?event=${r.latestEventId}`} title={r.title ?? undefined}>
                      {r.title}
                    </Link>
                  ) : (
                    <span className="muted">Sin eventos guardados</span>
                  )}
                </td>
                <td className="align-end mono">{formatCount(r.eventCount)}</td>
                <td>{r.lastSeen ? <RelTime value={r.lastSeen} /> : <span className="muted">—</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="wf-hashes-foot">
        <span className="muted small" aria-live="polite">
          {all
            ? "Debes dejar al menos un fingerprint en este issue."
            : selected.size
              ? `${selected.size} seleccionado${selected.size === 1 ? "" : "s"} · ${formatCount(moving)} eventos`
              : rows.length === 1
                ? "Este issue tiene un solo fingerprint: no hay nada que separar."
                : "Selecciona fingerprints para separarlos."}
        </span>
        {canWrite && (
          <Button type="button" variant="outline" size="sm" disabled={!selected.size || all || busy} onClick={() => void split()}>
            {busy ? <Spinner size={14} /> : <WfIcon name="split" size={14} />} Separar en un issue nuevo
          </Button>
        )}
      </div>
    </div>
  );
}
