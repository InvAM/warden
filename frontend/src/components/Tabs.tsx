import { useRef, type KeyboardEvent, type ReactNode } from "react";
import { useEdgeFade } from "../lib/hooks";

export interface TabDef<T extends string> {
  id: T;
  label: ReactNode;
  count?: number | null;
}

interface TabsProps<T extends string> {
  tabs: TabDef<T>[];
  value: T;
  onChange: (v: T) => void;
  label: string;
  /** id prefix used for aria-controls / ids. */
  idPrefix: string;
  variant?: "underline" | "segmented";
  className?: string;
}

/** WAI-ARIA tablist with roving tabindex and arrow-key navigation. */
export function Tabs<T extends string>({ tabs, value, onChange, label, idPrefix, variant = "underline", className = "" }: TabsProps<T>) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const strip = useEdgeFade<HTMLDivElement>();
  const onKey = (e: KeyboardEvent, i: number) => {
    let next = -1;
    if (e.key === "ArrowRight") next = (i + 1) % tabs.length;
    else if (e.key === "ArrowLeft") next = (i - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = tabs.length - 1;
    if (next >= 0) {
      e.preventDefault();
      refs.current[next]?.focus();
      onChange(tabs[next].id);
    }
  };
  return (
    <div className={`tabs tabs-${variant} ${className}`} role="tablist" aria-label={label} ref={strip}>
      {tabs.map((t, i) => {
        const selected = t.id === value;
        return (
          <button
            key={t.id}
            ref={(el) => {
              refs.current[i] = el;
            }}
            type="button"
            role="tab"
            id={`${idPrefix}-tab-${t.id}`}
            aria-selected={selected}
            aria-controls={`${idPrefix}-panel`}
            tabIndex={selected ? 0 : -1}
            className={`tab${selected ? " is-selected" : ""}`}
            onClick={() => onChange(t.id)}
            onKeyDown={(e) => onKey(e, i)}
          >
            {t.label}
            {t.count !== undefined && t.count !== null && <span className="tab-count">{t.count}</span>}
          </button>
        );
      })}
    </div>
  );
}
