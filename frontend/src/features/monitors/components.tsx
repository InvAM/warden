import { PatternTag, pickableMembers } from "../access/people";
import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Icon } from "../../components/Icon";
import { Button } from "../../components/ui/button";
import { api, type Member } from "../../api";
import { Field } from "../../components/ui";
import { useAsync } from "../../lib/hooks";
import { absoluteTime, formatHour, shortDateTime } from "../../lib/time";
import type { AlertTargets, CheckInStatus, CronHealth, Schedule, SeriesPoint, SeriesWindow, Timeline, TimelineBucket, UptimeMonitor, UptimeStatus } from "./api";
import { Input } from "../../components/ui/input";
import { CheckboxInput } from "../../components/ui/checkbox";

// ------------------------------------------------------------------ labels & formatting

export const HEALTH_LABEL: Record<CronHealth | CheckInStatus, string> = {
  pending: "Esperando",
  ok: "OK",
  error: "Error",
  missed: "Perdido",
  timeout: "Timeout",
  paused: "Pausado",
  in_progress: "En curso",
};

export const UPTIME_LABEL: Record<UptimeStatus, string> = {
  pending: "Pendiente",
  up: "Operativo",
  down: "Caído",
  paused: "Pausado",
};

export function HealthBadge({ status }: { status: CronHealth | CheckInStatus }) {
  return (
    <span className={`mon-badge mon-${status}`}>
      <span className="mon-badge-dot" aria-hidden="true" />
      {HEALTH_LABEL[status] ?? status}
    </span>
  );
}

export function UptimeBadge({ status }: { status: UptimeStatus }) {
  const cls = status === "up" ? "ok" : status === "down" ? "error" : status;
  return (
    <span className={`mon-badge mon-${cls}`}>
      <span className="mon-badge-dot" aria-hidden="true" />
      {UPTIME_LABEL[status]}
    </span>
  );
}

const nf1 = new Intl.NumberFormat("es-PE", { maximumFractionDigits: 1 });
const nfPct = new Intl.NumberFormat("es-PE", { maximumFractionDigits: 2 });

/** "350 ms", "12,5 s", "3 min 20 s", "2 h 5 min", "3 d 4 h". */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 1) return `${Math.round(seconds * 1000)} ms`;
  if (seconds < 60) return `${nf1.format(seconds)} s`;
  const s = Math.round(seconds);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d) return h ? `${d} d ${h} h` : `${d} d`;
  if (h) return m ? `${h} h ${m} min` : `${h} h`;
  const rest = s % 60;
  return rest ? `${m} min ${rest} s` : `${m} min`;
}

export function formatPercent(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `${nfPct.format(value)} %`;
}

export function formatMs(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : `${Math.round(value).toLocaleString("es-PE")} ms`;
}

const UNIT_LABEL: Record<string, [string, string]> = {
  minute: ["minuto", "minutos"],
  hour: ["hora", "horas"],
  day: ["día", "días"],
  week: ["semana", "semanas"],
  month: ["mes", "meses"],
  year: ["año", "años"],
};
const DOW = ["domingo", "lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"];

const pad2 = (n: string) => n.padStart(2, "0");

