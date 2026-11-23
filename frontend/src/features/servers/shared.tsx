// Shared pieces of the servers feature: formatters, status badge, usage meter and the time-series line chart.
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Tabs } from "../../components/Tabs";
import { formatHour, shortDateTime } from "../../lib/time";
import type { HostStatus, Period, SeriesData } from "./api";

export const STATUS_LABEL: Record<HostStatus, string> = {
  ok: "Bien",
  warning: "Atención",
  critical: "Crítico",
  silent: "Sin datos",
};

export const STATUS_HINT: Record<HostStatus, string> = {
  ok: "Todo dentro de lo normal.",
  warning: "Algo se acerca a su límite.",
  critical: "Hay una alerta activa que requiere atención.",
  silent: "El agente dejó de enviar datos.",
};

export const PERIODS: { id: Period; label: string }[] = [
  { id: "1h", label: "1 h" },
  { id: "6h", label: "6 h" },
  { id: "24h", label: "24 h" },
  { id: "7d", label: "7 días" },
  { id: "30d", label: "30 días" },
];

export function StatusBadge({ status }: { status: HostStatus }) {
  return (
    <span className={`srv-badge srv-${status}`} title={STATUS_HINT[status]}>
      <span className="srv-badge-dot" aria-hidden="true" />
      {STATUS_LABEL[status]}
    </span>
  );
}

export function PeriodTabs({ value, onChange, idPrefix }: { value: Period; onChange: (p: Period) => void; idPrefix: string }) {
  return <Tabs idPrefix={idPrefix} label="Periodo" value={value} onChange={onChange} tabs={PERIODS} variant="segmented" className="srv-periods" />;
}

