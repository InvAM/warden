import { createContext, useCallback, useContext, useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { Icon } from "./Icon";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog";
import { cn } from "../lib/cn";

// ---------------------------------------------------------------- Toasts

type ToastKind = "success" | "error" | "info";

export interface ToastAction {
  label: string;
  onClick: () => void;
}

export interface ToastOptions {
  /**
   * P1: e.g. `{ label: "Deshacer", onClick }`. The toast then stays `UNDO_MS` (paused while hovered or focused)
   * and shows a countdown bar. While it is on screen, Ctrl/⌘+Z or `u` (outside text fields and dialogs) runs the
   * action of the newest toast that has one.
   */
  action?: ToastAction;
  /** Override the time on screen, in ms. */
  duration?: number;
}

interface Toast {
  id: number;
  kind: ToastKind;
  message: string;
  action?: ToastAction;
  duration: number;
}

export interface ToastApi {
  success: (m: string, opts?: ToastOptions) => void;
  error: (m: string, opts?: ToastOptions) => void;
  info: (m: string, opts?: ToastOptions) => void;
}

const ToastCtx = createContext<ToastApi | null>(null);

/** P1: undo window. */
export const UNDO_MS = 8000;

/** True when keyboard shortcuts must not fire: typing in a field, or a dialog/palette is open. */
export function isTypingOrModal(target: EventTarget | null): boolean {
  const inText =
    target instanceof Element && !!target.closest("input, textarea, select, [contenteditable=''], [contenteditable='true']");
  return inText || !!document.querySelector('[role="dialog"][data-state="open"], [role="alertdialog"][data-state="open"], dialog[open]');
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const seq = useRef(0);

  const dismiss = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), []);
  const push = useCallback((kind: ToastKind, message: string, opts?: ToastOptions) => {
    const id = ++seq.current;
    const duration = opts?.duration ?? (opts?.action ? UNDO_MS : kind === "error" ? 7000 : 4000);
    setToasts((t) => [...t.slice(-3), { id, kind, message, action: opts?.action, duration }]);
  }, []);

  // P1: Ctrl/⌘+Z or `u` undoes the newest toast that offers an action.
  const toastsRef = useRef(toasts);
  toastsRef.current = toasts;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.altKey || e.repeat) return;
      const mod = e.ctrlKey || e.metaKey;
      const isUndo = (mod && !e.shiftKey && e.key.toLowerCase() === "z") || (!mod && !e.shiftKey && e.key === "u");
      if (!isUndo || isTypingOrModal(e.target)) return;
      const last = [...toastsRef.current].reverse().find((t) => t.action);
      if (!last) return;
      e.preventDefault();
      last.action!.onClick();
      dismiss(last.id);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [dismiss]);

  const [apiValue] = useState<ToastApi>(() => ({
    success: (m, o) => push("success", m, o),
    error: (m, o) => push("error", m, o),
    info: (m, o) => push("info", m, o),
  }));

  return (
    <ToastCtx.Provider value={apiValue}>
      {children}
      <div className="toasts" aria-live="polite" aria-relevant="additions">
        {toasts.map((t) => (
          <ToastItem key={t.id} toast={t} onDismiss={dismiss} />
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

function ToastItem({ toast: t, onDismiss }: { toast: Toast; onDismiss: (id: number) => void }) {
  const [paused, setPaused] = useState(false);
  const remaining = useRef(t.duration);
  const startedAt = useRef(0);

  useEffect(() => {
    if (paused) return;
    startedAt.current = Date.now();
    const id = window.setTimeout(() => onDismiss(t.id), remaining.current);
    return () => {
      window.clearTimeout(id);
      remaining.current -= Date.now() - startedAt.current;
    };
  }, [paused, onDismiss, t.id]);

  return (
    <div
      className={`toast toast-${t.kind}${t.action ? " has-action" : ""}${paused ? " is-paused" : ""}`}
      role={t.kind === "error" ? "alert" : "status"}
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) setPaused(false);
      }}
      style={{ "--toast-ms": `${t.duration}ms` } as CSSProperties}
    >
      <Icon name={t.kind === "success" ? "check" : t.kind === "error" ? "alert" : "dot"} size={16} />
      <span className="toast-msg">{t.message}</span>
      {t.action && (
        <button
          type="button"
          className="toast-action"
          aria-keyshortcuts="Control+Z u"
          title={`${t.action.label} (Ctrl+Z o U)`}
          onClick={() => {
            t.action!.onClick();
            onDismiss(t.id);
          }}
        >
          <Icon name="undo" size={14} /> {t.action.label}
          <kbd className="toast-kbd" aria-hidden="true">
            U
          </kbd>
        </button>
      )}
      <button type="button" className="toast-close" onClick={() => onDismiss(t.id)} aria-label="Cerrar aviso">
        <Icon name="x" size={14} />
      </button>
      {t.action && <span className="toast-timer" aria-hidden="true" />}
    </div>
  );
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastCtx);
  if (!ctx) throw new Error("useToast outside ToastProvider");
  return ctx;
}