/** Human description of a schedule in Spanish (common crontab shapes; the raw expression otherwise). */
export function describeSchedule(schedule: Schedule): string {
  if (schedule.type === "interval") {
    const [one, many] = UNIT_LABEL[schedule.unit] ?? [schedule.unit, schedule.unit];
    return schedule.value === 1 ? `Cada ${one}` : `Cada ${schedule.value} ${many}`;
  }
  const parts = schedule.value.trim().split(/\s+/);
  if (parts.length !== 5) return schedule.value;
  const [min, hour, dom, mon, dow] = parts;
  const num = /^\d+$/;
  if (parts.every((p) => p === "*")) return "Cada minuto";
  if (/^\*\/\d+$/.test(min) && hour === "*" && dom === "*" && mon === "*" && dow === "*") {
    return `Cada ${min.slice(2)} minutos`;
  }
  if (num.test(min) && hour === "*" && dom === "*" && mon === "*" && dow === "*") {
    return min === "0" ? "Cada hora, en punto" : `Cada hora, al minuto ${min}`;
  }
  if (num.test(min) && /^\*\/\d+$/.test(hour) && dom === "*" && mon === "*" && dow === "*") {
    return `Cada ${hour.slice(2)} horas, al minuto ${min}`;
  }
  if (num.test(min) && num.test(hour) && dom === "*" && mon === "*") {
    const at = `${pad2(hour)}:${pad2(min)}`;
    if (dow === "*") return `Todos los días a las ${at}`;
    if (dow === "1-5") return `De lunes a viernes a las ${at}`;
    if (num.test(dow)) return `Cada ${DOW[Number(dow)] ?? dow} a las ${at}`;
  }
  if (num.test(min) && num.test(hour) && num.test(dom) && mon === "*" && dow === "*") {
    return `El día ${dom} de cada mes a las ${pad2(hour)}:${pad2(min)}`;
  }
  return schedule.value;
}

// ------------------------------------------------------------------ status timelines (A2)

/** Color of one bar: cron check-in statuses, plus "partial" (some uptime checks failed) and "empty" (no data). */
export type BarKind = "empty" | "ok" | "error" | "missed" | "timeout" | "in_progress" | "partial";

export interface StatusBar {
  kind: BarKind;
  /** Tooltip: time span and what happened in it. */
  title: string;
}

/**
 * A row of thin bars read left (oldest) to right (now): green ok, red failed, amber late/partial, gray no data.
 * The whole row is one image for screen readers, described by `label`; `caption` repeats the gist visibly.
 * It sweeps in from the left when it mounts (key it by period to replay on a period change).
 */
export function StatusBars({
  bars,
  label,
  caption,
  axis,
  compact = false,
  className = "",
}: {
  bars: StatusBar[];
  label: string;
  caption?: ReactNode;
  axis?: [ReactNode, ReactNode];
  compact?: boolean;
  className?: string;
}) {
  const n = bars.length;
  return (
    <div className={`mon-timeline${compact ? " is-compact" : ""} ${className}`}>
      <div className="mon-ticks" role="img" aria-label={label}>
        {bars.map((b, i) => (
          <span key={i} className={`mon-tick tick-${b.kind}${i === n - 1 ? " is-now" : ""}`} title={b.title} />
        ))}
      </div>
      {axis && (
        <div className="mon-axis" aria-hidden="true">
          <span>{axis[0]}</span>
          <span>{axis[1]}</span>
        </div>
      )}
      {caption && (
        <p className="mon-timeline-caption" aria-hidden="true">
          {caption}
        </p>
      )}
    </div>
  );
}

function worst(b: TimelineBucket): BarKind {
  if (b.error) return "error";
  if (b.timeout) return "timeout";
  if (b.missed) return "missed";
  if (b.ok) return "ok";
  if (b.inProgress) return "in_progress";
  return "empty";
}

function bucketText(b: TimelineBucket): string {
  const parts: string[] = [];
  if (b.ok) parts.push(`${b.ok} OK`);
  if (b.error) parts.push(`${b.error} error`);
  if (b.missed) parts.push(`${b.missed} perdido${b.missed === 1 ? "" : "s"}`);
  if (b.timeout) parts.push(`${b.timeout} timeout`);
  if (b.inProgress) parts.push(`${b.inProgress} en curso`);
  return parts.length ? parts.join(", ") : "sin check-ins";
}

export const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** Totals of a cron timeline: what the caption and the accessible label say. */
export function timelineTotals(timeline: Timeline) {
  let ok = 0;
  let failed = 0;
  let running = 0;
  for (const b of timeline.buckets) {
    ok += b.ok;
    failed += b.error + b.missed + b.timeout;
    running += b.inProgress;
  }
  return { ok, failed, running, total: ok + failed + running };
}

