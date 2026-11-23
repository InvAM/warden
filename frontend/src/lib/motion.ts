import { useEffect, useState } from "react";

const RM = "(prefers-reduced-motion: reduce)";

export function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && !!window.matchMedia?.(RM).matches;
}

/** Live `prefers-reduced-motion` flag. */
export function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(prefersReducedMotion);
  useEffect(() => {
    const mq = window.matchMedia?.(RM);
    if (!mq) return;
    const fn = (e: MediaQueryListEvent) => setReduced(e.matches);
    mq.addEventListener("change", fn);
    return () => mq.removeEventListener("change", fn);
  }, []);
  return reduced;
}

export const wait = (ms: number) => new Promise<void>((r) => window.setTimeout(r, ms));

// ---------------------------------------------------------------- Login → shell hand-off

let loggedInAt = 0;

/** Called by the login page right before navigating into the app. */
export function markJustLoggedIn() {
  loggedInAt = Date.now();
}

/** True for the first shell mount right after a login (drives the entrance animation). */
export function justLoggedIn(): boolean {
  return Date.now() - loggedInAt < 2500;
}

export function clearJustLoggedIn() {
  loggedInAt = 0;
}
