/**
 * P4: form feedback primitives.
 * - useUnsavedChanges: blocks in-app navigation (and tab close) while a form is dirty, with a confirm dialog.
 * - SaveBar: sticky bar that slides up only while the form is dirty: "Cambios sin guardar · Descartar · Guardar".
 * - LiveSummary + SummaryTerm: a natural-language summary of what the form will do, flashing the part that changed.
 * - FormWithSummary: two-column layout (form | sticky summary) that stacks on narrow screens.
 * - CreateBar: the "Crear …" action of a new-item form, pinned to the bottom of the viewport once the
 *   summary column stacks (< 1100px), so the primary action never ends up below everything.
 * SaveBar and CreateBar render nothing for read-only roles (viewers, Pattern supervisors).
 */
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useBlocker, type BlockerFunction } from "react-router-dom";
import { useConfirm } from "./feedback";
import { Spinner } from "./ui";
import { Button } from "./ui/button";
import { Icon } from "./Icon";
import { useFlashOnChange } from "./motion";
import { useCanWrite } from "../session";
import { cn } from "../lib/cn";

export const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
export const MOD_LABEL = IS_MAC ? "⌘" : "Ctrl";

// ---------------------------------------------------------------- useUnsavedChanges

export interface UnsavedChanges {
  /**
   * Let the next navigation through even though the form still looks dirty (call it right before
   * navigating after a successful save, when the new "clean" state has not rendered yet).
   */
  release: () => void;
}

/**
 * While `dirty`, leaving the page asks "¿Salir sin guardar?" (in-app links, back/forward) and the browser
 * warns on reload / tab close. Hash-only and query-only changes (tabs, anchors on the same page) are never
 * blocked. Only one form per page should use it (React Router supports one active blocker).
 */
