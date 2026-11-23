import { useEffect, useImperativeHandle, useRef, useState, type Ref } from "react";
import type { Replayer as ReplayerType } from "@sentry/rrweb";
import "@sentry/rrweb/dist/style.css";
import { formatDuration, type RecordingEvent } from "./api";
import { Button } from "../../components/ui/button";
import { NativeSelect } from "../../components/ui/native-select";
import { CheckboxInput } from "../../components/ui/checkbox";

export interface PlayerHandle {
  /** Jump to an absolute time (epoch ms) of the recording. */
  seekTo: (epochMs: number) => void;
}

export interface PlayerMarker {
  epochMs: number;
  kind: "error" | "navigation";
  label: string;
}

interface Meta {
  startTime: number;
  totalTime: number;
}

const SPEEDS = [1, 2, 4, 8];

/** rrweb player (lazy-loaded with this module) scaled to the available width, with its own controls. */
export default function Player({
  events,
  markers,
  onTime,
  ref,
}: {
  events: RecordingEvent[];
  markers: PlayerMarker[];
  onTime?: (epochMs: number) => void;
  ref?: Ref<PlayerHandle>;
}) {
  const stageRef = useRef<HTMLDivElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const replayerRef = useRef<ReplayerType | null>(null);
  const sizeRef = useRef({ width: 1280, height: 800 });
  const [meta, setMeta] = useState<Meta | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const [current, setCurrent] = useState(0);
  const [speed, setSpeed] = useState(1);
  const [skipInactive, setSkipInactive] = useState(true);
  const onTimeRef = useRef(onTime);
  onTimeRef.current = onTime;

  const fit = () => {
    const stage = stageRef.current;
    const root = rootRef.current;
    if (!stage || !root) return;
    const { width, height } = sizeRef.current;
    const maxHeight = Math.max(240, Math.min(window.innerHeight * 0.62, 720));
    const scale = Math.min(stage.clientWidth / width, maxHeight / height, 1);
    root.style.transform = `scale(${scale})`;
    root.style.width = `${width}px`;
    root.style.height = `${height}px`;
    stage.style.height = `${Math.round(height * scale)}px`;
  };

  useEffect(() => {
    let cancelled = false;
    let replayer: ReplayerType | null = null;
    const playable = events.filter((ev) => ev.type !== 5).sort((a, b) => a.timestamp - b.timestamp);
    if (playable.length < 2 || !playable.some((ev) => ev.type === 2)) {
      setError("La grabación no tiene una captura inicial de la página y no se puede reproducir.");
      return;
    }
    import("@sentry/rrweb")
      .then(({ Replayer }) => {
        if (cancelled || !rootRef.current) return;
        rootRef.current.replaceChildren();
        const metaEvent = playable.find((ev) => ev.type === 4) as { data?: { width?: number; height?: number } } | undefined;
        if (metaEvent?.data?.width && metaEvent.data.height) {
          sizeRef.current = { width: metaEvent.data.width, height: metaEvent.data.height };
        }
        replayer = new Replayer(playable as never[], {
          root: rootRef.current,
          skipInactive: true,
          showWarning: false,
          mouseTail: false,
          UNSAFE_replayCanvas: false,
          // Recorded pages never run scripts here; also block their links and forms.
          insertStyleRules: ["a, button, input { pointer-events: none !important; }"],
        });
        replayerRef.current = replayer;
        replayer.on("resize", (dim) => {
          const { width, height } = dim as { width: number; height: number };
          sizeRef.current = { width, height };
          fit();
        });
        replayer.on("finish", () => setPlaying(false));
        const m = replayer.getMetaData();
        setMeta({ startTime: m.startTime, totalTime: m.totalTime });
        replayer.pause(0);
        fit();
      })
      .catch(() => setError("No se pudo cargar el reproductor."));
    return () => {
      cancelled = true;
      replayer?.destroy();
      replayerRef.current = null;
    };
  }, [events]);

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const observer = new ResizeObserver(() => fit());
    observer.observe(stage);
    return () => observer.disconnect();
  }, []);

  // Report the playback position while playing.
  useEffect(() => {
    if (!playing || !meta) return;
    let frame = 0;
    const tick = () => {
      const r = replayerRef.current;
      if (r) {
        const t = Math.min(r.getCurrentTime(), meta.totalTime);
        setCurrent(t);
        onTimeRef.current?.(meta.startTime + t);
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, meta]);

  useEffect(() => {
    replayerRef.current?.setConfig({ speed, skipInactive });
  }, [speed, skipInactive, meta]);

  const seek = (offset: number, keepPlaying = playing) => {
    const r = replayerRef.current;
    if (!r || !meta) return;
    const t = Math.max(0, Math.min(offset, meta.totalTime));
    if (keepPlaying) r.play(t);
    else r.pause(t);
    setCurrent(t);
    onTimeRef.current?.(meta.startTime + t);
  };

  useImperativeHandle(ref, () => ({
    seekTo: (epochMs: number) => {
      if (meta) seek(epochMs - meta.startTime);
    },
  }));

  const toggle = () => {
    const r = replayerRef.current;
    if (!r || !meta) return;
    if (playing) {
      r.pause();
      setPlaying(false);
    } else {
      r.play(current >= meta.totalTime ? 0 : current);
      setPlaying(true);
    }
  };

  if (error) {
    return (
      <div className="rp-player rp-player-empty" role="status">
        <p>{error}</p>
      </div>
    );
  }

  const total = meta?.totalTime ?? 0;
  return (
    <div className="rp-player">
      <div className="rp-stage" ref={stageRef} onClick={toggle}>
        <div className="rp-root" ref={rootRef} />
        {!meta && <div className="rp-stage-loading">Cargando reproductor…</div>}
      </div>
      <div className="rp-controls" role="group" aria-label="Controles de reproducción">
        <Button type="button" size="sm" className="rp-play" onClick={toggle} disabled={!meta} aria-label={playing ? "Pausar" : "Reproducir"}>
          {playing ? <PauseIcon /> : <PlayIcon />}
        </Button>
        <span className="rp-time mono">
          {formatDuration(current)} / {formatDuration(total)}
        </span>
        <div className="rp-scrub">
          <input
            type="range"
            min={0}
            max={Math.max(1, total)}
            step={100}
            value={current}
            disabled={!meta}
            aria-label="Posición de la grabación"
            onChange={(ev) => seek(Number(ev.target.value))}
          />
          {meta &&
            total > 0 &&
            markers.map((m, i) => {
              // The last rrweb event may come slightly before an error captured at the end of the session.
              const offset = Math.min(m.epochMs - meta.startTime, total);
              if (offset < -1000 || m.epochMs - meta.startTime > total + 5000) return null;
              return (
                <button
                  type="button"
                  key={i}
                  className={`rp-marker rp-marker-${m.kind}`}
                  style={{ left: `${(Math.max(0, offset) / total) * 100}%` }}
                  title={`${formatDuration(offset)} · ${m.label}`}
                  aria-label={`Ir a ${m.label} (${formatDuration(offset)})`}
                  onClick={() => seek(Math.max(0, offset))}
                />
              );
            })}
        </div>
        <label className="rp-speed">
          <span className="sr-only">Velocidad</span>
          <NativeSelect size="sm" value={speed} onChange={(ev) => setSpeed(Number(ev.target.value))}>
            {SPEEDS.map((s) => (
              <option key={s} value={s}>
                {s}×
              </option>
            ))}
          </NativeSelect>
        </label>
        <label className="rp-skip small">
          <CheckboxInput checked={skipInactive} onChange={(ev) => setSkipInactive(ev.target.checked)} /> Saltar inactividad
        </label>
      </div>
    </div>
  );
}

function PlayIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true" fill="currentColor">
      <path d="M7 4.5v15a1 1 0 0 0 1.5.86l12-7.5a1 1 0 0 0 0-1.72l-12-7.5A1 1 0 0 0 7 4.5Z" />
    </svg>
  );
}

function PauseIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true" fill="currentColor">
      <rect x="6" y="4" width="4" height="16" rx="1" />
      <rect x="14" y="4" width="4" height="16" rx="1" />
    </svg>
  );
}