export function formatBytes(n: number | null | undefined, digits = 1): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "–";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let v = Math.abs(n);
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${n < 0 ? "-" : ""}${i === 0 ? Math.round(v) : v.toFixed(v >= 100 ? 0 : digits)} ${units[i]}`;
}

export const formatRate = (n: number | null | undefined) => (n === null || n === undefined ? "–" : `${formatBytes(n)}/s`);

export function formatPct(n: number | null | undefined, digits = 0): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "–";
  return `${n.toFixed(n > 0 && n < 1 && digits === 0 ? 1 : digits)} %`;
}

export function formatNumber(n: number | null | undefined, digits = 0): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "–";
  return n.toLocaleString("es-PE", { maximumFractionDigits: digits, minimumFractionDigits: 0 });
}

export function formatMs(n: number | null | undefined): string {
  if (n === null || n === undefined) return "–";
  return n >= 1000 ? `${(n / 1000).toFixed(n >= 10_000 ? 0 : 1)} s` : `${Math.round(n)} ms`;
}

export function formatUptime(seconds: number | null | undefined): string {
  if (!seconds) return "–";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  if (days > 0) return `${days} d ${hours} h`;
  const minutes = Math.floor((seconds % 3600) / 60);
  return hours > 0 ? `${hours} h ${minutes} min` : `${minutes} min`;
}

/** Tone of a usage percentage: matches the default alert thresholds (warning 75-80 %, critical 85-90 %). */
export function usageTone(pct: number | null | undefined, warn = 75, crit = 90): "" | "is-warn" | "is-bad" {
  if (pct === null || pct === undefined) return "";
  if (pct >= crit) return "is-bad";
  if (pct >= warn) return "is-warn";
  return "";
}

export function Meter({ label, value, hint, warn, crit }: { label: string; value: number | null | undefined; hint?: ReactNode; warn?: number; crit?: number }) {
  const pct = value === null || value === undefined ? null : Math.max(0, Math.min(100, value));
  return (
    <div className={`srv-meter ${usageTone(value, warn, crit)}`}>
      <div className="srv-meter-head">
        <span className="srv-meter-label">{label}</span>
        <span className="srv-meter-value">{formatPct(value)}</span>
      </div>
      <div
        className="srv-meter-track"
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct ?? undefined}
        aria-valuetext={pct === null ? "Sin datos" : `${Math.round(pct)} %`}
      >
        <span className="srv-meter-fill" style={{ width: `${pct ?? 0}%` }} />
      </div>
      {hint && <div className="srv-meter-hint">{hint}</div>}
    </div>
  );
}

export function UnitState({ active, sub }: { active: string | null; sub?: string | null }) {
  const ok = active === "active" || active === "reloading" || active === "activating";
  const label = active === "active" ? "Activo" : active === "failed" ? "Falló" : active === "inactive" ? "Detenido" : active ?? "¿?";
  return (
    <span className={`srv-unit-state ${ok ? "is-ok" : "is-bad"}`} title={sub ? `${active} (${sub})` : (active ?? "")}>
      <span className="srv-badge-dot" aria-hidden="true" />
      {label}
    </span>
  );
}

// ------------------------------------------------------------------ line chart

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

const SERIES_CLASSES = ["srv-s1", "srv-s2", "srv-s3", "srv-s4", "srv-s5", "srv-s6"];

export interface ChartSeries {
  name: string;
  points: [number, number | null][];
}

/** Value formatter for a series unit (percent, bytes, bytes/s, ms, counts per minute...). */
export function unitFormatter(unit: string, perMinute = false): (v: number | null | undefined) => string {
  if (perMinute) {
    if (unit === "bytes") return (v) => `${formatBytes(v)}/min`;
    return (v) => (v === null || v === undefined ? "–" : `${formatNumber(v, v < 10 ? 1 : 0)}/min`);
  }
  switch (unit) {
    case "percent":
      return (v) => formatPct(v, v !== null && v !== undefined && v < 10 ? 1 : 0);
    case "bytes":
      return (v) => formatBytes(v);
    case "bytes_per_second":
      return (v) => formatRate(v);
    case "ms":
      return (v) => formatMs(v);
    case "per_second":
      return (v) => (v === null || v === undefined ? "–" : `${formatNumber(v, 1)}/s`);
    case "load":
      return (v) => formatNumber(v, 2);
    default:
      return (v) => formatNumber(v, 1);
  }
}

export function toChartSeries(data: SeriesData[], name: (s: SeriesData) => string): ChartSeries[] {
  return data.map((s) => ({ name: name(s), points: s.points.map(([t, v]) => [t, v] as [number, number | null]) }));
}

/** Multi-series line chart with a shared hover cursor. `max` fixes the Y axis (100 for percentages). */
export function LineChart({
  series,
  format,
  label,
  height = 170,
  max,
  start,
  end,
  emptyText = "Sin datos en este periodo.",
}: {
  series: ChartSeries[];
  format: (v: number | null | undefined) => string;
  label: string;
  height?: number;
  max?: number;
  start?: number;
  end?: number;
  emptyText?: string;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const left = 58;
  const right = 8;
  const top = 10;
  const bottom = 22;
  const plotW = Math.max(0, width - left - right);
  const plotH = height - top - bottom;
  const times = Array.from(new Set(series.flatMap((s) => s.points.map((p) => p[0])))).sort((a, b) => a - b);
  const t0 = start ?? times[0] ?? 0;
  const t1 = end ?? times[times.length - 1] ?? 1;
  const span = Math.max(1, t1 - t0);
  const values = series.flatMap((s) => s.points.map((p) => p[1])).filter((v): v is number => v !== null);
  const top_ = max ?? niceMax(Math.max(...values, 0));
  const x = (t: number) => left + ((t - t0) / span) * plotW;
  const y = (v: number) => top + plotH - (Math.min(v, top_) / (top_ || 1)) * plotH;
  const paths = series.map((s) => {
    let d = "";
    let pen = false;
    let prev: number | null = null;
    const gap = (times.length > 1 ? (times[times.length - 1] - times[0]) / Math.max(1, times.length - 1) : 60) * 2.5;
    for (const [t, v] of s.points) {
      if (v === null || (prev !== null && t - prev > gap)) pen = false;
      if (v !== null) {
        d += `${pen ? "L" : "M"}${x(t).toFixed(1)} ${y(v).toFixed(1)} `;
        pen = true;
      }
      prev = t;
    }
    return d;
  });
  const onMove = (clientX: number, rect: DOMRect) => {
    if (!times.length) return;
    const t = t0 + ((clientX - rect.left - left) / Math.max(1, plotW)) * span;
    let best = 0;
    for (let i = 1; i < times.length; i++) if (Math.abs(times[i] - t) < Math.abs(times[best] - t)) best = i;
    setHover(best);
  };
  const hoverT = hover !== null ? times[hover] : null;
  const ticks = 5;
  const longSpan = span > 2 * 86400;
  return (
    <div className="srv-chart" ref={ref}>
      {width > 0 && (
        <svg
          width={width}
          height={height}
          role="img"
          aria-label={`${label}: ${values.length ? `máximo ${format(Math.max(...values))}` : "sin datos"}`}
          onMouseMove={(e) => onMove(e.clientX, e.currentTarget.getBoundingClientRect())}
          onMouseLeave={() => setHover(null)}
        >
          {[0, 0.5, 1].map((f) => (
            <g key={f} className="barchart-grid">
              <line x1={left} x2={width - right} y1={top + plotH - f * plotH} y2={top + plotH - f * plotH} />
              <text x={left - 8} y={top + plotH - f * plotH + 3.5} textAnchor="end">
                {format(top_ * f)}
              </text>
            </g>
          ))}
          {Array.from({ length: ticks }, (_, i) => {
            const t = t0 + (span * i) / (ticks - 1);
            const d = new Date(t * 1000);
            return (
              <text key={i} className="barchart-tick" x={x(t)} y={height - 5} textAnchor={i === 0 ? "start" : i === ticks - 1 ? "end" : "middle"}>
                {longSpan ? shortDateTime(d.toISOString()) : formatHour(d)}
              </text>
            );
          })}
          {paths.map((d, i) => d && <path key={i} className={`srv-line ${SERIES_CLASSES[i % SERIES_CLASSES.length]}`} d={d} />)}
          {hoverT !== null && <line className="srv-cursor" x1={x(hoverT)} x2={x(hoverT)} y1={top} y2={top + plotH} />}
        </svg>
      )}
      {hoverT !== null && width > 0 && (
        <div className="chart-tooltip srv-tooltip" role="status" style={{ left: Math.min(Math.max(x(hoverT), 90), width - 90) }}>
          {series.map((s, i) => {
            const point = s.points.find((p) => p[0] === hoverT);
            return (
              <strong key={s.name} className="srv-tooltip-row">
                <span className={`srv-key ${SERIES_CLASSES[i % SERIES_CLASSES.length]}`} aria-hidden="true" />
                {series.length > 1 ? `${s.name}: ` : ""}
                {format(point?.[1] ?? null)}
              </strong>
            );
          })}
          <span>{longSpan ? shortDateTime(new Date(hoverT * 1000).toISOString()) : formatHour(new Date(hoverT * 1000))}</span>
        </div>
      )}
      {series.length > 1 && (
        <ul className="srv-legend">
          {series.map((s, i) => (
            <li key={s.name}>
              <span className={`srv-key ${SERIES_CLASSES[i % SERIES_CLASSES.length]}`} aria-hidden="true" />
              {s.name}
            </li>
          ))}
        </ul>
      )}
      {!values.length && <p className="muted small srv-chart-empty">{emptyText}</p>}
    </div>
  );
}

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const exp = Math.pow(10, Math.floor(Math.log10(v)));
  const n = v / exp;
  const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10;
  return step * exp;
}

export function ChartPanel({ title, hint, children }: { title: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <section className="srv-chart-panel" aria-label={title}>
      <header className="srv-chart-head">
        <h3>{title}</h3>
        {hint && <span className="muted small">{hint}</span>}
      </header>
      {children}
    </section>
  );
}
