import { useLayoutEffect, useRef, useState, type MouseEvent } from "react";
import { formatHour, shortDateTime } from "../../lib/time";
import type { Incident, MetricAlert } from "./api";
import { formatValue } from "./labels";

interface Props {
  series: { at: string; value: number }[];
  alert: Pick<MetricAlert, "criticalThreshold" | "warningThreshold" | "resolveThreshold" | "thresholdType">;
  incidents: Incident[];
  unit: string;
  height?: number;
}

const HOURS = 24;

/** Last 24 h of evaluated values with threshold lines and shaded incident periods. Non-finite thresholds are not drawn. */
export function MetricChart({ series, alert, incidents, unit, height = 170 }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [hover, setHover] = useState<number | null>(null);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    setWidth(el.clientWidth);
    const ro = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const end = Date.now();
  const start = end - HOURS * 3600_000;
  const points = series.map((p) => ({ t: new Date(p.at).getTime(), v: p.value })).filter((p) => p.t >= start);
  const thresholds = [
    { v: alert.criticalThreshold, cls: "is-critical", label: "Crítico" },
    ...(alert.warningThreshold !== null ? [{ v: alert.warningThreshold, cls: "is-warning", label: "Advertencia" }] : []),
    ...(alert.resolveThreshold !== null ? [{ v: alert.resolveThreshold, cls: "is-resolve", label: "Resolución" }] : []),
  ].filter((t) => Number.isFinite(t.v));
  const max = Math.max(1, ...points.map((p) => p.v), ...thresholds.map((t) => t.v)) * 1.12;
  const left = 40;
  const right = 8;
  const top = 8;
  const bottom = 20;
  const plotW = Math.max(0, width - left - right);
  const plotH = height - top - bottom;
  const x = (t: number) => left + ((t - start) / (end - start)) * plotW;
  const y = (v: number) => top + plotH - (v / max) * plotH;
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)} ${y(p.v).toFixed(1)}`).join(" ");
  const ticks = Array.from({ length: 5 }, (_, i) => start + (i * (end - start)) / 4);
  const active = hover !== null ? points[hover] : null;

  const onMove = (e: MouseEvent<SVGSVGElement>) => {
    if (!points.length) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const t = start + ((e.clientX - rect.left - left) / plotW) * (end - start);
    let best = 0;
    points.forEach((p, i) => {
      if (Math.abs(p.t - t) < Math.abs(points[best].t - t)) best = i;
    });
    setHover(best);
  };

  return (
    <div className="al-chart" ref={ref}>
      {width > 0 && (
        <svg
          width={width}
          height={height}
          role="img"
          aria-label={`Valores de las últimas 24 horas: ${points.length} mediciones, máximo ${formatValue(Math.max(0, ...points.map((p) => p.v)))} ${unit}`}
          onMouseMove={onMove}
          onMouseLeave={() => setHover(null)}
        >
          {incidents
            .filter((inc) => (inc.resolvedAt ? new Date(inc.resolvedAt).getTime() : end) >= start)
            .map((inc) => {
              const x1 = x(Math.max(start, new Date(inc.startedAt).getTime()));
              const x2 = x(inc.resolvedAt ? new Date(inc.resolvedAt).getTime() : end);
              return <rect key={inc.id} className={`al-chart-incident is-${inc.severity}`} x={x1} y={top} width={Math.max(2, x2 - x1)} height={plotH} />;
            })}
          {[0, 0.5, 1].map((f) => (
            <g key={f} className="barchart-grid">
              <line x1={left} x2={width - right} y1={top + plotH - f * plotH} y2={top + plotH - f * plotH} />
              <text x={left - 6} y={top + plotH - f * plotH + 3.5} textAnchor="end">
                {formatValue(Math.round(max * f))}
              </text>
            </g>
          ))}
          {thresholds.map((t) => (
            // Positioned with a transform so the line glides while the threshold is being edited.
            <g key={t.cls} className={`al-chart-threshold ${t.cls}`} style={{ transform: `translateY(${y(t.v).toFixed(1)}px)` }}>
              <line x1={left} x2={width - right} y1={0} y2={0} />
              <text x={width - right - 2} y={-4} textAnchor="end">
                {t.label} {formatValue(t.v)}
              </text>
            </g>
          ))}
          {points.length > 0 && <path className="al-chart-line" d={path} />}
          {points.length > 0 && <circle className="sparkline-lamp" cx={x(points[points.length - 1].t)} cy={y(points[points.length - 1].v)} r={3} />}
          {active && <circle className="al-chart-dot" cx={x(active.t)} cy={y(active.v)} r={3.5} />}
          {ticks.map((t, i) => (
            <text key={t} className="barchart-tick" x={x(t)} y={height - 5} textAnchor={i === 0 ? "start" : i === ticks.length - 1 ? "end" : "middle"}>
              {formatHour(new Date(t))}
            </text>
          ))}
          {!points.length && (
            <text className="al-chart-empty" x={left + plotW / 2} y={top + plotH / 2} textAnchor="middle">
              Sin mediciones todavía: el worker evalúa la alerta cada minuto.
            </text>
          )}
        </svg>
      )}
      {active && (
        <div className="chart-tooltip" role="status" style={{ left: Math.min(Math.max(x(active.t), 70), width - 70) }}>
          <strong>{formatValue(active.v)}</strong> {unit}
          <span>{shortDateTime(active.t)}</span>
        </div>
      )}
    </div>
  );
}
