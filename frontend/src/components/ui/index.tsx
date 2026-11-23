import { useEffect, useRef, useState, type ReactNode } from "react";
import { Icon, type IconName } from "../Icon";
import { absoluteTime, relativeTime, useNow } from "../../lib/time";
import { initials } from "../../lib/format";
import { platformInfo } from "../../lib/platforms";
import { Button } from "./button";
import { Badge } from "./badge";
import { cn } from "../../lib/cn";
import { Link } from "react-router-dom";
import { useInstallGuideHref } from "../../session";
import { BeamSearch } from "../motion";

export function RelTime({ value, className }: { value: string | number | null | undefined; className?: string }) {
  const now = useNow();
  if (value === null || value === undefined) return <span className={className}>—</span>;
  const iso = typeof value === "string" ? value : new Date(value * 1000).toISOString();
  return (
    <time className={className} dateTime={iso} title={absoluteTime(value)}>
      {relativeTime(value, now)}
    </time>
  );
}

const LEVEL_LABEL: Record<string, string> = {
  fatal: "Fatal",
  error: "Error",
  warning: "Advertencia",
  info: "Info",
  debug: "Debug",
};

export function levelKey(level: string | null | undefined): string {
  const l = (level || "error").toLowerCase();
  if (l === "warn") return "warning";
  return LEVEL_LABEL[l] ? l : "error";
}

export function LevelBadge({ level }: { level: string | null | undefined }) {
  const k = levelKey(level);
  return <span className={`level-badge level-${k}`}>{LEVEL_LABEL[k]}</span>;
}

export function PlatformIcon({ platform, size = 28 }: { platform: string | null | undefined; size?: number }) {
  const p = platformInfo(platform);
  const fontSize = size * (p.mark.length >= 3 ? 0.32 : p.mark.length === 2 ? 0.4 : 0.5);
  return (
    <span
      className="platform-icon"
      style={{ width: size, height: size, background: p.bg, color: p.fg, fontSize }}
      title={p.label}
      aria-hidden="true"
    >
      {p.mark}
    </span>
  );
}

export function Avatar({ name, email, picture, size = 28 }: { name?: string | null; email?: string; picture?: string | null; size?: number }) {
  const [broken, setBroken] = useState(false);
  if (picture && !broken) {
    return (
      <img
        className="avatar"
        src={picture}
        alt=""
        width={size}
        height={size}
        referrerPolicy="no-referrer"
        onError={() => setBroken(true)}
      />
    );
  }
  return (
    <span className="avatar avatar-fallback" style={{ width: size, height: size, fontSize: size * 0.38 }} aria-hidden="true">
      {initials(name, email)}
    </span>
  );
}

async function writeClipboard(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    ta.remove();
    return ok;
  }
}

export function CopyButton({ text, label = "Copiar", className = "", compact = false }: { text: string; label?: string; className?: string; compact?: boolean }) {
  const [state, setState] = useState<"idle" | "ok" | "fail">("idle");
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const onClick = async () => {
    const ok = await writeClipboard(text);
    setState(ok ? "ok" : "fail");
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setState("idle"), 1600);
  };
  const shown = state === "ok" ? "Copiado" : state === "fail" ? "No se pudo copiar" : label;
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      className={cn("copy-btn", state === "ok" && "text-brand-text", className)}
      onClick={onClick}
      aria-label={compact ? shown : undefined}
      title={compact ? shown : undefined}
    >
      <Icon name={state === "ok" ? "check" : "copy"} size={14} />
      {!compact && <span aria-live="polite">{shown}</span>}
    </Button>
  );
}

export function CodeBlock({ code, lang, className = "" }: { code: string; lang?: string; className?: string }) {
  return (
    <div className={`codeblock ${className}`}>
      <div className="codeblock-head">
        <span className="codeblock-lang">{lang}</span>
        <CopyButton text={code} className="text-[var(--slate-300)] hover:bg-[#1b222c] hover:text-white" />
      </div>
      <pre tabIndex={0}>
        <code>{code}</code>
      </pre>
    </div>
  );
}

export function Spinner({ size = 16, label }: { size?: number; label?: string }) {
  return (
    <span className="spinner" style={{ width: size, height: size }} role={label ? "status" : undefined} aria-label={label} />
  );
}

export function LoadingBlock({ label = "Cargando…", rows = 4 }: { label?: string; rows?: number }) {
  return (
    <div className="loading-block" role="status" aria-live="polite">
      <span className="sr-only">{label}</span>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton" style={{ width: `${92 - ((i * 17) % 40)}%` }} />
      ))}
    </div>
  );
}

export function ErrorState({ message, onRetry, title = "No se pudo cargar" }: { message: string; onRetry?: () => void; title?: string }) {
  return (
    <div className="state state-error" role="alert">
      <span className="state-icon">
        <Icon name="alert" size={20} />
      </span>
      <div>
        <h3>{title}</h3>
        <p>{message}</p>
      </div>
      {onRetry && (
        <Button type="button" variant="outline" size="sm" onClick={onRetry}>
          <Icon name="refresh" size={14} /> Reintentar
        </Button>
      )}
    </div>
  );
}

