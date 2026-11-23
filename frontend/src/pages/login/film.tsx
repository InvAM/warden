// A tiny "video" engine for the login films: one deterministic clock (so the film can be paused, scrubbed and jump
// between chapters like a real video), a fixed 640×400 canvas scaled to its box, and an animated cursor.
// Scenes are pure functions of time: what is on screen at second 7.3 is always the same frame.
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { motion } from "motion/react";

export const FILM_W = 640;
export const FILM_H = 400;

export interface Chapter {
  id: string;
  label: string;
  /** Seconds. */
  duration: number;
}

/** 0..1 progress of `t` between `a` and `b` (seconds), clamped. */
export const seg = (t: number, a: number, b: number) => (b <= a ? (t >= b ? 1 : 0) : Math.min(1, Math.max(0, (t - a) / (b - a))));
export const easeOut = (p: number) => 1 - (1 - p) ** 3;
export const easeInOut = (p: number) => (p < 0.5 ? 4 * p * p * p : 1 - (-2 * p + 2) ** 3 / 2);
export const lerp = (a: number, b: number, p: number) => a + (b - a) * p;
/** Spring-ish overshoot for things that pop in. */
export const backOut = (p: number) => {
  const c = 1.6;
  return 1 + (c + 1) * (p - 1) ** 3 + c * (p - 1) ** 2;
};
/** Fade + rise for an element appearing at `at` (seconds). */
export function enter(t: number, at: number, dur = 0.45, dy = 10): CSSProperties {
  const p = easeOut(seg(t, at, at + dur));
  return { opacity: p, transform: `translateY(${(1 - p) * dy}px)` };
}

export function totalOf(chapters: Chapter[]) {
  return chapters.reduce((s, c) => s + c.duration, 0);
}

export function chapterAt(chapters: Chapter[], t: number): { index: number; start: number } {
  let start = 0;
  for (let i = 0; i < chapters.length; i++) {
    if (t < start + chapters[i].duration || i === chapters.length - 1) return { index: i, start };
    start += chapters[i].duration;
  }
  return { index: 0, start: 0 };
}

export interface FilmClock {
  t: number;
  playing: boolean;
  play: () => void;
  pause: () => void;
  seek: (t: number) => void;
}

/** Looping clock. Starts paused with reduced motion; pauses while the tab is hidden. */
export function useFilmClock(total: number, reduced: boolean, resetKey: unknown): FilmClock {
  const [t, setT] = useState(reduced ? total * 0.45 : 0);
  const [playing, setPlaying] = useState(!reduced);
  const [hidden, setHidden] = useState(typeof document !== "undefined" && document.hidden);
  useEffect(() => {
    setT(reduced ? total * 0.45 : 0);
    setPlaying(!reduced);
  }, [resetKey, reduced, total]);

  useEffect(() => {
    const on = () => setHidden(document.hidden);
    document.addEventListener("visibilitychange", on);
    return () => document.removeEventListener("visibilitychange", on);
  }, []);

  useEffect(() => {
    if (!playing || hidden) return;
    let last = performance.now();
    let frame = 0;
    const tick = (now: number) => {
      const dt = Math.min(0.25, (now - last) / 1000);
      last = now;
      setT((prev) => (prev + dt) % total);
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, hidden, total]);

  return {
    t,
    playing,
    play: () => setPlaying(true),
    pause: () => setPlaying(false),
    seek: (v) => setT(Math.max(0, Math.min(total - 0.001, v))),
  };
}

/** Renders the 640×400 canvas scaled to the width of its box (keeps the film pixel-identical at any size). */
export function ScaledCanvas({ children, className = "" }: { children: ReactNode; className?: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [scale, setScale] = useState(1);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const fit = () => setScale(el.clientWidth / FILM_W);
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return (
    <div ref={box} className={`film-box ${className}`} style={{ aspectRatio: `${FILM_W} / ${FILM_H}` }}>
      <div className="film-canvas" style={{ width: FILM_W, height: FILM_H, transform: `scale(${scale})` }}>
        {children}
      </div>
    </div>
  );
}

export interface CursorKey {
  /** Seconds. */
  at: number;
  x: number;
  y: number;
  click?: boolean;
}

/** Arrow cursor gliding between keyframes (ease in-out), with a ripple on clicks. Hidden before the first key. */
export function Cursor({ t, keys }: { t: number; keys: CursorKey[] }) {
  if (!keys.length || t < keys[0].at - 0.3) return null;
  let x = keys[0].x;
  let y = keys[0].y;
  for (let i = 1; i < keys.length; i++) {
    const a = keys[i - 1];
    const b = keys[i];
    if (t >= b.at) {
      x = b.x;
      y = b.y;
      continue;
    }
    if (t >= a.at) {
      // Leave a short dwell at each key, then travel.
      const p = easeInOut(seg(t, a.at + 0.15, b.at));
      // A slight arc reads as a human hand rather than a robot line.
      const arc = Math.sin(p * Math.PI) * Math.min(28, Math.hypot(b.x - a.x, b.y - a.y) * 0.12);
      x = lerp(a.x, b.x, p);
      y = lerp(a.y, b.y, p) - arc;
    }
    break;
  }
  const clicks = keys.filter((k) => k.click && t >= k.at && t < k.at + 0.5);
  const pressed = keys.some((k) => k.click && t >= k.at - 0.06 && t < k.at + 0.12);
  const appear = seg(t, keys[0].at - 0.3, keys[0].at);
  return (
    <>
      {clicks.map((k) => {
        const p = seg(t, k.at, k.at + 0.5);
        return (
          <span
            key={k.at}
            className="film-ripple"
            style={{ left: k.x, top: k.y, opacity: 1 - p, transform: `translate(-50%, -50%) scale(${0.4 + p * 1.6})` }}
          />
        );
      })}
      <svg
        className="film-cursor"
        width="18"
        height="22"
        viewBox="0 0 18 22"
        style={{ left: x, top: y, opacity: appear, transform: `scale(${pressed ? 0.86 : 1})` }}
        aria-hidden="true"
      >
        <path d="M1 1 L1 17 L5.2 13.2 L8.1 20 L11 18.8 L8.2 12.2 L14 12.2 Z" fill="#fff" stroke="#0e1218" strokeWidth="1.4" strokeLinejoin="round" />
      </svg>
    </>
  );
}

/** Characters of `text` typed between `a` and `b` seconds. */
export function typed(text: string, t: number, a: number, b: number): string {
  return text.slice(0, Math.round(text.length * seg(t, a, b)));
}

/** A number counting up between two moments. */
export function countUp(t: number, a: number, b: number, from: number, to: number): number {
  return Math.round(lerp(from, to, easeOut(seg(t, a, b))));
}

/** Blinking text caret (steady while typing). */
export function Caret({ t, typing }: { t: number; typing: boolean }) {
  const on = typing || Math.floor(t * 2) % 2 === 0;
  return <span className="film-caret" style={{ opacity: on ? 1 : 0 }} />;
}

/** Pops `children` in with a spring the first time it renders inside a chapter (motion handles the physics). */
export function Pop({ children, className = "", style }: { children: ReactNode; className?: string; style?: CSSProperties }) {
  return (
    <motion.div
      className={className}
      style={style}
      initial={{ opacity: 0, scale: 0.92, y: 8 }}
      animate={{ opacity: 1, scale: 1, y: 0 }}
      transition={{ type: "spring", stiffness: 380, damping: 26 }}
    >
      {children}
    </motion.div>
  );
}
