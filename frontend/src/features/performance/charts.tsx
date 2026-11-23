import { useLayoutEffect, useRef, useState } from "react";
import { formatTokens } from "./shared";
import { tickPlan } from "../../components/Charts";

/** Categorical slots in fixed order (validated reference palette); the 7th+ series fold into "otros" (gray). */
export const SERIES_VARS = ["--perf-s1", "--perf-s2", "--perf-s3", "--perf-s4", "--perf-s5", "--perf-s6"];
const OTHERS = "otros";

export function seriesColor(groups: string[], name: string): string {
  if (name === OTHERS) return "var(--perf-s-other)";
  const i = groups.filter((g) => g !== OTHERS).indexOf(name);
  return `var(${SERIES_VARS[i] ?? "--perf-s-other"})`;
}

function useWidth(): [React.RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement>(null);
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

interface StackedBarsProps {
  groups: string[];
  points: { t: string; values: Record<string, number> }[];
  formatTime: (d: Date) => string;
  label: string;
  height?: number;
  format?: (n: number) => string;
}

/** Stacked bars per time bucket with a legend and a per-bucket tooltip (one y axis, tokens). */
export function StackedBars({ groups, points, formatTime, label, height = 170, format = formatTokens }: StackedBarsProps) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const totals = points.map((p) => groups.reduce((a, g) => a + (p.values[g] ?? 0), 0));
  const max = Math.max(...totals, 0);
  const left = 44;
  const bottom = 20;
  const top = 8;
  const plotW = Math.max(0, width - left);
  const plotH = height - bottom - top;
  const n = points.length || 1;
  const slot = plotW / n;
  const gap = Math.min(3, slot * 0.25);
  const barW = Math.max(1, slot - gap);
  const scale = max > 0 ? plotH / max : 0;
  const showTick = tickPlan(n, slot, Math.max(1, ...points.map((p) => formatTime(new Date(p.t)).length)));
  const grand = totals.reduce((a, b) => a + b, 0);

  return (
    <div className="perf-chart">
      <ul className="perf-legend" aria-label="Leyenda">
        {groups.map((g) => (
          <li key={g}>
            <span className="perf-swatch" style={{ background: seriesColor(groups, g) }} aria-hidden="true" />
            {g}
          </li>
        ))}
      </ul>
      <div ref={ref} className="perf-chart-plot" onMouseLeave={() => setHover(null)}>
        {width > 0 && (
          <svg width={width} height={height} role="img" aria-label={`${label}: ${format(grand)} en total`}>
            {[0, 0.5, 1].map((f) => {
              const y = top + plotH - f * plotH;
              return (
                <g key={f} className="barchart-grid">
                  <line x1={left} x2={width} y1={y} y2={y} />
                  <text x={left - 8} y={y + 3.5} textAnchor="end">
                    {format(Math.round(max * f))}
                  </text>
                </g>
              );
            })}
            {points.map((p, i) => {
              let y = top + plotH;
              const x = left + i * slot + gap / 2;
              const segs = groups
                .map((g) => ({ g, v: p.values[g] ?? 0 }))
                .filter((s) => s.v > 0)
                .map((s, j, all) => {
                  const h = Math.max(1, s.v * scale);
                  y -= h;
                  const isTop = j === all.length - 1;
                  return (
                    <rect
                      key={s.g}
                      x={x}
                      y={y}
                      width={barW}
                      height={Math.max(0.5, h - (isTop ? 0 : 1))}
                      rx={isTop ? Math.min(3, barW / 2) : 0}
                      fill={seriesColor(groups, s.g)}
                      className={hover === i ? "is-active" : undefined}
                    />
                  );
                });
              return (
                <g key={p.t} onMouseEnter={() => setHover(i)}>
                  <rect className="barchart-hit" x={left + i * slot} y={top} width={slot} height={plotH} />
                  {segs}
                  {showTick(i) && (
                    <text
                      className="barchart-tick"
                      x={i === n - 1 ? x + barW : i === 0 ? x : x + barW / 2}
                      y={height - 5}
                      textAnchor={i === n - 1 ? "end" : i === 0 ? "start" : "middle"}
                    >
                      {formatTime(new Date(p.t))}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
        )}
        {hover !== null && points[hover] && (
          <div
            className="chart-tooltip perf-tooltip"
            style={{ left: Math.min(Math.max(left + hover * slot + slot / 2, 90), Math.max(90, width - 90)) }}
            role="status"
          >
            <strong>{formatTime(new Date(points[hover].t))}</strong>
            {groups
              .filter((g) => (points[hover].values[g] ?? 0) > 0)
              .map((g) => (
                <span key={g} className="perf-tooltip-row">
                  <span className="perf-swatch" style={{ background: seriesColor(groups, g) }} aria-hidden="true" />
                  {g}
                  <b>{format(points[hover].values[g])}</b>
                </span>
              ))}
            {totals[hover] === 0 && <span className="muted">Sin datos</span>}
          </div>
        )}
      </div>
    </div>
  );
}

export function bucketFormatter(bucketSeconds: number): (d: Date) => string {
  if (bucketSeconds < 3600) return (d) => d.toLocaleTimeString("es-PE", { hour: "2-digit", minute: "2-digit" });
  return (d) => d.toLocaleString("es-PE", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}