// ---------------------------------------------------------------- Confirm dialog

export interface ConfirmOptions {
  title: string;
  body?: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  /** Destructive: red confirm button, warning icon, and Cancel takes the initial focus (a stray Enter keeps things as they are). */
  danger?: boolean;
  /** When set, the user must type this text (case-sensitive) to enable the confirm button. */
  requireText?: string;
}

type ConfirmFn = (opts: ConfirmOptions) => Promise<boolean>;
const ConfirmCtx = createContext<ConfirmFn | null>(null);

/**
 * P2: one app-wide confirm dialog on shadcn's Dialog (Radix: focus trap, Esc, focus returns to the trigger).
 * Initial focus: the type-to-confirm field, else Cancel when destructive, else the confirm button.
 */
export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [opts, setOpts] = useState<ConfirmOptions | null>(null);
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const resolver = useRef<((v: boolean) => void) | null>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const okRef = useRef<HTMLButtonElement>(null);
  const typeRef = useRef<HTMLInputElement>(null);
  // There is no Radix trigger (confirm() is called from code), so focus goes back by hand to where it was.
  const restoreFocus = useRef<HTMLElement | null>(null);

  const confirm = useCallback<ConfirmFn>((o) => {
    resolver.current?.(false);
    restoreFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setOpts(o);
    setTyped("");
    setOpen(true);
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve;
    });
  }, []);

  const finish = (v: boolean) => {
    resolver.current?.(v);
    resolver.current = null;
    setOpen(false);
  };

  const matches = !!opts?.requireText && typed.trim() === opts.requireText;
  const blocked = !!opts?.requireText && !matches;

  return (
    <ConfirmCtx.Provider value={confirm}>
      {children}
      <Dialog open={open} onOpenChange={(v) => !v && finish(false)}>
        {opts && (
          <DialogContent
            role={opts.danger ? "alertdialog" : "dialog"}
            className={cn("confirm-dialog max-w-[460px]", opts.danger && "is-danger")}
            onCloseAutoFocus={(e) => {
              e.preventDefault();
              const back = restoreFocus.current;
              if (back?.isConnected) back.focus({ preventScroll: true });
            }}
            onOpenAutoFocus={(e) => {
              e.preventDefault();
              const target = opts.requireText ? typeRef.current : opts.danger ? cancelRef.current : okRef.current;
              target?.focus();
            }}
          >
            <form
              className="grid gap-4"
              onSubmit={(e) => {
                e.preventDefault();
                if (!blocked) finish(true);
              }}
            >
              <DialogHeader className="flex-row items-center gap-3">
                {opts.danger && (
                  <span className="dialog-icon" aria-hidden="true">
                    <Icon name="alert" size={18} />
                  </span>
                )}
                <DialogTitle>{opts.title}</DialogTitle>
              </DialogHeader>
              {opts.body ? (
                <DialogDescription asChild>
                  <div className="dialog-text text-[14px] text-subtle">{opts.body}</div>
                </DialogDescription>
              ) : (
                <DialogDescription className="sr-only">{opts.title}</DialogDescription>
              )}
              {opts.requireText && (
                <div className="field">
                  <label className="field-label" htmlFor="confirm-type">
                    Escribe <code>{opts.requireText}</code> para confirmar
                  </label>
                  <div className={`confirm-type${matches ? " is-match" : ""}`}>
                    <Input
                      ref={typeRef}
                      id="confirm-type"
                      className={cn("pr-9", matches && "border-[color-mix(in_srgb,var(--accent)_60%,var(--border-strong))]")}
                      autoComplete="off"
                      spellCheck={false}
                      autoCapitalize="none"
                      value={typed}
                      aria-describedby="confirm-type-hint"
                      onChange={(e) => setTyped(e.target.value)}
                    />
                    <span className="confirm-type-ok" aria-hidden="true">
                      <Icon name="check" size={16} />
                    </span>
                  </div>
                  <p id="confirm-type-hint" className="field-hint" aria-live="polite">
                    {matches ? "Coincide. Ya puedes confirmar." : "Distingue mayúsculas y minúsculas."}
                  </p>
                </div>
              )}
              <DialogFooter>
                <Button ref={cancelRef} type="button" variant="outline" onClick={() => finish(false)}>
                  {opts.cancelLabel ?? "Cancelar"}
                </Button>
                <Button ref={okRef} type="submit" variant={opts.danger ? "destructive" : "default"} disabled={blocked}>
                  {opts.confirmLabel}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        )}
      </Dialog>
    </ConfirmCtx.Provider>
  );
}

export function useConfirm(): ConfirmFn {
  const ctx = useContext(ConfirmCtx);
  if (!ctx) throw new Error("useConfirm outside ConfirmProvider");
  return ctx;
}