export interface EmptyStateProps {
  icon?: IconName;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  /** P3: numbered onboarding steps (1-2-3). Switches to the roomy "guide" layout. */
  steps?: ReactNode[];
  /** P3: copyable snippet under the steps. Put the real DSN in it (`useProjectDsn` / `dsnOrPlaceholder`). */
  snippet?: { code: string; lang?: string };
  /** P3: "Guía de instalación" link. `true` = Ajustes del proyecto → Instalación of the current project; a string = that route. */
  setupLink?: boolean | string;
  setupLabel?: string;
  /** External documentation link. */
  docsHref?: string;
  docsLabel?: string;
  /** P3: the lamp's beam sweeps around the icon ("waiting for data"). */
  beam?: boolean;
  className?: string;
}

/**
 * Empty state as an onboarding moment. Plain usage (icon + title + text + action) keeps its compact row
 * layout; with `steps` / `snippet` it becomes a guide. Every variant gets the lit icon tile.
 */
export function EmptyState({
  icon = "search",
  title,
  children,
  action,
  steps,
  snippet,
  setupLink,
  setupLabel = "Guía de instalación",
  docsHref,
  docsLabel = "Documentación",
  beam = false,
  className = "",
}: EmptyStateProps) {
  const installHref = useInstallGuideHref();
  const setupHref = typeof setupLink === "string" ? setupLink : setupLink ? installHref : null;
  const guide = !!(steps?.length || snippet);
  const links = (setupHref || docsHref) && (
    <div className="state-links">
      {setupHref && (
        <Link to={setupHref} className="link state-link">
          <Icon name="book" size={14} /> {setupLabel}
        </Link>
      )}
      {docsHref && (
        <a href={docsHref} target="_blank" rel="noreferrer" className="link state-link">
          {docsLabel} <Icon name="external" size={12} />
        </a>
      )}
    </div>
  );
  return (
    <div className={`state state-empty${guide ? " is-guide" : ""}${beam ? " has-beam" : ""} ${className}`}>
      {beam ? (
        <BeamSearch size={guide ? 64 : 44} className="state-icon">
          <Icon name={icon} size={guide ? 22 : 18} />
        </BeamSearch>
      ) : (
        <span className="state-icon">
          <Icon name={icon} size={20} />
        </span>
      )}
      <div className="state-main">
        <h3>{title}</h3>
        {children && <div className="state-body">{children}</div>}
        {steps && steps.length > 0 && (
          <ol className="state-steps">
            {steps.map((s, i) => (
              <li key={i} className="state-step">
                <span className="state-step-n" aria-hidden="true">
                  {i + 1}
                </span>
                <div className="state-step-body">{s}</div>
              </li>
            ))}
          </ol>
        )}
        {snippet && <CodeBlock code={snippet.code} lang={snippet.lang} className="state-snippet" />}
        {guide && (action || links) && (
          <div className="state-foot">
            {action}
            {links}
          </div>
        )}
        {!guide && links}
      </div>
      {!guide && action && <div className="state-action">{action}</div>}
    </div>
  );
}

export function KVTable({ rows, mono = true, emptyText = "Sin datos" }: { rows: [string, ReactNode][]; mono?: boolean; emptyText?: string }) {
  if (!rows.length) return <p className="muted small">{emptyText}</p>;
  return (
    <table className={`kv-table${mono ? " is-mono" : ""}`}>
      <tbody>
        {rows.map(([k, v], i) => (
          <tr key={`${k}-${i}`}>
            <th scope="row">{k}</th>
            <td>{typeof v === "string" ? <span className="kv-value">{v}</span> : v}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function Field({ label, hint, children, htmlFor }: { label: ReactNode; hint?: ReactNode; children: ReactNode; htmlFor?: string }) {
  return (
    <div className="field">
      <label className="field-label" htmlFor={htmlFor}>
        {label}
      </label>
      {children}
      {hint && <p className="field-hint">{hint}</p>}
    </div>
  );
}

export function RoleBadge({ role }: { role: string }) {
  const label = ROLE_LABEL[role] ?? role;
  const variant = role === "owner" ? "solid" : role === "admin" ? "default" : role === "viewer" ? "outline" : "secondary";
  return (
    <Badge variant={variant} className={`role-badge role-${role}`}>
      {label}
    </Badge>
  );
}

/** Organization roles in the UI ("member" is stored as is and shown as Developer). */
export const ROLE_LABEL: Record<string, string> = {
  owner: "Propietario",
  admin: "Administrador",
  member: "Developer",
  viewer: "Solo lectura",
};

export function StatusPill({ status }: { status: string }) {
  const label = status === "resolved" ? "Corregido" : status === "ignored" ? "Ignorado" : "Pendiente";
  return (
    <Badge
      variant={status === "resolved" ? "default" : "outline"}
      className={`status-pill status-${status}${status === "ignored" ? " border-dashed text-muted-foreground" : ""}`}
    >
      {label}
    </Badge>
  );
}
