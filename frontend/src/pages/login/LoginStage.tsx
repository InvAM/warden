// Left side of the login: the Warden wordmark (no logo), a short film made in code that shows what Warden does
// ("Anatomía de una petición", FilmAnatomy.tsx) and the pitch.
import { useMemo, type PointerEvent } from "react";
import { AnimatePresence, motion } from "motion/react";
import { useReducedMotion } from "../../lib/motion";
import { ScaledCanvas, chapterAt, totalOf, useFilmClock } from "./film";
import { ANATOMY_CAPTIONS, ANATOMY_CHAPTERS, FilmAnatomy } from "./FilmAnatomy";
import "./login-stage.css";

export function LoginStage() {
  return (
    <section className="ls" aria-labelledby="login-title">
      <div className="ls-brand">
        <h1 id="login-title" className="ls-word">
          Warden
        </h1>
        <span className="ls-by">by Pattern</span>
      </div>

      <div className="ls-center">
        <Player />
      </div>

      <div className="ls-copy">
        <p className="ls-headline">Todo lo que pasa en tus aplicaciones, en un solo lugar.</p>
        <p className="ls-pitch">
          Errores, rendimiento, logs, servidores y agentes de IA, con los SDK de Sentry que ya usas y en un servidor propio.
        </p>
      </div>
    </section>
  );
}

function Player() {
  const reduced = useReducedMotion();
  const chapters = ANATOMY_CHAPTERS;
  const total = useMemo(() => totalOf(chapters), [chapters]);
  const clock = useFilmClock(total, reduced, "anatomy");
  const { index, start } = chapterAt(chapters, clock.t);

  const scrub = (e: PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    clock.seek(((e.clientX - r.left) / r.width) * total);
  };

  return (
    <figure className="ls-player">
      <div className="ls-screen">
        <ScaledCanvas>
          <FilmAnatomy t={clock.t} index={index} start={start} />
        </ScaledCanvas>
        <div className="ls-controls">
          <button
            type="button"
            className="ls-play"
            onClick={clock.playing ? clock.pause : clock.play}
            aria-label={clock.playing ? "Pausar video" : "Reproducir video"}
          >
            {clock.playing ? (
              <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                <rect x="3" y="2" width="3.5" height="12" rx="1" />
                <rect x="9.5" y="2" width="3.5" height="12" rx="1" />
              </svg>
            ) : (
              <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                <path d="M4 2.5v11l9.5-5.5z" />
              </svg>
            )}
          </button>
          <div
            className="ls-track"
            role="slider"
            tabIndex={0}
            aria-label="Momento del video"
            aria-valuemin={0}
            aria-valuemax={Math.round(total)}
            aria-valuenow={Math.round(clock.t)}
            aria-valuetext={chapters[index].label}
            onPointerDown={(e) => {
              e.currentTarget.setPointerCapture(e.pointerId);
              scrub(e);
            }}
            onPointerMove={(e) => e.buttons === 1 && scrub(e)}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight") clock.seek(clock.t + 1);
              if (e.key === "ArrowLeft") clock.seek(clock.t - 1);
              if (e.key === " ") {
                e.preventDefault();
                if (clock.playing) clock.pause();
                else clock.play();
              }
            }}
          >
            {chapters.map((c, i) => {
              const cStart = chapters.slice(0, i).reduce((s, x) => s + x.duration, 0);
              const fill = Math.min(1, Math.max(0, (clock.t - cStart) / c.duration));
              return (
                <span key={c.id} className="ls-seg" style={{ flexGrow: c.duration }}>
                  <i style={{ transform: `scaleX(${fill})` }} />
                </span>
              );
            })}
          </div>
        </div>
      </div>
      <div className="ls-chapters">
        {chapters.map((c, i) => {
          const cStart = chapters.slice(0, i).reduce((s, x) => s + x.duration, 0);
          return (
            <button key={c.id} type="button" aria-current={i === index ? "step" : undefined} onClick={() => clock.seek(cStart + 0.01)}>
              <span className="ls-chapter-n">{i + 1}</span>
              {c.label}
            </button>
          );
        })}
      </div>
      <figcaption className="ls-caption" aria-live="off">
        <AnimatePresence mode="wait" initial={false}>
          <motion.span
            key={index}
            initial={reduced ? false : { opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -6 }}
            transition={{ duration: 0.22 }}
          >
            {ANATOMY_CAPTIONS[index]}
          </motion.span>
        </AnimatePresence>
      </figcaption>
    </figure>
  );
}
