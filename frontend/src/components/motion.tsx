/**
 * G9 / P4: small motion primitives. Every effect here explains a change of state and stays under ~300 ms;
 * with `prefers-reduced-motion` they collapse to a short fade (see the reduced-motion block in index.css).
 */
import { useEffect, useRef, useState, type CSSProperties, type ElementType, type ReactNode } from "react";

/** Max items that get their own delay in a stagger. The rest arrive with the 10th. */
export const STAGGER_MAX = 10;

/**
 * Inline style for item `i` of a staggered list. Pair it with the `stagger-item` class
 * (or put the items inside a `.stagger` container, which does it by itself for direct children).
 */
export function staggerStyle(i: number, style?: CSSProperties): CSSProperties {
  return { ...style, ["--i" as string]: Math.min(i, STAGGER_MAX - 1) } as CSSProperties;
}

/**
 * Wrapper whose direct children rise in with a short cascade (first 10 only, 24 ms apart).
 * Children animate when they mount, so new rows after a reload cascade again; kept rows do not.
 */
export function Stagger({ as: Tag = "div", className = "", children, ...rest }: { as?: ElementType; className?: string; children: ReactNode } & Record<string, unknown>) {
  return (
    <Tag className={`stagger ${className}`} {...rest}>
      {children}
    </Tag>
  );
}

/**
 * Skeleton → content cross-fade. While `loading` shows `skeleton`; when the content arrives it fades in,
 * but only if the skeleton was actually on screen (cached data appears instantly, no animation).
 */
export function LoadSwap({
  loading,
  skeleton,
  children,
  className = "",
}: {
  loading: boolean;
  skeleton: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  const shown = useRef(false);
  if (loading) {
    shown.current = true;
    return <div className={`load-swap is-loading ${className}`}>{skeleton}</div>;
  }
  return <div className={`load-swap${shown.current ? " is-revealed" : ""} ${className}`}>{children}</div>;
}

/** Same as LoadSwap's reveal, for content you already gate yourself: fades in on mount. */
export function Reveal({ as: Tag = "div", className = "", children }: { as?: ElementType; className?: string; children: ReactNode }) {
  return <Tag className={`reveal-in ${className}`}>{children}</Tag>;
}

/**
 * P4: a number that rolls when it changes (up = comes from below, down = from above) and glows for a moment.
 * Screen readers just get the new value.
 */
export function AnimatedCount({
  value,
  format = (n: number) => String(n),
  className = "",
}: {
  value: number;
  format?: (n: number) => string;
  className?: string;
}) {
  const prev = useRef(value);
  const [change, setChange] = useState<{ dir: "up" | "down"; key: number } | null>(null);
  useEffect(() => {
    if (value === prev.current) return;
    const dir = value > prev.current ? "up" : "down";
    prev.current = value;
    setChange((c) => ({ dir, key: (c?.key ?? 0) + 1 }));
  }, [value]);
  return (
    <span className={`anim-count ${className}`}>
      <span key={change?.key ?? 0} className={`anim-count-v${change ? ` is-${change.dir}` : ""}`}>
        {format(value)}
      </span>
    </span>
  );
}

/**
 * Briefly true after `value` changes (not on mount). Drives one-off highlights such as the
 * LiveSummary term flash or a "just saved" glow.
 */
export function useFlashOnChange(value: unknown, ms = 1200): boolean {
  const first = useRef(true);
  const [on, setOn] = useState(false);
  const key = typeof value === "object" ? JSON.stringify(value) : value;
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    setOn(true);
    const t = window.setTimeout(() => setOn(false), ms);
    return () => window.clearTimeout(t);
  }, [key, ms]);
  return on;
}

/** Lighthouse beam sweeping around an icon: "we are looking for it". Static under reduced motion. */
export function BeamSearch({ size = 56, children, className = "" }: { size?: number; children?: ReactNode; className?: string }) {
  return (
    <span className={`beam-search ${className}`} style={{ width: size, height: size }} aria-hidden="true">
      <span className="beam-search-cone" />
      <span className="beam-search-core">{children}</span>
    </span>
  );
}
