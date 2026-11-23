import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import type { FlameFunction, FlameNode, Flamegraph as FlamegraphData } from "./api";
import { formatNs, formatPercent, hashString } from "./format";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";

const ROW_HEIGHT = 20;
const MIN_WIDTH_PX = 0.6;
const LABEL_MIN_PX = 34;

interface Placed {
  node: FlameNode;
  depth: number;
  /** Start offset (ns) inside the focused subtree. */
  x: number;
  path: FlameNode[];
}

function layout(focus: FlameNode, path: FlameNode[]): { placed: Placed[]; maxDepth: number } {
  const placed: Placed[] = [];
  let maxDepth = 0;
  const visit = (node: FlameNode, depth: number, x: number, nodePath: FlameNode[]) => {
    placed.push({ node, depth, x, path: nodePath });
    maxDepth = Math.max(maxDepth, depth);
    let cx = x;
    for (const child of node.c) {
      visit(child, depth + 1, cx, [...nodePath, child]);
      cx += child.t;
    }
  };
  if (focus.f < 0) {
    let cx = 0;
    for (const child of focus.c) {
      visit(child, 0, cx, [child]);
      cx += child.t;
    }
  } else {
    visit(focus, 0, 0, path);
  }
  return { placed, maxDepth };
}

function label(fn: FlameFunction | undefined): string {
  return fn ? fn.function : "(raíz)";
}

function matches(fn: FlameFunction | undefined, query: string): boolean {
  if (!fn || !query) return false;
  const q = query.toLowerCase();
  return fn.function.toLowerCase().includes(q) || fn.package.toLowerCase().includes(q);
}

interface Hover {
  placed: Placed;
  x: number;
  y: number;
}

/** Icicle flame graph: callers on top, callees below; width = total time. Click to zoom, search to highlight. */
export function Flamegraph({ graph, emptyText = "Sin muestras en este hilo." }: { graph: FlamegraphData; emptyText?: string }) {
  const [path, setPath] = useState<FlameNode[]>([]);
  const [query, setQuery] = useState("");
  const [hover, setHover] = useState<Hover | null>(null);
  const [width, setWidth] = useState(0);
  const boxRef = useRef<HTMLDivElement>(null);

  // Reset the zoom when another graph (profile, thread, filters) is shown.
  useEffect(() => setPath([]), [graph]);

  useEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    ro.observe(el);
    setWidth(el.clientWidth);
    return () => ro.disconnect();
  }, []);

  const focus = path.length ? path[path.length - 1] : graph.root;
  const { placed, maxDepth } = useMemo(() => layout(focus, path), [focus, path]);
  const scale = focus.t > 0 && width > 0 ? width / focus.t : 0;
  const total = graph.root.t;

  const matchStats = useMemo(() => {
    if (!query) return null;
    let count = 0;
    let ns = 0;
    // Time of matching frames, counted once per branch (outermost match).
    const visit = (node: FlameNode, inside: boolean) => {
      const hit = matches(graph.functions[node.f], query);
      if (hit) count++;
      if (hit && !inside) ns += node.t;
      node.c.forEach((c) => visit(c, inside || hit));
    };
    graph.root.c.forEach((c) => visit(c, false));
    return { count, ns };
  }, [graph, query]);

  const onMove = (e: MouseEvent<HTMLDivElement>, p: Placed) => {
    const box = boxRef.current?.getBoundingClientRect();
    if (!box) return;
    setHover({ placed: p, x: e.clientX - box.left, y: e.clientY - box.top });
  };

  if (!graph.root.t || graph.root.c.length === 0) {
    return <p className="muted pf-empty-graph">{emptyText}</p>;
  }

  const hoverFn = hover ? graph.functions[hover.placed.node.f] : undefined;
  return (
    <div className="pf-flame">
      <div className="pf-flame-toolbar">
        <Input
          className="h-8 px-2 text-[13px] pf-flame-search"
          type="search"
          placeholder="Buscar función o paquete…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Buscar en el flame graph"
        />
        {matchStats && (
          <span className="muted small">
            {matchStats.count} coincidencia{matchStats.count === 1 ? "" : "s"} · {formatPercent(matchStats.ns, total)} del tiempo
          </span>
        )}
        <span className="pf-legend small muted" aria-hidden="true">
          <span className="pf-swatch pf-app" /> Tu código
          <span className="pf-swatch pf-lib" /> Librerías y runtime
        </span>
      </div>
      <nav className="pf-flame-crumbs small" aria-label="Zoom del flame graph">
        <Button type="button" variant="ghost" size="sm" onClick={() => setPath([])} disabled={!path.length}>
          Todo ({formatNs(total)})
        </Button>
        {path.map((node, i) => (
          <span key={i} className="pf-crumb">
            <span aria-hidden="true">›</span>
            <Button
              type="button"
              variant="ghost" size="sm" className="mono"
              onClick={() => setPath(path.slice(0, i + 1))}
              disabled={i === path.length - 1}
            >
              {label(graph.functions[node.f])}
            </Button>
          </span>
        ))}
      </nav>
      <div
        ref={boxRef}
        className={`pf-flame-canvas${query ? " is-searching" : ""}`}
        style={{ height: (maxDepth + 1) * ROW_HEIGHT + 2 }}
        onMouseLeave={() => setHover(null)}
        aria-hidden="true"
      >
        {scale > 0 &&
          placed.map((p, i) => {
            const w = p.node.t * scale;
            if (w < MIN_WIDTH_PX) return null;
            const fn = graph.functions[p.node.f];
            const shade = hashString(fn?.package || fn?.function || "") % 4;
            const cls = [
              "pf-node",
              fn?.inApp ? "pf-app" : "pf-lib",
              `pf-shade-${shade}`,
              query && matches(fn, query) ? "is-match" : "",
            ].join(" ");
            return (
              <div
                key={i}
                className={cls}
                style={{ left: p.x * scale, width: Math.max(w - 1, MIN_WIDTH_PX), top: p.depth * ROW_HEIGHT }}
                onClick={() => setPath(p.path)}
                onMouseMove={(e) => onMove(e, p)}
              >
                {w >= LABEL_MIN_PX && <span className="pf-node-label">{label(fn)}</span>}
              </div>
            );
          })}
        {hover && hoverFn && (
          <div
            className="pf-tooltip"
            style={{
              left: Math.min(hover.x + 14, Math.max(0, width - 320)),
              top: hover.y + 16,
            }}
          >
            <div className="pf-tooltip-fn mono">{hoverFn.function}</div>
            {hoverFn.package && <div className="muted small mono">{hoverFn.package}</div>}
            {hoverFn.filename && (
              <div className="muted small mono">
                {hoverFn.filename}
                {hoverFn.lineno ? `:${hoverFn.lineno}` : ""}
              </div>
            )}
            <dl className="pf-tooltip-stats small">
              <dt>Total</dt>
              <dd>
                {formatNs(hover.placed.node.t)} · {formatPercent(hover.placed.node.t, total)}
              </dd>
              <dt>Propio</dt>
              <dd>{formatNs(hover.placed.node.s)}</dd>
              <dt>Muestras</dt>
              <dd>{hover.placed.node.n}</dd>
            </dl>
            <div className="muted small">{hoverFn.inApp ? "Tu código" : "Librería / runtime"} · clic para hacer zoom</div>
          </div>
        )}
      </div>
      {graph.prunedNodes > 0 && (
        <p className="muted small">Se omitieron {graph.prunedNodes} llamadas con menos del 0,05 % del tiempo.</p>
      )}
    </div>
  );
}