/** Cron check-ins, one bar per bucket, colored by the worst status in it (error > timeout > missed > ok > in progress). */
export function CheckInTimeline({ timeline, axis = false, compact = false }: { timeline: Timeline; axis?: boolean; compact?: boolean }) {
  const start = new Date(timeline.start).getTime();
  const step = timeline.bucketSeconds * 1000;
  const { ok, failed, running, total } = timelineTotals(timeline);
  const period = timeline.window === "24h" ? "Últimas 24 horas" : "Últimos 7 días";
  const gist =
    total === 0
      ? "sin check-ins"
      : `${plural(ok, "correcto", "correctos")}, ${plural(failed, "fallido", "fallidos")}${running ? `, ${running} en curso` : ""}`;
  const bars: StatusBar[] = timeline.buckets.map((b, i) => {
    const from = new Date(start + i * step);
    const to = new Date(start + (i + 1) * step);
    return { kind: worst(b), title: `${shortDateTime(from.toISOString())} – ${formatHour(to)} · ${bucketText(b)}` };
  });
  return (
    <StatusBars
      key={timeline.window}
      bars={bars}
      compact={compact}
      label={`${period}: ${gist}`}
      axis={axis ? [shortDateTime(timeline.start), "ahora"] : undefined}
      caption={
        compact ? (
          total === 0 ? (
            <span>Sin check-ins en este periodo</span>
          ) : (
            <>
              <span className="mon-cap-ok">{ok} OK</span>
              {failed > 0 && <span className="mon-cap-bad">{plural(failed, "fallo", "fallos")}</span>}
              {running > 0 && <span>{running} en curso</span>}
            </>
          )
        ) : undefined
      }
    />
  );
}

/** Legend for StatusBars. */
export function StatusLegend({ items }: { items: { kind: BarKind; label: string }[] }) {
  return (
    <ul className="mon-legend" aria-label="Leyenda">
      {items.map((s) => (
        <li key={s.kind}>
          <span className={`mon-tick tick-${s.kind}`} aria-hidden="true" /> {s.label}
        </li>
      ))}
    </ul>
  );
}

export const UPTIME_LEGEND: { kind: BarKind; label: string }[] = [
  { kind: "ok", label: "Operativo" },
  { kind: "partial", label: "Con fallos" },
  { kind: "error", label: "Caído" },
  { kind: "empty", label: "Sin datos" },
];

const HOUR = 3600_000;

/**
 * Uptime list: the last 24 hours from `series24h` (hourly average response time of the successful checks).
 * A null hour while the monitor was checking means no check succeeded: down. Hours before the monitor
 * existed, after its last check, or while paused, are gray.
 */
export function uptimeBarsFromHourly(m: UptimeMonitor, now = Date.now()): StatusBar[] {
  const n = m.series24h.length;
  const hourStart = Math.floor(now / HOUR) * HOUR;
  const created = new Date(m.createdAt).getTime();
  const lastChecked = m.lastCheckedAt ? new Date(m.lastCheckedAt).getTime() : null;
  const incidentStart = m.openIncident ? new Date(m.openIncident.startedAt).getTime() : null;
  return m.series24h.map((ms, i) => {
    const from = hourStart - (n - 1 - i) * HOUR;
    const to = from + HOUR;
    const span = `${shortDateTime(new Date(from).toISOString())} – ${formatHour(new Date(to))}`;
    if (ms !== null) {
      const dipped = incidentStart !== null && incidentStart >= from && incidentStart < to;
      return { kind: dipped ? "partial" : "ok", title: `${span} · ${dipped ? "empezó a fallar" : "operativo"} · media ${formatMs(ms)}` };
    }
    if (to <= created || m.status === "paused" || lastChecked === null || from > lastChecked) {
      return { kind: "empty", title: `${span} · sin comprobaciones` };
    }
    // Hourly (or slower) monitors can legitimately skip an hour bucket: only call it down inside an open incident.
    if (m.intervalMinutes >= 60 && !(incidentStart !== null && to > incidentStart)) {
      return { kind: "empty", title: `${span} · sin comprobaciones en esta hora` };
    }
    return { kind: "error", title: `${span} · ninguna comprobación correcta` };
  });
}

