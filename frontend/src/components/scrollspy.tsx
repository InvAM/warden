/**
 * P5 / G8: scrollspy shared by the issue's event index (horizontal strip) and settings pages (vertical rail).
 * The window scrolls under main's sticky top bar (`[data-topbar]`), so every offset starts below it.
 */
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type RefObject } from "react";
import { prefersReducedMotion } from "../lib/motion";

export interface AnchorItem {
  id: string;
  label: string;
}

/** Height of the sticky top bar (0 when there is none, e.g. on the login page). */
export function topInset(): number {
  return document.querySelector<HTMLElement>("[data-topbar]")?.offsetHeight ?? 0;
}

/**
 * Id of the last section whose top has crossed `offset()` px from the top of the viewport.
 * At the very bottom of the page the last section wins, so short final sections can still light up.
 */
export function useScrollspy(ids: string[], offset: () => number = () => topInset() + 40): string | null {
  const [active, setActive] = useState<string | null>(null);
  const offsetRef = useRef(offset);
  offsetRef.current = offset;
  const key = ids.join("|");

  useEffect(() => {
    if (!ids.length) return;
    let raf = 0;
    const measure = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const limit = offsetRef.current();
        let current = ids[0];
        for (const id of ids) {
          const el = document.getElementById(id);
          if (el && el.getBoundingClientRect().top <= limit) current = id;
        }
        const atBottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
        if (atBottom && window.scrollY > 0) current = ids[ids.length - 1];
        setActive(current);
      });
    };
    measure();
    window.addEventListener("scroll", measure, { passive: true });
    window.addEventListener("resize", measure);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("scroll", measure);
      window.removeEventListener("resize", measure);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  return active;
}

/**
 * Smooth-scrolls to `id` leaving `gap` px above it (below the top bar; instant with reduced motion),
 * updates the hash quietly and moves focus to the section heading without a second jump.
 */
export function scrollToSection(id: string, gap = 16, updateHash = true) {
  const el = document.getElementById(id);
  if (!el) return;
  const top = el.getBoundingClientRect().top + window.scrollY - topInset() - gap;
  window.scrollTo({ top, behavior: prefersReducedMotion() ? "auto" : "smooth" });
  if (updateHash) history.replaceState(history.state, "", `#${id}`);
  const heading = el.querySelector<HTMLElement>("h2, h3") ?? el;
  if (!heading.hasAttribute("tabindex")) heading.setAttribute("tabindex", "-1");
  heading.focus({ preventScroll: true });
}

export interface AnchorNavProps {
  items: AnchorItem[];
  /** Accessible name of the <nav>. */
  label: string;
  /** "strip" = sticky horizontal chips (issue event); "rail" = vertical list with a sliding lamp (settings). */
  variant?: "strip" | "rail";
  className?: string;
  /** Pixels from the viewport top where a section counts as "current". Default: under the nav (strip) or top bar + 64. */
  offset?: number;
  navRef?: RefObject<HTMLElement | null>;
}

/** Anchor navigation with scrollspy, `aria-current="location"` on the visible section and smooth scrolling. */
export function AnchorNav({ items, label, variant = "rail", className = "", offset, navRef: externalRef }: AnchorNavProps) {
  const ownRef = useRef<HTMLElement>(null);
  const ref = externalRef ?? ownRef;
  const ids = items.map((i) => i.id);
  const navOffset = () =>
    offset ?? (variant === "strip" ? (ref.current?.getBoundingClientRect().bottom ?? 0) + 24 : topInset() + 64);
  const spied = useScrollspy(ids, navOffset);
  const [clicked, setClicked] = useState<string | null>(null);
  const active = clicked ?? spied;
  const [lamp, setLamp] = useState<{ y: number; h: number } | null>(null);

  // A click wins over the spy until the smooth scroll settles.
  useEffect(() => {
    if (!clicked) return;
    const done = () => setClicked(null);
    const t = window.setTimeout(done, 1200);
    window.addEventListener("scrollend", done, { once: true });
    return () => {
      window.clearTimeout(t);
      window.removeEventListener("scrollend", done);
    };
  }, [clicked]);

  useLayoutEffect(() => {
    const nav = ref.current;
    const link = nav?.querySelector<HTMLElement>(".anchor-link.is-active");
    if (!nav || !link) return setLamp(null);
    if (variant === "rail") {
      setLamp({ y: link.offsetTop, h: link.offsetHeight });
    } else {
      // Keep the active chip visible in the strip without touching the window scroll.
      const l = link.offsetLeft;
      const r = l + link.offsetWidth;
      if (l < nav.scrollLeft) nav.scrollLeft = l - 8;
      else if (r > nav.scrollLeft + nav.clientWidth) nav.scrollLeft = r - nav.clientWidth + 8;
    }
  }, [active, variant, ref]);

  const gap = () => (variant === "strip" ? (ref.current?.offsetHeight ?? 0) + 16 : 20);

  return (
    <nav className={`anchor-nav anchor-${variant} ${className}`} aria-label={label} ref={ref as RefObject<HTMLElement>}>
      {variant === "rail" && lamp && (
        <span className="anchor-lamp" style={{ "--y": `${lamp.y}px`, "--h": `${lamp.h}px` } as CSSProperties} aria-hidden="true" />
      )}
      <ul>
        {items.map((it) => {
          const on = active === it.id;
          return (
            <li key={it.id}>
              <a
                href={`#${it.id}`}
                className={`anchor-link${on ? " is-active" : ""}`}
                aria-current={on ? "location" : undefined}
                onClick={(e) => {
                  e.preventDefault();
                  setClicked(it.id);
                  scrollToSection(it.id, gap());
                }}
              >
                {it.label}
              </a>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
