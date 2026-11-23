import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, errorMessage } from "../api";

export interface AsyncState<T> {
  data: T | undefined;
  error: string | null;
  /** HTTP status of the last error, when it came from the API. */
  errorStatus: number | null;
  loading: boolean;
  reload: () => void;
  setData: (updater: T | ((prev: T | undefined) => T)) => void;
}

/** Loads data with `fn` whenever `deps` change. Ignores stale responses. */
export function useAsync<T>(fn: () => Promise<T>, deps: unknown[]): AsyncState<T> {
  const [data, setDataState] = useState<T | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const seq = useRef(0);
  const fnRef = useRef(fn);
  fnRef.current = fn;

  useEffect(() => {
    const id = ++seq.current;
    setLoading(true);
    setError(null);
    setErrorStatus(null);
    fnRef.current().then(
      (d) => {
        if (id !== seq.current) return;
        setDataState(d);
        setLoading(false);
      },
      (err: unknown) => {
        if (id !== seq.current) return;
        if (err instanceof Error && err.name === "AbortError") return;
        setError(errorMessage(err));
        setErrorStatus(err instanceof ApiError ? err.status : null);
        setLoading(false);
      },
    );
  }, [...deps, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const setData = useCallback((updater: T | ((prev: T | undefined) => T)) => {
    setDataState((prev) =>
      typeof updater === "function" ? (updater as (p: T | undefined) => T)(prev) : updater,
    );
  }, []);

  return { data, error, errorStatus, loading, reload, setData };
}

/**
 * For a sideways scroller (tab strips): sets `data-fade="start" | "end" | "both"` on it while content is hidden
 * past that edge, and removes it when everything fits. The fade itself is CSS (styles/index.css).
 */
export function useEdgeFade<T extends HTMLElement>(given?: React.RefObject<T | null>) {
  const own = useRef<T>(null);
  const ref = given ?? own;
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => {
      const start = el.scrollLeft > 2;
      const end = el.scrollLeft + el.clientWidth < el.scrollWidth - 2;
      const fade = start && end ? "both" : start ? "start" : end ? "end" : "";
      if (fade) el.dataset.fade = fade;
      else delete el.dataset.fade;
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => {
      el.removeEventListener("scroll", update);
      observer.disconnect();
    };
  }, [ref]);
  return ref;
}

export function useDebounced<T>(value: T, ms = 350): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = window.setTimeout(() => setV(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function useDocumentTitle(title: string | null | undefined) {
  useEffect(() => {
    document.title = title ? `${title} · Warden` : "Warden · Pattern";
  }, [title]);
}
