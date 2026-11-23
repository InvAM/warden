// One agent run, explained: what happened in plain words, the tree of what ran inside what, and a replay that
// plays the run back step by step so a person can watch it instead of reading a waterfall.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { AnimatePresence, motion } from "motion/react";
import { useOrg, useProject } from "../../session";
import { isAdmin } from "../../api";
import { PageHeader } from "../../layout/AppShell";
import { NotFoundPanel } from "../../layout/guards";
import { ErrorState, KVTable, LevelBadge, LoadingBlock, RelTime } from "../../components/ui";
import { Kpi, KpiRow } from "../../components/Kpi";
import { Icon } from "../../components/Icon";
import { Term } from "../../components/Term";
import { Badge } from "../../components/ui/badge";
import { Button, buttonVariants } from "../../components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "../../components/ui/sheet";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { useReducedMotion } from "../../lib/motion";
import { cn } from "../../lib/cn";
import { perfApi, type AgentRunDetail, type RunError } from "./api";
import { formatMs, formatTokens } from "./shared";
import { RunOpinions } from "./RunOpinions";
import {
  buildRunTree,
  findNode,
  finishReasonText,
  flattenTree,
  kindMeta,
  phaseAt,
  playbackLength,
  slowestStep,
  stepPhrase,
  tellStory,
  tokensAt,
  type NodePhase,
  type RunNode,
  type RunRow,
  type StorySentence,
} from "./runTree";
import "./performance.css";
import "./run.css";

export function RunPage() {
  const { org, role } = useOrg();
  const { project } = useProject();
  const { runId = "" } = useParams();
  const state = useAsync(() => perfApi.aiRun(org.slug, project.slug, runId), [org.slug, project.slug, runId]);
  const run = state.data;
  useDocumentTitle(run ? `${run.name} · IA` : "Ejecución · IA");

  if (state.errorStatus === 404) {
    return (
      <NotFoundPanel
        title="Ejecución no encontrada"
        body="Puede que ya no exista: las ejecuciones se borran con la retención del proyecto."
        home={{ to: `/${org.slug}/${project.slug}/ai`, label: "Volver a IA" }}
      />
    );
  }
  return (
    <div className="page page-wide perf-page run-page">
      <PageHeader
        title={run ? run.name : "Ejecución"}
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "IA", to: `/${org.slug}/${project.slug}/ai` },
          { label: run?.name ?? "Ejecución" },
        ]}
        actions={
          run && (
            <div className="flex flex-wrap gap-2">
              {isAdmin(role) && run.kind === "agent" && (
                <Link
                  to={`/${org.slug}/${project.slug}/alerts/metrics/new?metric=ai_failed_runs&agent=${encodeURIComponent(run.name)}`}
                  className={buttonVariants({ variant: "ghost", size: "sm" })}
                >
                  <Icon name="bell" size={14} /> Alerta para este agente
                </Link>
              )}
              <Link to={`/${org.slug}/traces/${run.traceId}?span=${run.spanId}`} className={buttonVariants({ variant: "outline", size: "sm" })}>
                <Icon name="navigation" size={14} /> Ver traza completa
              </Link>
            </div>
          )
        }
      >
        {run && <RunSubtitle run={run} />}
      </PageHeader>
      {state.error && !run && <ErrorState message={state.error} onRetry={state.reload} />}
      {!run && !state.error && <LoadingBlock rows={6} />}
      {run && <RunBody org={org.slug} project={project.slug} run={run} onReload={state.reload} />}
    </div>
  );
}

function RunSubtitle({ run }: { run: AgentRunDetail }) {
  return (
    <p className="page-sub">
      {run.kind === "agent" ? "Ejecución del agente" : <>Llamadas a modelos dentro de <code>{run.transaction}</code></>} ·{" "}
      <RelTime value={run.timestamp} />
      {run.environment && <> · {run.environment}</>}
      {run.release && (
        <>
          {" "}
          · <Term k="release">release</Term> <code>{run.release}</code>
        </>
      )}
    </p>
  );
}