export function useUnsavedChanges(dirty: boolean, { what = "este formulario" }: { what?: string } = {}): UnsavedChanges {
  const confirm = useConfirm();
  const dirtyRef = useRef(dirty);
  const released = useRef(false);
  dirtyRef.current = dirty;
  if (!dirty) released.current = false;

  const shouldBlock = useCallback<BlockerFunction>(
    ({ currentLocation, nextLocation }) =>
      dirtyRef.current && !released.current && currentLocation.pathname !== nextLocation.pathname,
    [],
  );
  const blocker = useBlocker(shouldBlock);

  useEffect(() => {
    if (blocker.state !== "blocked") return;
    let alive = true;
    void confirm({
      title: "¿Salir sin guardar?",
      body: `Tienes cambios sin guardar en ${what}. Si sales ahora, se perderán.`,
      confirmLabel: "Salir sin guardar",
      cancelLabel: "Seguir editando",
      danger: true,
    }).then((ok) => {
      if (!alive) return;
      if (ok) blocker.proceed?.();
      else blocker.reset?.();
    });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [blocker.state]);

  useEffect(() => {
    if (!dirty) return;
    const onUnload = (e: BeforeUnloadEvent) => {
      if (released.current) return;
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", onUnload);
    return () => window.removeEventListener("beforeunload", onUnload);
  }, [dirty]);

  const release = useCallback(() => {
    released.current = true;
  }, []);
  return { release };
}

// ---------------------------------------------------------------- SaveBar

/** Keeps something mounted for `ms` after `show` turns false, so it can animate out. */
export function usePresence(show: boolean, ms = 180): { mounted: boolean; leaving: boolean } {
  const [mounted, setMounted] = useState(show);
  useEffect(() => {
    if (show) {
      setMounted(true);
      return;
    }
    const t = window.setTimeout(() => setMounted(false), ms);
    return () => window.clearTimeout(t);
  }, [show, ms]);
  return { mounted: show || mounted, leaving: !show && mounted };
}

export interface SaveBarProps {
  /** Shown only while true. */
  dirty: boolean;
  /** The form to submit (its `id`). Alternatively pass `onSave`. */
  formId?: string;
  onSave?: () => void;
  onDiscard: () => void;
  busy?: boolean;
  /** False while the form is invalid: Guardar stays disabled. */
  canSave?: boolean;
  message?: ReactNode;
  saveLabel?: string;
  discardLabel?: string;
  /** Error from the last save attempt, shown in the bar. */
  error?: string | null;
}

const barGhost = "text-[#d5dde5] hover:bg-[#1b222c] hover:text-white focus-visible:ring-offset-[var(--ink)]";

/**
 * Sticky "Cambios sin guardar · Descartar · Guardar" bar. Render it inside (or right after) the form so it
 * follows the fields in tab order; it is fixed to the bottom of the viewport and slides up while `dirty`.
 * ⌘/Ctrl+S saves while it is visible.
 */
export function SaveBar({
  dirty,
  formId,
  onSave,
  onDiscard,
  busy = false,
  canSave = true,
  message = "Cambios sin guardar",
  saveLabel = "Guardar",
  discardLabel = "Descartar",
  error,
}: SaveBarProps) {
  const canWrite = useCanWrite();
  const { mounted, leaving } = usePresence(dirty && canWrite);
  const saveRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!dirty || !canWrite) return;
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "s") {
        e.preventDefault();
        if (!busy && canSave) saveRef.current?.click();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [dirty, busy, canSave, canWrite]);

  if (!mounted) return null;
  return (
    <div className={`save-bar${leaving ? " is-leaving" : ""}`} role="region" aria-label="Cambios sin guardar">
      <div className="save-bar-inner">
        <span className="save-bar-dot" aria-hidden="true" />
        <span className="save-bar-msg" role="status">
          {error ? (
            <span className="save-bar-error">
              <Icon name="alert" size={14} /> {error}
            </span>
          ) : (
            message
          )}
        </span>
        <div className="save-bar-actions">
          <Button type="button" variant="ghost" size="sm" className={barGhost} onClick={onDiscard} disabled={busy || leaving}>
            {discardLabel}
          </Button>
          <Button
            ref={saveRef}
            type={formId ? "submit" : "button"}
            form={formId}
            size="sm"
            className="focus-visible:ring-offset-[var(--ink)]"
            onClick={formId ? undefined : onSave}
            disabled={busy || !canSave || leaving}
            aria-keyshortcuts={IS_MAC ? "Meta+S" : "Control+S"}
            title={`${saveLabel} (${MOD_LABEL}+S)`}
          >
            {busy && <Spinner size={14} />} {saveLabel}
          </Button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- CreateBar

export interface CreateBarProps {
  /** The form to submit (its `id`). */
  formId: string;
  label: ReactNode;
  busy?: boolean;
  /** False while the form cannot be submitted yet (the button stays disabled). */
  canSubmit?: boolean;
  /** "Lista para crear" / "Falta: …". */
  message?: ReactNode;
  /** Green dot (ready) or amber (something missing). */
  ready?: boolean;
  /** Where "Cancelar" goes. Omit to hide it. */
  cancelTo?: string;
  error?: string | null;
}

/**
 * The primary action of a "new …" form, reachable at every width. It uses the SaveBar look, but it is
 * only shown below 1100px, where FormWithSummary stacks and the in-flow "Crear …" button falls to the very
 * bottom. Mark that in-flow button (or its wrapper) with `create-actions-wide` so it hides at those widths
 * and there is exactly one primary action on screen (and in the accessibility tree).
 */
export function CreateBar({ formId, label, busy = false, canSubmit = true, message, ready, cancelTo, error }: CreateBarProps) {
  if (!useCanWrite()) return null;
  return (
    <>
      <div className="create-bar-spacer" aria-hidden="true" />
      <div className="save-bar create-bar" role="region" aria-label="Acciones del formulario">
        <div className="save-bar-inner">
          <span className={`save-bar-dot${ready ? " is-ready" : ""}`} aria-hidden="true" />
          <span className="save-bar-msg" role="status">
            {error ? (
              <span className="save-bar-error">
                <Icon name="alert" size={14} /> {error}
              </span>
            ) : (
              message
            )}
          </span>
          <div className="save-bar-actions">
            {cancelTo && (
              <Button asChild variant="ghost" size="sm" className={barGhost}>
                <Link to={cancelTo}>Cancelar</Link>
              </Button>
            )}
            <Button type="submit" form={formId} size="sm" className="focus-visible:ring-offset-[var(--ink)]" disabled={busy || !canSubmit}>
              {busy && <Spinner size={14} />} {label}
            </Button>
          </div>
        </div>
      </div>
    </>
  );
}

// ---------------------------------------------------------------- LiveSummary

/**
 * A term inside a LiveSummary sentence. It flashes when `value` changes, so the eye lands on what moved.
 * `children` defaults to `String(value)`.
 */
export function SummaryTerm({
  value,
  children,
  muted = false,
  warn = false,
}: {
  value: unknown;
  children?: ReactNode;
  muted?: boolean;
  /** Something the user probably did not mean (e.g. "nadie recibirá avisos"). */
  warn?: boolean;
}) {
  const flash = useFlashOnChange(value);
  return (
    <strong className={cn("summary-term", flash && "is-changed", muted && "is-muted", warn && "is-warn")}>
      {children ?? String(value ?? "")}
    </strong>
  );
}

/**
 * Natural-language summary of a form: "Te avisaremos por <SummaryTerm>correo</SummaryTerm> cuando…".
 * Sticky when placed in FormWithSummary's side column. Set `announce` to read updates aloud (off by default,
 * typing would be noisy).
 */
export function LiveSummary({
  title = "Resumen",
  children,
  footer,
  announce = false,
  className = "",
}: {
  title?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  announce?: boolean;
  className?: string;
}) {
  return (
    <aside className={`live-summary ${className}`} aria-label={typeof title === "string" ? title : "Resumen"}>
      <h3 className="live-summary-title">
        <Icon name="sparkles" size={14} /> {title}
      </h3>
      <div className="live-summary-body" aria-live={announce ? "polite" : undefined}>
        {children}
      </div>
      {footer && <div className="live-summary-foot">{footer}</div>}
    </aside>
  );
}

/** Two columns: the form and a sticky LiveSummary. Stacks (summary last) under ~1100px. */
export function FormWithSummary({ children, summary, className = "" }: { children: ReactNode; summary: ReactNode; className?: string }) {
  return (
    <div className={`form-summary-layout ${className}`}>
      <div className="form-summary-main">{children}</div>
      <div className="form-summary-side">{summary}</div>
    </div>
  );
}

/** R5: small amber dot for a tab label while that tab holds unsaved edits. */
export function DirtyDot({ label = "Cambios sin guardar" }: { label?: string }) {
  return (
    <span className="tab-dirty-dot" role="img" aria-label={label} title={label} />
  );
}
