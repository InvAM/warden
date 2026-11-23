import { useMemo, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { SEVERITIES, type LogFilters, type Period, type Severity } from "./api";

export const PERIODS: { id: Period; label: string }[] = [
  { id: "5m", label: "5 min" },
  { id: "15m", label: "15 min" },
  { id: "1h", label: "1 h" },
  { id: "6h", label: "6 h" },
  { id: "24h", label: "24 h" },
  { id: "7d", label: "7 días" },
  { id: "14d", label: "14 días" },
  { id: "30d", label: "30 días" },
];

export const SEVERITY_LABEL: Record<Severity, string> = {
  fatal: "Fatal",
  error: "Error",
  warn: "Advertencia",
  info: "Info",
  debug: "Debug",
  trace: "Trace",
  unknown: "Sin nivel",
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  return (
    <span className={`logs-sev logs-sev-${severity}`} title={SEVERITY_LABEL[severity] ?? severity}>
      {severity === "unknown" ? "—" : severity.toUpperCase()}
    </span>
  );
}

/** Copies `text`; false when the browser refused (no clipboard permission, insecure context). */
export async function copyToClipboard(text: string): Promise<boolean> {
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

export function formatBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10 * 1024 ? 1 : 0)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(n < 10 * 1024 ** 2 ? 1 : 0)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Wraps every case-insensitive occurrence of `terms` in <mark>. */
export function Highlight({ text, terms }: { text: string; terms: string[] }): ReactNode {
  const clean = terms.filter((t) => t.length > 0).slice(0, 8);
  if (!clean.length) return text;
  const re = new RegExp(`(${clean.map(escapeRe).join("|")})`, "gi");
  const parts = text.split(re);
  return parts.map((part, i) => (i % 2 === 1 ? <mark key={i} className="logs-mark">{part}</mark> : part));
}

/** Text of the `|=` line filters of a LogQL query (to highlight them). */
export function lineFilterTerms(query: string | undefined): string[] {
  if (!query) return [];
  const out: string[] = [];
  const re = /\|=\s*(?:"((?:[^"\\]|\\.)*)"|`([^`]*)`)/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(query))) out.push((m[1] ?? m[2] ?? "").replace(/\\(.)/g, "$1"));
  return out;
}

const quote = (v: string) => `"${v.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;

/** Adds (or replaces) `name<op>"value"` in the stream selector of a LogQL query. */
export function setMatcher(query: string, name: string, value: string, op: "=" | "!=" = "="): string {
  const text = query.trim();
  const matcher = `${name}${op}${quote(value)}`;
  const selector = /^\{([^}]*)\}/.exec(text);
  if (!selector) return text ? `{${matcher}} ${text}` : `{${matcher}}`;
  const parts = splitMatchers(selector[1]).filter((p) => !new RegExp(`^${escapeRe(name)}\\s*(=|!=|=~|!~)`).test(p));
  parts.push(matcher);
  return `{${parts.join(", ")}}${text.slice(selector[0].length)}`;
}

/** Removes every matcher on `name` from the selector. */
export function removeMatcher(query: string, name: string): string {
  const text = query.trim();
  const selector = /^\{([^}]*)\}/.exec(text);
  if (!selector) return text;
  const parts = splitMatchers(selector[1]).filter((p) => !new RegExp(`^${escapeRe(name)}\\s*(=|!=|=~|!~)`).test(p));
  const rest = text.slice(selector[0].length).trim();
  const head = `{${parts.join(", ")}}`;
  if (!parts.length && !rest) return "";
  return rest ? `${head} ${rest}` : head;
}

/** Matchers of the selector, parsed loosely for the chips above the results. */
export function selectorMatchers(query: string): { name: string; op: string; value: string }[] {
  const selector = /^\s*\{([^}]*)\}/.exec(query);
  if (!selector) return [];
  return splitMatchers(selector[1])
    .map((p) => /^([a-zA-Z_][a-zA-Z0-9_]*)\s*(=~|!~|!=|=)\s*(?:"((?:[^"\\]|\\.)*)"|`([^`]*)`)$/.exec(p))
    .filter((m): m is RegExpExecArray => !!m)
    .map((m) => ({ name: m[1], op: m[2], value: (m[3] ?? m[4] ?? "").replace(/\\(.)/g, "$1") }));
}

function splitMatchers(inner: string): string[] {
  const out: string[] = [];
  let cur = "";
  let inStr: string | null = null;
  for (let i = 0; i < inner.length; i++) {
    const c = inner[i];
    if (inStr) {
      cur += c;
      if (c === "\\" && inStr === '"') {
        cur += inner[++i] ?? "";
      } else if (c === inStr) inStr = null;
    } else if (c === '"' || c === "`") {
      inStr = c;
      cur += c;
    } else if (c === ",") {
      if (cur.trim()) out.push(cur.trim());
      cur = "";
    } else cur += c;
  }
  if (cur.trim()) out.push(cur.trim());
  return out;
}

/** Filters kept in the URL so links (e.g. "Logs de esta traza") and reloads keep the view. */
export function useLogFilters(): [LogFilters, (patch: Partial<LogFilters>) => void] {
  const [params, setParams] = useSearchParams();
  const raw = params.get("period");
  const key = params.toString();
  const filters = useMemo<LogFilters>(() => {
    const sev = (params.get("severity") ?? "").split(",").filter((s): s is typeof SEVERITIES[number] => (SEVERITIES as string[]).includes(s));
    return {
      query: params.get("query") ?? "",
      search: params.get("search") ?? "",
      severity: sev,
      traceId: params.get("traceId") ?? "",
      environment: params.get("environment") ?? "",
      period: PERIODS.some((p) => p.id === raw) ? (raw as Period) : "1h",
      start: params.get("start") ?? "",
      end: params.get("end") ?? "",
    };
  }, [key]);
  const update = (patch: Partial<LogFilters>) => {
    const next = { ...filters, ...patch };
    const sp = new URLSearchParams();
    if (next.query) sp.set("query", next.query);
    if (next.search) sp.set("search", next.search);
    if (next.severity?.length) sp.set("severity", next.severity.join(","));
    if (next.traceId) sp.set("traceId", next.traceId);
    if (next.environment) sp.set("environment", next.environment);
    if (next.start) {
      sp.set("start", next.start);
      if (next.end) sp.set("end", next.end);
    } else if (next.period && next.period !== "1h") {
      sp.set("period", next.period);
    }
    setParams(sp, { replace: false });
  };
  return [filters, update];
}

/** Human description of the active absolute range. */
export function rangeLabel(start: string, end: string): string {
  const fmt = new Intl.DateTimeFormat("es-PE", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  return `${fmt.format(new Date(start))} – ${end ? fmt.format(new Date(end)) : "ahora"}`;
}
