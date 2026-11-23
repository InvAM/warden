import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type RefObject } from "react";
import { formatCount } from "../lib/format";

interface SparklineProps {
  data: number[];
  width?: number;
  height?: number;
  /** Accessible description; defaults to a total summary. */
  label?: string;
  className?: string;
}

/** Tiny area chart. The last point (now) is marked with the green "lamp". */
export function Sparkline({ data, width = 120, height = 28, label, className }: SparklineProps) {
  const values = data.length ? data : [0];
  const max = Math.max(...values, 1);
  const total = values.reduce((a, b) => a + b, 0);
  const pad = 3;
  const step = values.length > 1 ? (width - pad * 2) / (values.length - 1) : 0;
  const y = (v: number) => height - pad - (v / max) * (height - pad * 2);
  const pts = values.map((v, i) => [pad + i * step, y(v)] as const);
  const line = pts.map(([x, yy], i) => `${i ? "L" : "M"}${x.toFixed(1)} ${yy.toFixed(1)}`).join(" ");
  const area = `${line} L${pts[pts.length - 1][0].toFixed(1)} ${height - pad} L${pad} ${height - pad} Z`;
  const [lx, ly] = pts[pts.length - 1];
  const empty = total === 0;
  return (
    <svg
      className={`sparkline${empty ? " is-empty" : ""}${className ? ` ${className}` : ""}`}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={label ?? `${formatCount(total)} eventos en las últimas 24 horas`}
    >
      {!empty && <path className="sparkline-area" d={area} />}
      <path className="sparkline-line" d={line} />
      {!empty && values[values.length - 1] > 0 && <circle className="sparkline-lamp" cx={lx} cy={ly} r={2.6} />}
    </svg>
  );
}

function useWidth<T extends HTMLElement>(): [RefObject<T | null>, number] {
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
  return [ref, w];
}

interface BarChartProps {
  data: number[];
  /** Start time of each bucket. */
  buckets: Date[];
  formatBucket: (d: Date) => string;
  /** Label for the axis ticks (shorter). */
  formatTick: (d: Date) => string;
  height?: number;
  unit?: string;
  label: string;
}

/**
 * Which x labels fit without touching: `show(i)` for a chart of `n` slots of `slot` px whose longest label has
 * `chars` characters (11px tabular text). The first label is anchored to the left edge and the last to the right
 * one, so their neighbours need room for a label and a half.
 */
export function tickPlan(n: number, slot: number, chars: number, atLeastEvery = 1): (i: number) => boolean {
  const labelW = chars * 6.2 + 14;
  const every = Math.max(1, atLeastEvery, slot > 0 ? Math.ceil(labelW / slot) : n);
  const room = labelW * 1.5;
  return (i) => i === 0 || i === n - 1 || (i % every === 0 && i * slot >= room && (n - 1 - i) * slot >= room);
}

/** Bar chart with gridlines, sparse ticks and a hover tooltip. */
export function BarChart({ data, buckets, formatBucket, formatTick, height = 132, unit = "eventos", label }: BarChartProps) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const [focusIdx, setFocusIdx] = useState<number | null>(null);
  const max = Math.max(...data, 0);
  // Even, at least 2: the middle grid label (niceMax / 2) is then a whole number distinct from 0 and the top.
  const niceMax = max <= 4 ? Math.max(2, max + (max % 2)) : Math.ceil(max / 4) * 4;
  const total = data.reduce((a, b) => a + b, 0);
  const left = 34;
  const bottom = 20;
  const top = 8;
  const plotW = Math.max(0, width - left);
  const plotH = height - bottom - top;
  const n = data.length || 1;
  const slot = plotW / n;
  const gap = Math.min(4, slot * 0.25);
  const barW = Math.max(1, slot - gap);
  const showTick = tickPlan(n, slot, Math.max(1, ...buckets.map((b) => formatTick(b).length)));
  const active = hover ?? focusIdx;

  useEffect(() => setFocusIdx(null), [data]);

  const onKey = (e: KeyboardEvent) => {
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      e.preventDefault();
      setFocusIdx((i) => {
        const cur = i ?? (e.key === "ArrowRight" ? -1 : n);
        return Math.min(n - 1, Math.max(0, cur + (e.key === "ArrowRight" ? 1 : -1)));
      });
    } else if (e.key === "Escape") setFocusIdx(null);
  };

  return (
    <div className="barchart" ref={ref}>
      {width > 0 && (
        <svg
          width={width}
          height={height}
          role="img"
          aria-label={`${label}: ${formatCount(total)} ${unit} en total, máximo ${formatCount(max)}`}
          tabIndex={0}
          onKeyDown={onKey}
          onBlur={() => setFocusIdx(null)}
          onMouseLeave={() => setHover(null)}
        >
          {[0, 0.5, 1].map((f) => {
            const yy = top + plotH - f * plotH;
            return (
              <g key={f} className="barchart-grid">
                <line x1={left} x2={width} y1={yy} y2={yy} />
                <text x={left - 8} y={yy + 3.5} textAnchor="end">
                  {formatCount(Math.round(niceMax * f))}
                </text>
              </g>
            );
          })}
          {data.map((v, i) => {
            const h = v > 0 ? Math.max(2, (v / niceMax) * plotH) : 0;
            const x = left + i * slot + gap / 2;
            const isLast = i === n - 1;
            return (
              <g key={i} onMouseEnter={() => setHover(i)}>
                <rect className="barchart-hit" x={left + i * slot} y={top} width={slot} height={plotH} />
                {v === 0 && <rect className="barchart-zero" x={x} y={top + plotH - 1} width={barW} height={1} />}
                {v > 0 && (
                  <rect
                    className={`barchart-bar${isLast ? " is-now" : ""}${active === i ? " is-active" : ""}`}
                    x={x}
                    y={top + plotH - h}
                    width={barW}
                    height={h}
                    rx={Math.min(2, barW / 2)}
                  />
                )}
                {showTick(i) && (
                  <text
                    className="barchart-tick"
                    // First and last labels anchor to the plot edges so no text spills outside the chart and its focus ring.
                    x={isLast ? x + barW : i === 0 ? x : x + barW / 2}
                    y={height - 5}
                    textAnchor={isLast ? "end" : i === 0 ? "start" : "middle"}
                  >
                    {formatTick(buckets[i])}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
      )}
      {active !== null && width > 0 && (
        <div
          className="chart-tooltip"
          role="status"
          style={{
            left: Math.min(Math.max(left + active * slot + slot / 2, 70), width - 70),
          }}
        >
          <strong>{formatCount(data[active])}</strong> {data[active] === 1 ? singular(unit) : unit}
          <span>{formatBucket(buckets[active])}</span>
        </div>
      )}
    </div>
  );
}

/** Spanish singular of a plural unit: "transacciones" → "transacción", "eventos" → "evento". */
function singular(unit: string): string {
  if (unit.endsWith("ciones")) return unit.slice(0, -6) + "ción";
  if (unit.endsWith("es") && /[rnl]es$/.test(unit)) return unit.slice(0, -2);
  return unit.replace(/s$/, "");
}