/** Uptime detail: bars from the series of the chosen period (raw checks for 24 h, hourly buckets otherwise). */
export function uptimeBarsFromSeries(
  points: SeriesPoint[],
  window: SeriesWindow,
  bucketSeconds: number | null,
  now = Date.now(),
): StatusBar[] {
  const target = window === "24h" ? 48 : window === "7d" ? 84 : 90;
  const bucketMs = (bucketSeconds ?? 3600) * 1000;
  const first = points.length ? new Date(points[0].t).getTime() : null;
  const last = points.length ? new Date(points[points.length - 1].t).getTime() : null;
  const end = window === "24h" || last === null ? now : last + bucketMs;
  const start = window === "24h" ? now - 24 * HOUR : first ?? end - (window === "7d" ? 168 : 720) * HOUR;
  const step = Math.max(1, (end - start) / target);
  const up = new Array<number>(target).fill(0);
  const down = new Array<number>(target).fill(0);
  for (const p of points) {
    const i = Math.min(target - 1, Math.max(0, Math.floor((new Date(p.t).getTime() - start) / step)));
    if (p.status) {
      if (p.status === "up") up[i] += 1;
      else down[i] += 1;
    } else {
      up[i] += p.up ?? 0;
      down[i] += p.down ?? 0;
    }
  }
  return up.map((u, i) => {
    const d = down[i];
    const from = new Date(start + i * step);
    const to = new Date(start + (i + 1) * step);
    const span = `${shortDateTime(from.toISOString())} – ${window === "24h" ? formatHour(to) : shortDateTime(to.toISOString())}`;
    if (!u && !d) return { kind: "empty", title: `${span} · sin comprobaciones` };
    const kind: BarKind = d && !u ? "error" : d ? "partial" : "ok";
    const text = [u ? plural(u, "correcta", "correctas") : "", d ? plural(d, "fallida", "fallidas") : ""].filter(Boolean).join(", ");
    return { kind, title: `${span} · ${text}` };
  });
}

/** Counts of each kind of uptime bar, for captions and labels. */
export function uptimeGist(bars: StatusBar[]): { ok: number; bad: number; partial: number; empty: number } {
  const c = { ok: 0, bad: 0, partial: 0, empty: 0 };
  for (const b of bars) {
    if (b.kind === "ok") c.ok += 1;
    else if (b.kind === "partial") c.partial += 1;
    else if (b.kind === "empty") c.empty += 1;
    else c.bad += 1;
  }
  return c;
}

/** Accessible + visible description of uptime bars ("22 tramos operativos, 1 con fallos, 1 caído"). */
export function uptimeLabel(bars: StatusBar[], unit: [string, string]): string {
  const g = uptimeGist(bars);
  const parts = [`${plural(g.ok, unit[0], unit[1])} operativ${g.ok === 1 ? "o" : "os"}`];
  if (g.partial) parts.push(`${g.partial} con fallos`);
  if (g.bad) parts.push(`${g.bad} caíd${g.bad === 1 ? "o" : "os"}`);
  if (g.empty) parts.push(`${g.empty} sin datos`);
  return parts.join(", ");
}

// ------------------------------------------------------------------ response-time charts

