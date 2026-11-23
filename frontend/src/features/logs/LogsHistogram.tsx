import { useEffect, useRef, useState, type RefObject } from "react";
import { formatCount } from "../../lib/format";
import { tickPlan } from "../../components/Charts";
import type { Histogram, Severity } from "./api";
import { SEVERITY_LABEL } from "./shared";

/** Stack order, bottom to top. */
const STACK: Severity[] = ["fatal", "error", "warn", "info", "debug", "trace", "unknown"];

function useWidth<T extends HTMLElement>(): [RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

function bucketLabel(t: string, seconds: number): string {
  const d = new Date(t);
  const opts: Intl.DateTimeFormatOptions =
    seconds >= 86400
      ? { day: "numeric", month: "short" }
      : seconds >= 3600
        ? { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }
        : { hour: "2-digit", minute: "2-digit", ...(seconds < 60 ? { second: "2-digit" } : {}) };
  return new Intl.DateTimeFormat("es-PE", { ...opts, hour12: false }).format(d);
}

/** Lines per time bucket, stacked by severity. Clicking a bar zooms into that bucket. */
export function LogsHistogram({
  data,
  onZoom,
  legend = true,
}: {
  data: Histogram;
  onZoom?: (start: string, end: string) => void;
  /** Off when the page shows the level chips (same colors) next to the chart title. */
  legend?: boolean;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const height = 120;
  const left = 38;
  const bottom = 20;
  const top = 6;
  const plotW = Math.max(0, width - left);
  const plotH = height - top - bottom;
  const n = data.buckets.length || 1;
  const slot = plotW / n;
  const gap = Math.min(2, slot * 0.2);
  const barW = Math.max(1, slot - gap);
  const max = Math.max(1, ...data.buckets.map((b) => b.total));
  // Even, at least 2: the middle grid label (niceMax / 2) is then a whole number distinct from 0 and the top.
  const niceMax = max <= 4 ? Math.max(2, max + (max % 2)) : Math.ceil(max / 4) * 4;
  const showTick = tickPlan(n, slot, Math.max(1, ...data.buckets.map((b) => bucketLabel(b.t, data.bucketSeconds).length)));
  const active = hover !== null ? data.buckets[hover] : null;
  const presentSeverities = STACK.filter((s) => data.buckets.some((b) => (b.counts[s] ?? 0) > 0));

  return (
    <div className="logs-histogram" ref={ref}>
      {width > 0 && (
        <svg
          width={width}
          height={height}
          role="img"
          aria-label={`Líneas de log por intervalo: ${formatCount(data.total)} en total`}
          onMouseLeave={() => setHover(null)}
        >
          {[0, 0.5, 1].map((f) => {
            const y = top + plotH - f * plotH;
            return (
              <g key={f} className="logs-hist-grid">
                <line x1={left} x2={width} y1={y} y2={y} />
                <text x={left - 6} y={y + 3.5} textAnchor="end">
                  {formatCount(Math.round(niceMax * f))}
                </text>
              </g>
            );
          })}
          {data.buckets.map((bucket, i) => {
            const x = left + i * slot + gap / 2;
            let y = top + plotH;
            const end = i + 1 < data.buckets.length ? data.buckets[i + 1].t : new Date(new Date(bucket.t).getTime() + data.bucketSeconds * 1000).toISOString();
            return (
              <g
                key={bucket.t}
                className={`logs-hist-bar${hover === i ? " is-active" : ""}${onZoom && bucket.total ? " is-clickable" : ""}`}
                onMouseEnter={() => setHover(i)}
                onClick={() => bucket.total && onZoom?.(bucket.t, end)}
              >
                <rect className="logs-hist-hit" x={left + i * slot} y={top} width={slot} height={plotH} />
                {STACK.map((sev) => {
                  const count = bucket.counts[sev] ?? 0;
                  if (!count) return null;
                  const h = Math.max(1, (count / niceMax) * plotH);
                  y -= h;
                  return <rect key={sev} className={`logs-hist-seg logs-fill-${sev}`} x={x} y={y} width={barW} height={h} />;
                })}
              </g>
            );
          })}
          {data.buckets.map((bucket, i) =>
            showTick(i) ? (
              <text
                key={`t-${bucket.t}`}
                className="logs-hist-tick"
                x={i === n - 1 ? left + (i + 1) * slot : i === 0 ? left : left + i * slot + slot / 2}
                y={height - 5}
                textAnchor={i === n - 1 ? "end" : i === 0 ? "start" : "middle"}
              >
                {bucketLabel(bucket.t, data.bucketSeconds)}
              </text>
            ) : null,
          )}
        </svg>
      )}
      {active && hover !== null && (
        <div
          className="logs-hist-tooltip"
          style={{ left: Math.min(Math.max(left + hover * slot + slot / 2, 90), Math.max(90, width - 90)) }}
          role="status"
        >
          <strong>{bucketLabel(active.t, Math.min(data.bucketSeconds, 59))}</strong>
          <span>{formatCount(active.total)} líneas</span>
          {STACK.filter((s) => active.counts[s]).map((s) => (
            <span key={s} className="logs-hist-tip-row">
              <i className={`logs-dot logs-fill-${s}`} aria-hidden="true" /> {SEVERITY_LABEL[s]}: {formatCount(active.counts[s] ?? 0)}
            </span>
          ))}
        </div>
      )}
      {legend && presentSeverities.length > 0 && (
        <ul className="logs-legend" aria-label="Leyenda">
          {presentSeverities.map((s) => (
            <li key={s}>
              <i className={`logs-dot logs-fill-${s}`} aria-hidden="true" /> {SEVERITY_LABEL[s]}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
