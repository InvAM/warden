// "Opiniones" of one AI run: what the app's users said (👍/👎, a rating, a comment) and the team's own review.
// Never the prompt or the answer: only the judgement, tied to the run's trace.
import { useState } from "react";
import { errorMessage } from "../../api";
import { useProjectDsn } from "../../session";
import { CodeBlock, RelTime } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Button } from "../../components/ui/button";
import { Textarea } from "../../components/ui/textarea";
import { RequireWrite } from "../../components/RequireWrite";
import { Tabs } from "../../components/Tabs";
import { useToast } from "../../components/feedback";
import { parseDsn } from "../../lib/snippets";
import { cn } from "../../lib/cn";
import { perfApi, type AgentRunDetail, type RunScore } from "./api";

const POSITIVE = 0.5;

export function RunOpinions({ org, project, run, onChange }: { org: string; project: string; run: AgentRunDetail; onChange: () => void }) {
  const app = run.scoreList.filter((s) => s.source === "app");
  const team = run.scoreList.filter((s) => s.source === "team");
  const mine = team.find((s) => s.mine) ?? null;
  const others = team.filter((s) => !s.mine);
  const up = app.filter((s) => s.value >= POSITIVE).length;
  return (
    <section className="panel run-opinions" aria-labelledby="run-opinions-title">
      <h2 id="run-opinions-title" className="panel-title">
        Opiniones
      </h2>
      <div className="run-opinions-grid">
        <div>
          <h3 className="run-op-head">De tus usuarios</h3>
          {app.length === 0 ? (
            <NoAppScores traceId={run.traceId} />
          ) : (
            <>
              <p className="run-op-summary">
                <span className="perf-ok">
                  <Icon name="thumbsUp" size={15} /> {up}
                </span>
                <span className="perf-bad">
                  <Icon name="thumbsDown" size={15} /> {app.length - up}
                </span>
              </p>
              <ul className="run-op-list">
                {app.map((s) => (
                  <ScoreItem key={s.id} score={s} />
                ))}
              </ul>
            </>
          )}
        </div>
        <div>
          <h3 className="run-op-head">Revisión del equipo</h3>
          <RequireWrite fallback={!mine && others.length === 0 ? <p className="muted small">Nadie del equipo la revisó todavía.</p> : null}>
            <ReviewForm org={org} project={project} runId={run.id} mine={mine} onChange={onChange} />
          </RequireWrite>
          {others.length > 0 && (
            <ul className="run-op-list">
              {others.map((s) => (
                <ScoreItem key={s.id} score={s} />
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}

function ScoreItem({ score }: { score: RunScore }) {
  const good = score.value >= POSITIVE;
  const thumbs = score.value === 0 || score.value === 1;
  return (
    <li className="run-op-item">
      <span className={cn("run-op-mark", good ? "is-ok" : "is-bad")} aria-label={good ? "Positiva" : "Negativa"}>
        <Icon name={good ? "thumbsUp" : "thumbsDown"} size={13} />
      </span>
      <div className="min-w-0">
        <p className="run-op-meta">
          {score.author ? <strong>{score.author.name}</strong> : <span>{score.name === "usuario" ? "Un usuario" : score.name}</span>}
          {!thumbs && <span className="tabular-nums"> · {Math.round(score.value * 100)} %</span>}
          {score.spanId && <span> · sobre un paso</span>}
          <span className="muted">
            {" "}
            · <RelTime value={score.updatedAt} />
          </span>
        </p>
        {score.comment && <p className="run-op-comment">{score.comment}</p>}
      </div>
    </li>
  );
}

function ReviewForm({
  org,
  project,
  runId,
  mine,
  onChange,
}: {
  org: string;
  project: string;
  runId: number;
  mine: RunScore | null;
  onChange: () => void;
}) {
  const toast = useToast();
  const [value, setValue] = useState<number | null>(mine ? (mine.value >= POSITIVE ? 1 : 0) : null);
  const [comment, setComment] = useState(mine?.comment ?? "");
  const [busy, setBusy] = useState(false);
  const dirty = value !== null && (!mine || value !== (mine.value >= POSITIVE ? 1 : 0) || comment.trim() !== mine.comment);

  const save = async (v: number, note: string) => {
    setBusy(true);
    try {
      await perfApi.reviewRun(org, project, runId, { value: v, comment: note.trim() || undefined });
      toast.success(mine ? "Revisión actualizada." : "Revisión guardada.");
      onChange();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    if (!mine) return;
    setBusy(true);
    try {
      await perfApi.deleteReview(org, project, runId, mine.id);
      setValue(null);
      setComment("");
      onChange();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="run-review">
      <p className="small">¿El agente hizo bien su trabajo en esta ejecución?</p>
      <div className="run-review-choices" role="group" aria-label="Tu revisión">
        <Button
          type="button"
          size="sm"
          variant={value === 1 ? "default" : "outline"}
          aria-pressed={value === 1}
          disabled={busy}
          onClick={() => {
            setValue(1);
            if (!mine && !comment.trim()) void save(1, "");
          }}
        >
          <Icon name="thumbsUp" size={14} /> Sí
        </Button>
        <Button
          type="button"
          size="sm"
          variant={value === 0 ? "destructive" : "outline"}
          aria-pressed={value === 0}
          disabled={busy}
          onClick={() => setValue(0)}
        >
          <Icon name="thumbsDown" size={14} /> No
        </Button>
        {mine && (
          <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={remove}>
            Quitar mi revisión
          </Button>
        )}
      </div>
      {value !== null && (
        <>
          <label className="field-label mt-3 block" htmlFor="run-review-note">
            {value === 0 ? "¿Qué salió mal? (opcional)" : "Nota (opcional)"}
          </label>
          <Textarea
            id="run-review-note"
            rows={2}
            maxLength={1000}
            value={comment}
            placeholder={value === 0 ? "Por ejemplo: usó la herramienta equivocada" : "Por ejemplo: buen ejemplo para el equipo"}
            onChange={(e) => setComment(e.target.value)}
          />
          {dirty && (
            <Button type="button" size="sm" className="mt-2" disabled={busy} onClick={() => save(value, comment)}>
              Guardar revisión
            </Button>
          )}
        </>
      )}
      {mine && (
        <p className="muted small mt-2">
          Revisaste esta ejecución <RelTime value={mine.updatedAt} />.
        </p>
      )}
    </div>
  );
}

type Lang = "python" | "js";

/** Empty state that teaches how to send opinions from the app, with this project's endpoint and key filled in. */
function NoAppScores({ traceId }: { traceId: string }) {
  const dsn = useProjectDsn();
  const [open, setOpen] = useState(false);
  const [lang, setLang] = useState<Lang>("python");
  const parts = dsn ? parseDsn(dsn) : null;
  const url = parts ? parts.storeUrl.replace(/store\/$/, "ai/score/") : "https://<warden>/api/<id>/ai/score/";
  const key = parts?.key ?? "<clave pública>";
  return (
    <div>
      <p className="muted small">
        Nadie opinó sobre esta ejecución. Tu app puede enviar el 👍 / 👎 de sus usuarios (o un puntaje de 0 a 1) con el trace id de la
        ejecución.
      </p>
      {!open ? (
        <Button type="button" variant="ghost" size="sm" className="mt-1" onClick={() => setOpen(true)}>
          <Icon name="code" size={14} /> Cómo enviarlas
        </Button>
      ) : (
        <div className="mt-2 grid gap-2">
          <Tabs
            idPrefix="score-lang"
            label="Lenguaje"
            variant="segmented"
            value={lang}
            onChange={setLang}
            tabs={[
              { id: "python", label: "Python" },
              { id: "js", label: "JavaScript" },
            ]}
          />
          <CodeBlock lang={lang === "python" ? "python" : "js"} code={lang === "python" ? pythonSnippet(url, key) : jsSnippet(url, key)} />
          <p className="muted small">
            El comentario pasa por los filtros de Privacidad. Para probar, el trace id de esta ejecución es <code>{traceId}</code>.
          </p>
        </div>
      )}
    </div>
  );
}

function pythonSnippet(url: string, key: string): string {
  return `import requests, sentry_sdk

# Dentro de la ejecución del agente: guarda el trace id y devuélvelo con la respuesta.
trace_id = sentry_sdk.get_current_span().trace_id

# Cuando la persona vota:
requests.post(
    "${url}",
    headers={"Authorization": "Bearer ${key}"},
    json={"trace_id": trace_id, "value": True, "comment": "Me ayudó"},
    timeout=5,
)`;
}

function jsSnippet(url: string, key: string): string {
  return `// traceId: el que tu backend devolvió junto con la respuesta del agente.
await fetch("${url}", {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: "Bearer ${key}" },
  body: JSON.stringify({ trace_id: traceId, value: false, comment: "No encontró mi pedido" }),
});`;
}