function RunBody({ org, project, run, onReload }: { org: string; project: string; run: AgentRunDetail; onReload: () => void }) {
  const root = useMemo(() => buildRunTree(run), [run]);
  const rows = useMemo(() => (root ? flattenTree(root) : []), [root]);
  const story = useMemo(() => (root ? tellStory(root, run) : null), [root, run]);
  const slow = useMemo(() => (root ? slowestStep(root) : null), [root]);
  const [params, setParams] = useSearchParams();
  const selectedId = params.get("step");
  const selected = root && selectedId ? findNode(root, selectedId) : null;
  const [focusId, setFocusId] = useState<string | null>(null);
  const player = usePlayback(run.durationMs, playbackLength(run));

  const select = useCallback(
    (id: string | null) =>
      setParams(
        (p) => {
          const next = new URLSearchParams(p);
          if (id) next.set("step", id);
          else next.delete("step");
          return next;
        },
        { replace: true },
      ),
    [setParams],
  );

  // A sentence of the story points at its node: scroll the diagram to it and flash it, without opening details.
  const point = useCallback((id: string) => {
    setFocusId(id);
    document.getElementById(`rt-${id}`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    window.setTimeout(() => setFocusId((cur) => (cur === id ? null : cur)), 1600);
  }, []);

  const failed = run.isFailure || run.errorCount > 0;
  if (!root || !story) {
    return <ErrorState title="No se pudo dibujar la ejecución" message="Faltan los pasos de esta ejecución." />;
  }
  return (
    <>
      <KpiRow>
        <Kpi label="Resultado" value={failed ? "Con problemas" : "Bien"} tone={failed ? "bad" : "good"} hint={failed ? errorHint(run) : "sin fallas"} />
        <Kpi label="Duración" value={formatMs(run.durationMs)} />
        <Kpi
          label="Pasos de IA"
          value={`${run.llmCalls + run.toolCalls}`}
          hint={`${run.llmCalls} al modelo · ${run.toolCalls} herramienta${run.toolCalls === 1 ? "" : "s"}`}
        />
        <Kpi
          label={<Term k="tokens">Tokens</Term>}
          value={formatTokens(run.totalTokens || run.inputTokens + run.outputTokens)}
          hint={`${formatTokens(run.inputTokens)} entrada · ${formatTokens(run.outputTokens)} salida${run.cachedTokens ? ` · ${formatTokens(run.cachedTokens)} en caché` : ""}`}
        />
      </KpiRow>

      <div className="run-grid">
        <section className="panel run-story" aria-labelledby="run-story-title">
          <h2 id="run-story-title" className="panel-title">
            Qué pasó
          </h2>
          <ol className="run-story-list">
            {story.sentences.map((s, i) => (
              <li key={s.nodeId + i}>
                <button
                  type="button"
                  className={cn("run-sentence", `is-${s.tone}`, player.started && sentencePhase(root, s.nodeId, player.t, i === 0))}
                  onClick={() => point(s.nodeId)}
                >
                  <span className="run-sentence-n" aria-hidden="true">
                    {i + 1}
                  </span>
                  <Sentence s={s} />
                </button>
              </li>
            ))}
          </ol>
          {story.hidden > 0 && (
            <p className="muted small run-story-more">
              Y {story.hidden} paso{story.hidden === 1 ? "" : "s"} más sin problemas: están en el diagrama.
            </p>
          )}
          <p className={cn("run-ending", `is-${story.ending.tone}`)}>
            <Icon name={story.ending.tone === "bad" ? "alert" : "check"} size={16} />
            <Sentence s={story.ending} />
          </p>
          {slow && (
            <button type="button" className="run-insight" onClick={() => point(slow.node.id)}>
              <Icon name="timer" size={16} />
              <span>
                Lo que más hizo esperar: <strong>{stepPhrase(slow.node)}</strong>, {Math.round(slow.share * 100)} % del tiempo total.
              </span>
            </button>
          )}
        </section>

        <section className="panel run-diagram-panel" aria-labelledby="run-diagram-title">
          <div className="run-diagram-head">
            <h2 id="run-diagram-title" className="panel-title">
              Cómo pasó
            </h2>
            <RunLegend />
          </div>
          <RunPlayer run={run} rows={rows} player={player} />
          <RunDiagram rows={rows} total={run.durationMs} t={player.t} playing={player.started} selectedId={selected?.id ?? null} focusId={focusId} onSelect={select} />
          {run.stepsTruncated && <p className="muted small">Se muestran los primeros 500 pasos. La traza completa tiene el resto.</p>}
        </section>
      </div>

      {run.errors.length > 0 && (
        <section className="panel" aria-labelledby="run-errors">
          <h2 id="run-errors" className="panel-title">
            Errores durante la ejecución
          </h2>
          <ErrorList org={org} errors={run.errors} />
        </section>
      )}

      <RunOpinions org={org} project={project} run={run} onChange={onReload} />

      <Sheet open={!!selected} onOpenChange={(open) => !open && select(null)}>
        <SheetContent side="right" className="w-[min(94vw,480px)] gap-4 overflow-y-auto bg-card p-5 text-foreground" closeLabel="Cerrar detalle">
          <SheetTitle className="sr-only">Detalle del paso</SheetTitle>
          <SheetDescription className="sr-only">Qué hizo el paso, cuánto tardó, sus tokens y sus errores</SheetDescription>
          {selected && <StepDetail org={org} project={project} run={run} node={selected} />}
        </SheetContent>
      </Sheet>
    </>
  );
}

/** While replaying, the sentence of the running step is lit and later ones wait dimmed, like the diagram. */
function sentencePhase(root: RunNode, nodeId: string, t: number, first: boolean): string {
  const node = findNode(root, nodeId);
  if (!node) return "";
  if (t < node.start) return "is-later";
  if (!first && t < node.end) return "is-now";
  return "";
}

function errorHint(run: AgentRunDetail): string {
  if (run.errorCount) return `${run.errorCount} error${run.errorCount === 1 ? "" : "es"}`;
  return run.status && run.status !== "ok" ? `estado ${run.status}` : "un paso falló";
}

export function Sentence({ s }: { s: StorySentence }) {
  const [before, after] = s.text.split("{name}");
  return (
    <span>
      {before}
      {s.name !== undefined && after !== undefined && (
        <>
          <strong className="run-name">{s.name}</strong>
          {after}
        </>
      )}
    </span>
  );
}

export function RunLegend() {
  const items: [string, string][] = [
    ["agent", "Agente"],
    ["llm", "Modelo de IA"],
    ["tool", "Herramienta"],
    ["io", "Servicios y datos"],
  ];
  return (
    <ul className="run-legend" aria-label="Leyenda">
      {items.map(([tone, label]) => (
        <li key={tone}>
          <span className={`run-dot rt-k-${tone}`} aria-hidden="true" />
          {label}
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------- Playback

export interface Playback {
  /** Position in run time (ms). Equals the run duration when nothing is playing: everything shown as done. */
  t: number;
  playing: boolean;
  /** True once the person pressed play (pending steps start dimmed only then). */
  started: boolean;
  speed: number;
  play: () => void;
  pause: () => void;
  restart: () => void;
  seek: (t: number) => void;
  setSpeed: (s: number) => void;
}

export function usePlayback(durationMs: number, screenMs: number): Playback {
  const [t, setT] = useState(durationMs);
  const [playing, setPlaying] = useState(false);
  const [started, setStarted] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [seekTick, setSeekTick] = useState(0);
  const tRef = useRef(t);
  tRef.current = t;

  useEffect(() => {
    if (!playing) return;
    // Screen time → run time (see playbackLength).
    const ratio = durationMs / screenMs;
    let last = performance.now();
    let frame = 0;
    // Advance a local copy: reading `t` back through a ref lags behind when React batches renders.
    // The effect restarts on every seek (`seekTick`), so the copy always starts from the current position.
    let cur = tRef.current;
    const tick = (now: number) => {
      cur = Math.min(durationMs, cur + (now - last) * ratio * speed);
      last = now;
      setT(cur);
      if (cur >= durationMs) setPlaying(false);
      else frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, speed, durationMs, screenMs, seekTick]);

  return {
    t,
    playing,
    started,
    speed,
    play: () => {
      setStarted(true);
      if (tRef.current >= durationMs) setT(0);
      setPlaying(true);
    },
    pause: () => setPlaying(false),
    restart: () => {
      setStarted(true);
      setT(0);
      setPlaying(true);
      setSeekTick((n) => n + 1);
    },
    seek: (v) => {
      setStarted(true);
      setT(Math.max(0, Math.min(durationMs, v)));
      setSeekTick((n) => n + 1);
    },
    setSpeed,
  };
}

const SPEEDS = [0.5, 1, 2];

export function RunPlayer({ run, rows, player }: { run: AgentRunDetail; rows: RunRow[]; player: Playback }) {
  const { t, playing, started } = player;
  const done = t >= run.durationMs;
  const tokens = started ? tokensAt(run, t) : tokensAt(run, run.durationMs);
  const now = started && !done ? currentStep(rows, t) : null;
  return (
    <div className="run-player">
      <div className="run-player-controls">
        {playing ? (
          <Button size="sm" variant="outline" onClick={player.pause} aria-label="Pausar">
            <Icon name="pause" size={14} /> Pausar
          </Button>
        ) : (
          <Button size="sm" onClick={player.play}>
            <Icon name="play" size={14} /> {started && !done ? "Seguir" : started ? "Ver otra vez" : "Ver cómo pasó"}
          </Button>
        )}
        {started && (
          <Button size="sm" variant="ghost" onClick={player.restart} aria-label="Volver a empezar">
            <Icon name="undo" size={14} />
          </Button>
        )}
        <div className="run-speed" role="group" aria-label="Velocidad">
          {SPEEDS.map((s) => (
            <button key={s} type="button" aria-pressed={player.speed === s} onClick={() => player.setSpeed(s)}>
              {s}×
            </button>
          ))}
        </div>
        <span className="run-clock tabular-nums" aria-hidden="true">
          {formatMs(t)} / {formatMs(run.durationMs)}
        </span>
        <span className="run-tokens tabular-nums">
          <Icon name="sparkles" size={13} /> {formatTokens(tokens)} tokens
        </span>
      </div>
      <input
        type="range"
        className="run-scrub"
        min={0}
        max={run.durationMs}
        step={Math.max(run.durationMs / 400, 0.01)}
        value={t}
        onChange={(e) => player.seek(Number(e.target.value))}
        aria-label="Momento de la ejecución"
        aria-valuetext={`${formatMs(t)} de ${formatMs(run.durationMs)}`}
      />
      <div className="run-now" aria-live="polite">
        <AnimatePresence mode="wait" initial={false}>
          <motion.span
            key={now?.node.id ?? (started ? (done ? "end" : "wait") : "idle")}
            initial={{ opacity: 0, y: 4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.18 }}
          >
            {now ? (
              <>
                <span className="run-now-label">Ahora:</span> {activity(now.node)}
              </>
            ) : started && done ? (
              <>Listo. Toca un paso para ver su detalle.</>
            ) : started ? (
              <>Esperando…</>
            ) : (
              <>Reproduce la ejecución para verla paso a paso, o toca un paso para ver su detalle.</>
            )}
          </motion.span>
        </AnimatePresence>
      </div>
    </div>
  );
}

/** Deepest step running at `t` (the one that is actually doing the work). */
function currentStep(rows: RunRow[], t: number): RunRow | null {
  let best: RunRow | null = null;
  for (const row of rows) {
    if (row.node.depth === 0) continue;
    if (t >= row.node.start && t < row.node.end && (!best || row.node.depth >= best.node.depth)) best = row;
  }
  return best;
}

function activity(node: RunNode): string {
  const s = node.step;
  if (node.group) return `haciendo ${s.label}…`;
  switch (s.kind) {
    case "llm":
      return `consultando al modelo ${s.model || s.label}…`;
    case "embedding":
      return `convirtiendo texto en vectores con ${s.model || s.label}…`;
    case "tool":
      return `usando la herramienta ${s.tool || s.label}…`;
    case "agent":
      return `trabajando el agente ${s.agent || s.label}…`;
    case "http":
      return "esperando a otro servicio…";
    case "db":
      return "consultando la base de datos…";
    default:
      return `${s.op || s.label}…`;
  }
}

// ---------------------------------------------------------------- Tree diagram

export function RunDiagram({
  rows,
  total,
  t,
  playing,
  selectedId,
  focusId,
  onSelect,
}: {
  rows: RunRow[];
  total: number;
  t: number;
  playing: boolean;
  selectedId: string | null;
  focusId: string | null;
  onSelect: (id: string) => void;
}) {
  const reduced = useReducedMotion();
  const head = total > 0 ? Math.min(100, (t / total) * 100) : 100;
  return (
    <div className="rt" style={{ ["--rt-head" as string]: `${head}%` }}>
      <div className="rt-axis" aria-hidden="true">
        <span />
        <span className="rt-axis-lane">
          <span>0</span>
          <span>{formatMs(total / 2)}</span>
          <span>{formatMs(total)}</span>
        </span>
      </div>
      <ul className="rt-list" aria-label="Pasos de la ejecución, en orden">
        {rows.map((row) => {
          const phase: NodePhase = playing ? phaseAt(row.node, t) : row.node.failed ? "failed" : "done";
          return (
            <DiagramRow
              key={row.node.id}
              row={row}
              total={total}
              t={playing ? t : total}
              phase={phase}
              selected={row.node.id === selectedId}
              focused={row.node.id === focusId}
              reduced={reduced}
              onSelect={onSelect}
            />
          );
        })}
      </ul>
      {playing && <div className="rt-head" aria-hidden="true" />}
    </div>
  );
}

const PHASE_LABEL: Record<NodePhase, string> = { pending: "todavía no empieza", active: "en curso", done: "terminado", failed: "falló" };

function DiagramRow({
  row,
  total,
  t,
  phase,
  selected,
  focused,
  reduced,
  onSelect,
}: {
  row: RunRow;
  total: number;
  t: number;
  phase: NodePhase;
  selected: boolean;
  focused: boolean;
  reduced: boolean;
  onSelect: (id: string) => void;
}) {
  const { node, guides, isLast } = row;
  const meta = kindMeta(node.step.kind);
  const span = Math.max(node.end - node.start, 0);
  const left = total > 0 ? (node.start / total) * 100 : 0;
  const width = total > 0 ? Math.max((span / total) * 100, 0.6) : 100;
  const progress = span > 0 ? Math.min(1, Math.max(0, (t - node.start) / span)) : t >= node.start ? 1 : 0;
  return (
    <motion.li
      id={`rt-${node.id}`}
      className={cn("rt-row", `is-${phase}`, selected && "is-selected", focused && "is-focused")}
      animate={{ opacity: phase === "pending" ? 0.38 : 1 }}
      transition={{ duration: reduced ? 0 : 0.25 }}
    >
      <div className="rt-tree">
        {guides.map((line, i) => (
          <span key={i} className={cn("rt-guide", line && "has-line")} aria-hidden="true" />
        ))}
        {node.depth > 0 && <span className={cn("rt-elbow", isLast && "is-last")} aria-hidden="true" />}
        <button
          type="button"
          className="rt-node"
          onClick={() => onSelect(node.id)}
          aria-label={`${meta.name}: ${node.step.label}, ${formatMs(span)}, ${PHASE_LABEL[phase]}. Ver detalle.`}
        >
          <span className={cn("rt-ico", `rt-k-${meta.tone}`)} aria-hidden="true">
            <Icon name={meta.icon} size={15} />
            {(phase === "done" || phase === "failed") && node.depth > 0 && (
              <motion.span
                className={cn("rt-mark", phase === "failed" ? "is-bad" : "is-ok")}
                initial={reduced ? false : { scale: 0 }}
                animate={{ scale: 1 }}
                transition={{ type: "spring", stiffness: 500, damping: 24 }}
              >
                <Icon name={phase === "failed" ? "x" : "check"} size={9} />
              </motion.span>
            )}
          </span>
          <span className="rt-text">
            <span className="rt-kind">{meta.name}</span>
            <span className="rt-label">{node.step.label}</span>
            <span className="rt-meta">{nodeMeta(node)}</span>
          </span>
          {node.errors.length > 0 && (
            <Badge variant="destructive" className="rt-badge">
              {node.errors.length} error{node.errors.length === 1 ? "" : "es"}
            </Badge>
          )}
        </button>
      </div>
      <div className="rt-lane" aria-hidden="true">
        <span className={cn("rt-bar", `rt-k-${meta.tone}`)} style={{ left: `${left}%`, width: `${width}%` }}>
          <span className="rt-fill" style={{ transform: `scaleX(${progress})` }} />
        </span>
      </div>
    </motion.li>
  );
}

function nodeMeta(node: RunNode): ReactNode {
  const s = node.step;
  const parts: ReactNode[] = [formatMs(node.end - node.start)];
  const tokens = s.totalTokens || (s.inputTokens ?? 0) + (s.outputTokens ?? 0);
  if (!node.group && tokens) parts.push(`${formatTokens(tokens)} tokens`);
  const reason = node.failed ? null : finishReasonText(s.finishReason);
  if (reason) parts.push(reason.text);
  if (node.failed && !node.group) parts.push("falló");
  return parts.join(" · ");
}

// ---------------------------------------------------------------- Step detail (sheet)

function StepDetail({ org, project, run, node }: { org: string; project: string; run: AgentRunDetail; node: RunNode }) {
  const s = node.step;
  const meta = kindMeta(s.kind);
  const reason = finishReasonText(s.finishReason);
  const rows: [string, ReactNode][] = [
    ["Qué es", meta.name],
    ["Empezó", `${formatMs(node.start)} después del inicio`],
    ["Duró", formatMs(node.end - node.start)],
    ["Resultado", node.failed ? <span className="perf-bad">falló{s.status ? ` (${s.status})` : ""}</span> : <span className="perf-ok">bien</span>],
  ];
  if (!node.group) {
    if (s.model) rows.push(["Modelo", <code>{s.model}</code>]);
    if (s.tool) rows.push(["Herramienta", <code>{s.tool}</code>]);
    if (s.agent && s.kind === "agent") rows.push(["Agente", <code>{s.agent}</code>]);
    if (reason) rows.push(["Cómo terminó", `${reason.text} (${s.finishReason})`]);
    if (s.ttftMs != null)
      rows.push([
        "Primera palabra",
        <span>
          {formatMs(s.ttftMs)} <span className="muted small">(cuánto tardó el modelo en empezar a responder)</span>
        </span>,
      ]);
    if (s.inputTokens || s.outputTokens) {
      rows.push(["Tokens de entrada", formatTokens(s.inputTokens ?? 0)]);
      if (s.cachedTokens) rows.push(["Tokens en caché", formatTokens(s.cachedTokens)]);
      rows.push(["Tokens de salida", formatTokens(s.outputTokens ?? 0)]);
      if (s.reasoningTokens) rows.push(["Tokens de razonamiento", formatTokens(s.reasoningTokens)]);
      if (s.countsTokens === false) rows.push(["", <span className="muted small">Ya contados en las llamadas al modelo de abajo.</span>]);
    }
    if (s.temperature != null) rows.push(["Temperatura", String(s.temperature)]);
    if (s.streaming != null) rows.push(["Respuesta en streaming", s.streaming ? "sí" : "no"]);
    rows.push(["Operación técnica", <code>{s.op}</code>]);
  }
  return (
    <section className="flex flex-col gap-3" aria-labelledby="step-detail">
      <h2 id="step-detail" className="panel-title flex items-center gap-2 pr-10">
        <span className={cn("rt-ico", `rt-k-${meta.tone}`)} aria-hidden="true">
          <Icon name={meta.icon} size={15} />
        </span>
        {node.group ? s.label : s.label}
      </h2>
      <KVTable mono={false} rows={rows} />
      {node.group && (
        <ul className="run-group-list">
          {node.group.map((g) => (
            <li key={g.spanId}>
              <code>{g.label}</code>
              <span className={cn("small", g.isFailure ? "perf-bad" : "muted")}>{formatMs(g.durationMs)}</span>
            </li>
          ))}
        </ul>
      )}
      {node.errors.length > 0 && <ErrorList org={org} errors={node.errors} />}
      <p className="muted small">Lo que se dijo en cada paso se ve en Trazabilidad, en el detalle del paso.</p>
      <div className="flex flex-wrap gap-2">
        <Link
          className={buttonVariants({ variant: "outline", size: "sm" })}
          to={`/${org}/traces/${run.traceId}?span=${node.group ? node.group[0].spanId : s.spanId}`}
        >
          <Icon name="navigation" size={14} /> Ver en la traza
        </Link>
        <Link className={buttonVariants({ variant: "ghost", size: "sm" })} to={`/${org}/${project}/ai`}>
          Volver a IA
        </Link>
      </div>
    </section>
  );
}

function ErrorList({ org, errors }: { org: string; errors: RunError[] }) {
  return (
    <ul className="perf-errors">
      {errors.map((e) => (
        <li key={e.eventId}>
          <LevelBadge level={e.level} />
          <Link to={`/${org}/${e.projectSlug}/issues/${e.issueId}`}>{e.title}</Link>
          <span className="muted small">
            <RelTime value={e.timestamp} />
          </span>
        </li>
      ))}
    </ul>
  );
}