/** Small line chart of response times; null values (no successful checks) leave gaps. */
export function ResponseSparkline({ data, width = 120, height = 28 }: { data: (number | null)[]; width?: number; height?: number }) {
  const values = data.filter((v): v is number => v !== null);
  const max = Math.max(...values, 1);
  const pad = 3;
  const step = data.length > 1 ? (width - pad * 2) / (data.length - 1) : 0;
  const y = (v: number) => height - pad - (v / max) * (height - pad * 2);
  let d = "";
  let pen = false;
  data.forEach((v, i) => {
    if (v === null) {
      pen = false;
      return;
    }
    d += `${pen ? "L" : "M"}${(pad + i * step).toFixed(1)} ${y(v).toFixed(1)} `;
    pen = true;
  });
  const last = data[data.length - 1];
  const avg = values.length ? Math.round(values.reduce((a, b) => a + b, 0) / values.length) : null;
  return (
    <svg
      className={`sparkline${values.length ? "" : " is-empty"}`}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={avg === null ? "Sin datos de tiempo de respuesta" : `Tiempo de respuesta promedio ${avg} ms en 24 horas`}
    >
      {values.length ? <path className="sparkline-line" d={d} /> : <path className="sparkline-line" d={`M${pad} ${height - pad} L${width - pad} ${height - pad}`} />}
      {last !== null && last !== undefined && <circle className="sparkline-lamp" cx={pad + (data.length - 1) * step} cy={y(last)} r={2.6} />}
    </svg>
  );
}

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [w, setW] = useState(0);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    setW(el.clientWidth);
    const ro = new ResizeObserver(([entry]) => setW(Math.floor(entry.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w] as const;
}

/** Response time over time with red marks where checks failed. */
export function ResponseChart({ points, height = 180 }: { points: SeriesPoint[]; height?: number }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const left = 48;
  const bottom = 22;
  const top = 10;
  const plotW = Math.max(0, width - left - 8);
  const plotH = height - top - bottom;
  const times = points.map((p) => new Date(p.t).getTime());
  const t0 = times[0] ?? 0;
  const t1 = times[times.length - 1] ?? 1;
  const span = Math.max(1, t1 - t0);
  const values = points.map((p) => p.ms).filter((v): v is number => v !== null);
  const max = Math.max(...values, 10);
  const niceMax = Math.ceil(max / 50) * 50;
  const x = (t: number) => left + ((t - t0) / span) * plotW;
  const y = (v: number) => top + plotH - (v / niceMax) * plotH;
  const isDown = (p: SeriesPoint) => p.status === "down" || (p.down ?? 0) > 0;

  let d = "";
  let pen = false;
  points.forEach((p, i) => {
    if (p.ms === null) {
      pen = false;
      return;
    }
    d += `${pen ? "L" : "M"}${x(times[i]).toFixed(1)} ${y(p.ms).toFixed(1)} `;
    pen = true;
  });

  const onMove = (clientX: number, rect: DOMRect) => {
    if (!points.length) return;
    const t = t0 + ((clientX - rect.left - left) / Math.max(1, plotW)) * span;
    let best = 0;
    for (let i = 1; i < times.length; i++) if (Math.abs(times[i] - t) < Math.abs(times[best] - t)) best = i;
    setHover(best);
  };

  const active = hover !== null ? points[hover] : null;
  const ticks = 5;
  return (
    <div className="mon-chart" ref={ref}>
      {width > 0 && (
        <svg
          width={width}
          height={height}
          role="img"
          aria-label={`Tiempo de respuesta: máximo ${Math.round(max)} ms`}
          onMouseMove={(e) => onMove(e.clientX, e.currentTarget.getBoundingClientRect())}
          onMouseLeave={() => setHover(null)}
        >
          {[0, 0.5, 1].map((f) => (
            <g key={f} className="barchart-grid">
              <line x1={left} x2={width - 8} y1={top + plotH - f * plotH} y2={top + plotH - f * plotH} />
              <text x={left - 8} y={top + plotH - f * plotH + 3.5} textAnchor="end">
                {Math.round(niceMax * f)} ms
              </text>
            </g>
          ))}
          {points.length > 1 &&
            Array.from({ length: ticks }, (_, i) => {
              const t = t0 + (span * i) / (ticks - 1);
              return (
                <text key={i} className="barchart-tick" x={x(t)} y={height - 5} textAnchor={i === 0 ? "start" : i === ticks - 1 ? "end" : "middle"}>
                  {span > 2 * 86400_000 ? shortDateTime(new Date(t).toISOString()) : formatHour(new Date(t))}
                </text>
              );
            })}
          {points.map((p, i) =>
            isDown(p) ? <rect key={`d${i}`} className="mon-chart-down" x={x(times[i]) - 1.5} y={top} width={3} height={plotH} /> : null,
          )}
          {d && <path className="mon-chart-line" d={d} />}
          {active && hover !== null && (
            <g>
              <line className="mon-chart-cursor" x1={x(times[hover])} x2={x(times[hover])} y1={top} y2={top + plotH} />
              {active.ms !== null && <circle className="sparkline-lamp" cx={x(times[hover])} cy={y(active.ms)} r={3.5} />}
            </g>
          )}
        </svg>
      )}
      {active && hover !== null && width > 0 && (
        <div className="chart-tooltip" role="status" style={{ left: Math.min(Math.max(x(times[hover]), 80), width - 80) }}>
          <strong>{active.ms === null ? "Sin respuesta" : formatMs(active.ms)}</strong>
          {active.down ? ` · ${active.down} fallo${active.down === 1 ? "" : "s"}` : active.status === "down" ? " · caído" : ""}
          <span>{absoluteTime(active.t)}</span>
        </div>
      )}
      {!points.length && <p className="muted small mon-chart-empty">Aún no hay comprobaciones en este periodo.</p>}
    </div>
  );
}

// ------------------------------------------------------------------ notification targets

export function useMembers(org: string | null) {
  return useAsync<Member[]>(() => (org ? api.members(org).then((r) => pickableMembers(r)) : Promise.resolve([])), [org]);
}

// ------------------------------------------------------------------ live summaries (A2)

const joinEs = (parts: string[]) =>
  parts.length <= 1 ? (parts[0] ?? "") : `${parts.slice(0, -1).join(", ")} y ${parts[parts.length - 1]}`;

/** True when nobody hears about an incident: no member, no Pattern person, no Slack, no webhook (and no owner). */
export function noTargets(t: AlertTargets, alsoNotified = false): boolean {
  return !alsoNotified && !t.notifyAllMembers && !t.notifyUserIds.length && !t.slackWebhookUrl.trim() && !t.webhookUrl.trim();
}

/**
 * Who hears about an incident, in words: "todos los miembros de Pattern por correo y Slack", "Ana y Luis (Pattern)
 * por correo", "nadie". With `members` the chosen people are named (up to three); Pattern people (platform roles,
 * pickable as recipients) are marked as such.
 */
export function describeTargets(
  t: AlertTargets,
  ownerName?: string | null,
  { orgName, byEmail = false, members }: { orgName?: string; byEmail?: boolean; members?: Member[] | null } = {},
): string {
  const people: string[] = [];
  if (ownerName && !t.notifyAllMembers) people.push(ownerName);
  if (t.notifyAllMembers) people.push(orgName ? `todos los miembros de ${orgName}` : "todos los miembros");
  else if (t.notifyUserIds.length) {
    const byId = new Map((members ?? []).map((m) => [m.userId, m]));
    const named = t.notifyUserIds.map((id) => byId.get(id)).filter((m): m is Member => !!m);
    if (named.length === t.notifyUserIds.length && named.length <= 3) {
      for (const m of named) {
        const n = m.name || m.email;
        if (n !== ownerName) people.push(m.platformRole ? `${n} (Pattern)` : n);
      }
    } else {
      people.push(plural(t.notifyUserIds.length, "persona", "personas"));
    }
  }
  const parts: string[] = [];
  if (people.length) parts.push(byEmail ? `${joinEs(people)} por correo` : joinEs(people));
  if (t.slackWebhookUrl.trim()) parts.push("Slack");
  if (t.webhookUrl.trim()) parts.push("un webhook");
  return parts.length ? joinEs(parts) : "nadie";
}

export function AlertTargetsFields({
  org,
  orgName,
  value,
  onChange,
  disabled,
  extra,
  alsoNotified = false,
  members: shared,
}: {
  org: string;
  orgName: string;
  value: AlertTargets;
  onChange: (v: AlertTargets) => void;
  disabled?: boolean;
  extra?: ReactNode;
  /** Someone outside these fields still gets the email (a cron's owner): then "nobody" is not true. */
  alsoNotified?: boolean;
  /** The editor's own `useMembers(org)`, so the list is fetched once (it also names people in the summary). */
  members?: ReturnType<typeof useMembers>;
}) {
  const own = useMembers(shared ? null : org);
  const members = shared ?? own;
  const allId = useId();
  const toggle = (id: number, on: boolean) =>
    onChange({ ...value, notifyUserIds: on ? [...new Set([...value.notifyUserIds, id])] : value.notifyUserIds.filter((x) => x !== id) });
  const none = noTargets(value, alsoNotified);
  return (
    <fieldset className="check-group mon-targets" disabled={disabled}>
      <legend className="field-label">Notificaciones</legend>
      <label className="check-row">
        <CheckboxInput id={allId} checked={value.notifyAllMembers} onChange={(e) => onChange({ ...value, notifyAllMembers: e.target.checked })} />
        <span>
          <span className="check-row-title">Todos los miembros de {orgName}</span>
          <span className="check-row-hint">Correo a cada persona de la organización.</span>
        </span>
      </label>
      {none && (
        // Removing every recipient is allowed, but never silent.
        <div className="callout mon-targets-none" role="status">
          <Icon name="alert" size={15} />
          <span>
            <strong>Nadie recibirá avisos.</strong> Los incidentes se registrarán, pero no se notificará a nadie.
          </span>
          {!disabled && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                onChange({ ...value, notifyAllMembers: true });
                // The fix unmounts its own button: hand focus to the checkbox it just ticked.
                window.requestAnimationFrame(() => document.getElementById(allId)?.focus());
              }}
            >
              Avisar a todos los miembros
            </Button>
          )}
        </div>
      )}
      {!value.notifyAllMembers && (
        <div className="mon-members">
          <span className="field-label">Miembros específicos</span>
          {members.loading && !members.data && <p className="muted small">Cargando miembros…</p>}
          {members.error && <p className="form-error">{members.error}</p>}
          <ul>
            {members.data?.map((m) => (
              <li key={m.userId}>
                <label className="mon-member">
                  <CheckboxInput checked={value.notifyUserIds.includes(m.userId)} onChange={(e) => toggle(m.userId, e.target.checked)} />
                  <span>{m.name || m.email}</span>
                  {m.name && <span className="muted small">{m.email}</span>}
                  {m.platformRole && <PatternTag role={m.platformRole} />}
                </label>
              </li>
            ))}
          </ul>
        </div>
      )}
      {extra}
      <Field label="Webhook de Slack" htmlFor="mon-slack" hint="Incoming webhook de un canal de Slack.">
        <Input
          id="mon-slack"
          className="font-mono text-[13px]"
          type="url"
          placeholder="https://hooks.slack.com/services/…"
          value={value.slackWebhookUrl}
          onChange={(e) => onChange({ ...value, slackWebhookUrl: e.target.value })}
        />
      </Field>
      <Field
        label="Webhook genérico"
        htmlFor="mon-hook"
        hint={
          <>
            POST JSON con <code>text</code>, <code>event</code>, <code>project</code>, <code>monitor</code>, <code>incident</code> y <code>url</code>.
          </>
        }
      >
        <Input
          id="mon-hook"
          className="font-mono text-[13px]"
          type="url"
          placeholder="https://…"
          value={value.webhookUrl}
          onChange={(e) => onChange({ ...value, webhookUrl: e.target.value })}
        />
      </Field>
    </fieldset>
  );
}

export function StatTile({ label, value, tone }: { label: string; value: ReactNode; tone?: "bad" | "warn" | "good" }) {
  return (
    <div className={`mon-stat${tone ? ` is-${tone}` : ""}`}>
      <span className="mon-stat-label">{label}</span>
      <span className="mon-stat-value">{value}</span>
    </div>
  );
}