export interface FunctionTotal {
  fn: FlameFunction;
  selfNs: number;
  totalNs: number;
}

/** Self/total time per function of a call tree (total counted once per stack, so recursion is not doubled). */
export function functionTotals(graph: FlamegraphData): FunctionTotal[] {
  const totals = new Map<number, FunctionTotal>();
  const visit = (node: FlameNode, onPath: Set<number>) => {
    let entry = totals.get(node.f);
    if (!entry) {
      entry = { fn: graph.functions[node.f], selfNs: 0, totalNs: 0 };
      totals.set(node.f, entry);
    }
    entry.selfNs += node.s;
    const recursive = onPath.has(node.f);
    if (!recursive) entry.totalNs += node.t;
    if (!recursive) onPath.add(node.f);
    node.c.forEach((c) => visit(c, onPath));
    if (!recursive) onPath.delete(node.f);
  };
  graph.root.c.forEach((c) => visit(c, new Set()));
  return [...totals.values()].sort((a, b) => b.selfNs - a.selfNs);
}

/** Accessible companion of the flame graph: functions by self time. */
export function FunctionTotalsTable({ graph, limit = 15 }: { graph: FlamegraphData; limit?: number }) {
  const rows = useMemo(() => functionTotals(graph).slice(0, limit), [graph, limit]);
  if (!rows.length) return null;
  return (
    <div className="table-scroll">
      <table className="data-table pf-table">
        <caption className="sr-only">Funciones con más tiempo propio</caption>
        <thead>
          <tr>
            <th>Función</th>
            <th className="pf-num">Tiempo propio</th>
            <th className="pf-num">Tiempo total</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.fn.fingerprint}>
              <td>
                <FunctionName fn={r.fn} />
              </td>
              <td className="pf-num">
                {formatNs(r.selfNs)} <span className="muted">· {formatPercent(r.selfNs, graph.root.t)}</span>
              </td>
              <td className="pf-num">{formatNs(r.totalNs)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function FunctionName({ fn }: { fn: { function: string; package: string; inApp: boolean } }) {
  return (
    <span className="pf-fn">
      <span className={`pf-dot ${fn.inApp ? "pf-app" : "pf-lib"}`} aria-hidden="true" />
      <span className="mono pf-fn-name">{fn.function}</span>
      {fn.package && <span className="muted small mono pf-fn-pkg">{fn.package}</span>}
      <span className="sr-only">{fn.inApp ? " (tu código)" : " (librería)"}</span>
    </span>
  );
}
