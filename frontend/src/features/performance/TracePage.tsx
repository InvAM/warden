import { Term } from "../../components/Term";
import { useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useOrg } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { ErrorState, KVTable, LevelBadge, LoadingBlock, RelTime } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { stringify } from "../../lib/format";
import { perfApi, type Trace, type TraceError } from "./api";
import { formatMs, formatTokens, isHiddenDataKey } from "./shared";
import "./performance.css";
import { buttonVariants } from "../../components/ui/button";
import { Kpi, KpiRow } from "../../components/Kpi";
import { Disclosure } from "../../components/Disclosure";
import { Badge } from "../../components/ui/badge";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "../../components/ui/sheet";

interface Node {
  id: string;
  parent: string | null;
  kind: "transaction" | "span";
  op: string;
  label: string;
  project: string | null;
  start: number;
  duration: number;
  status: string | null;
  failure: boolean;
  data: Record<string, unknown>;
  eventId?: string;
  profileId?: string | null;
  children: Node[];
  depth: number;
}

const FAILURE_FREE = new Set(["", "ok", "unknown", "cancelled"]);

function buildTree(trace: Trace): Node[] {
  const nodes = new Map<string, Node>();
  for (const t of trace.transactions) {
    nodes.set(t.spanId, {
      id: t.spanId,
      parent: t.parentSpanId,
      kind: "transaction",
      op: t.op,
      label: t.name,
      project: t.projectSlug,
      start: Date.parse(t.startTimestamp),
      duration: t.durationMs,
      status: t.status,
      failure: t.isFailure,
      data: {},
      eventId: t.eventId,
      profileId: t.profileId,
      children: [],
      depth: 0,
    });
  }
  for (const s of trace.spans) {
    if (nodes.has(s.spanId)) continue;
    nodes.set(s.spanId, {
      id: s.spanId,
      parent: s.parentSpanId,
      kind: "span",
      op: s.op,
      label: s.description,
      project: s.projectSlug,
      start: Date.parse(s.startTimestamp),
      duration: s.durationMs,
      status: s.status,
      failure: !FAILURE_FREE.has(s.status ?? ""),
      data: s.data ?? {},
      children: [],
      depth: 0,
    });
  }
  const roots: Node[] = [];
  for (const n of nodes.values()) {
    const parent = n.parent ? nodes.get(n.parent) : undefined;
    if (parent && parent !== n) parent.children.push(n);
    else roots.push(n);
  }
  const visit = (n: Node, depth: number, seen: Set<string>) => {
    n.depth = depth;
    n.children.sort((a, b) => a.start - b.start);
    for (const c of n.children) if (!seen.has(c.id)) visit(c, depth + 1, seen.add(c.id));
  };
  roots.sort((a, b) => a.start - b.start);
  roots.forEach((r) => visit(r, 0, new Set([r.id])));
  return roots;
}

/** Duration label: after the bar, before it when the bar reaches the right edge, inside it when it spans both. */
function durationLabel(left: number, width: number): React.CSSProperties {
  const end = left + width;
  if (end <= 82) return { left: `${end}%`, marginLeft: 6 };
  if (left >= 18) return { right: `${100 - left}%`, marginRight: 6 };
  return { right: `${Math.max(0, 100 - end)}%`, marginRight: 6 };
}

function tokenSummary(data: Record<string, unknown>): string | null {
  const num = (k: string) => (typeof data[k] === "number" ? (data[k] as number) : null);
  const input = num("gen_ai.usage.input_tokens");
  const output = num("gen_ai.usage.output_tokens");
  if (input === null && output === null) return null;
  const cached = num("gen_ai.usage.input_tokens.cached");
  return `${formatTokens(input ?? 0)} entrada · ${formatTokens(output ?? 0)} salida${cached ? ` · ${formatTokens(cached)} en caché` : ""}`;
}

export function TracePage() {
  const { org } = useOrg();
  const { traceId = "" } = useParams();
  const [params] = useSearchParams();
  useDocumentTitle(`Traza ${traceId.slice(0, 8)}`);
  const state = useAsync(() => perfApi.trace(org.slug, traceId), [org.slug, traceId]);
  const [selected, setSelected] = useState<string | null>(params.get("span"));
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const trace = state.data;

  const roots = useMemo(() => (trace ? buildTree(trace) : []), [trace]);
  const rows = useMemo(() => {
    const out: Node[] = [];
    const walk = (n: Node) => {
      out.push(n);
      if (!collapsed.has(n.id)) n.children.forEach(walk);
    };
    roots.forEach(walk);
    return out;
  }, [roots, collapsed]);
  const errorsBySpan = useMemo(() => {
    const map = new Map<string, TraceError[]>();
    for (const e of trace?.errors ?? []) if (e.spanId) map.set(e.spanId, [...(map.get(e.spanId) ?? []), e]);
    return map;
  }, [trace]);

  if (state.error) {
    return (
      <div className="page page-wide perf-page">
        <PageHeader title="Traza" crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: "Traza" }]} />
        <ErrorState title={state.errorStatus === 404 ? "Traza no encontrada" : undefined} message={state.error} onRetry={state.reload} />
      </div>
    );
  }
  if (!trace)
    return (
      <div className="page page-wide perf-page">
        <LoadingBlock rows={8} />
      </div>
    );

  const t0 = Date.parse(trace.startTimestamp);
  const total = Math.max(trace.durationMs, 1);
  const node = rows.find((r) => r.id === selected) ?? null;
  const rootTxn = trace.transactions.find((t) => !t.parentSpanId) ?? trace.transactions[0];
  const failed = trace.errors.length > 0 || trace.transactions.some((t) => t.isFailure);
  const allNodes = new Set<string>();
  const collect = (n: Node) => {
    allNodes.add(n.id);
    n.children.forEach(collect);
  };
  roots.forEach(collect);
  const orphanErrors = trace.errors.filter((e) => !e.spanId || !allNodes.has(e.spanId));

  const toggle = (id: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div className="page page-wide perf-page">
      <PageHeader
        title={
          <span className="title-with-icon">
            <span className="mono">{rootTxn?.name ?? "Traza"}</span>
            {failed ? <Badge variant="destructive">Con fallas</Badge> : <Badge>OK</Badge>}
          </span>
        }
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: `Traza ${trace.traceId.slice(0, 8)}` }]}
        description={`${trace.projects.map((p) => p.name).join(", ") || "Sin proyecto"} · ${rootTxn?.op ?? "operación"} · haz clic en una fila para ver su detalle.`}
      />
      <KpiRow>
        <Kpi label="Duración" value={formatMs(trace.durationMs)} />
        <Kpi label={<Term k="paso">Pasos</Term>} value={trace.spans.length} hint={trace.transactions.length > 1 ? `${trace.transactions.length} transacciones` : undefined} />
        <Kpi label="Errores" value={trace.errors.length} tone={trace.errors.length ? "bad" : undefined} />
      </KpiRow>
      {trace.truncated && <p className="callout callout-sm">La traza es muy grande: se muestra una parte.</p>}

      <section className="panel perf-waterfall" aria-label="Cascada de la traza">
        <div className="wf-head" aria-hidden="true">
          <span>Operación</span>
          <span className="wf-scale">
            <span>0</span>
            <span>{formatMs(total / 2)}</span>
            <span>{formatMs(total)}</span>
          </span>
        </div>
        <ul className="wf-rows" role="tree">
          {rows.map((n) => {
            const left = ((n.start - t0) / total) * 100;
            const width = Math.max((n.duration / total) * 100, 0.3);
            const errs = errorsBySpan.get(n.id) ?? [];
            const tokens = tokenSummary(n.data);
            return (
              <li
                key={n.id}
                role="treeitem"
                aria-expanded={n.children.length ? !collapsed.has(n.id) : undefined}
                aria-selected={selected === n.id}
                className={`wf-row${selected === n.id ? " is-selected" : ""}${n.kind === "transaction" ? " is-txn" : ""}`}
              >
                <div className="wf-label" style={{ paddingLeft: 6 + n.depth * 14 }}>
                  {n.children.length > 0 ? (
                    <button
                      type="button"
                      className="wf-toggle"
                      aria-label={collapsed.has(n.id) ? "Expandir" : "Contraer"}
                      onClick={() => toggle(n.id)}
                    >
                      <Icon name={collapsed.has(n.id) ? "chevronRight" : "chevronDown"} size={12} />
                    </button>
                  ) : (
                    <span className="wf-toggle" />
                  )}
                  <button type="button" className="wf-select" onClick={() => setSelected(n.id)} title={`${n.op} ${n.label}`}>
                    <span className={`wf-op wf-op-${n.op.split(".")[0] || "default"}`}>{n.op || "span"}</span>
                    <span className="wf-desc">{n.label}</span>
                    {n.kind === "transaction" && n.project && <span className="wf-project">{n.project}</span>}
                    {tokens && <span className="wf-tokens">{tokens}</span>}
                    {errs.length > 0 && (
                      <span className="wf-error" title={errs.map((e) => e.title).join("\n")}>
                        <Icon name="alert" size={12} /> {errs.length}
                      </span>
                    )}
                  </button>
                </div>
                <div className="wf-track" onClick={() => setSelected(n.id)}>
                  <span
                    className={`wf-bar${n.failure ? " is-failure" : ""}${n.kind === "transaction" ? " is-txn" : ""}`}
                    style={{ left: `${Math.min(left, 99.7)}%`, width: `${Math.min(width, 100 - Math.min(left, 99.7))}%` }}
                  />
                  <span className={`wf-dur${left + width > 82 && left < 18 ? " is-inside" : ""}`} style={durationLabel(left, width)}>
                    {formatMs(n.duration)}
                  </span>
                </div>
              </li>
            );
          })}
        </ul>
      </section>

      <Sheet open={!!node} onOpenChange={(open) => !open && setSelected(null)}>
        <SheetContent side="right" className="w-[min(94vw,480px)] gap-4 overflow-y-auto bg-card p-5 text-foreground" closeLabel="Cerrar detalle">
          <SheetTitle className="sr-only">Detalle del paso</SheetTitle>
          <SheetDescription className="sr-only">Duración, estado, errores y datos técnicos del paso seleccionado</SheetDescription>
          {node && <SpanDetail org={org.slug} node={node} offset={node.start - t0} errors={errorsBySpan.get(node.id) ?? []} />}
        </SheetContent>
      </Sheet>

      {orphanErrors.length > 0 && (
        <section className="panel perf-panel" aria-labelledby="trace-errors">
          <h2 id="trace-errors" className="panel-title">
            Errores de la traza sin un paso asociado
          </h2>
          <ErrorList org={org.slug} errors={orphanErrors} />
        </section>
      )}
    </div>
  );
}

function ErrorList({ org, errors }: { org: string; errors: TraceError[] }) {
  return (
    <ul className="perf-errors">
      {errors.map((e) => (
        <li key={e.eventId}>
          <LevelBadge level={e.level} />
          <Link to={`/${org}/${e.projectSlug}/issues/${e.issueId}`}>{e.title}</Link>
          <span className="muted small">
            {e.shortId} · <RelTime value={e.timestamp} />
          </span>
        </li>
      ))}
    </ul>
  );
}

function SpanDetail({ org, node, offset, errors }: { org: string; node: Node; offset: number; errors: TraceError[] }) {
  const visible = Object.entries(node.data).filter(([k]) => !isHiddenDataKey(k));
  const hidden = Object.keys(node.data).length - visible.length;
  return (
    <section className="flex flex-col gap-3" aria-labelledby="span-detail">
      <h2 id="span-detail" className="panel-title pr-10">
        {node.kind === "transaction" ? "Transacción" : "Paso"} <code>{node.op}</code>
      </h2>
      <KVTable
        mono={false}
        rows={[
          ["Descripción", node.label || "—"],
          ["Duración", formatMs(node.duration)],
          ["Empieza", `+${formatMs(offset)} desde el inicio de la traza`],
          ["Estado", node.status || "—"],
          ["Proyecto", node.project || "—"],
        ]}
      />
      <Disclosure
        variant="plain"
        icon="braces"
        title="Detalles técnicos"
        hint={`ID del paso${visible.length ? ` y ${visible.length} atributo${visible.length === 1 ? "" : "s"}` : ""}`}
      >
        <KVTable rows={[["ID del paso (span)", node.id], ...visible.map(([k, v]) => [k, stringify(v)] as [string, string])]} />
      </Disclosure>
      {node.profileId && node.project && (
        <p>
          <Link className={buttonVariants({ variant: "outline", size: "sm" })} to={`/${org}/${node.project}/profiling/profiles/${node.profileId}`}>
            Ver perfil
          </Link>
        </p>
      )}
      {hidden > 0 && <p className="muted small">El contenido de prompts y respuestas de IA se ve en Trazabilidad, en el detalle de cada paso.</p>}
      {errors.length > 0 && (
        <>
          <h3 className="sub-title">Errores en este paso</h3>
          <ErrorList org={org} errors={errors} />
        </>
      )}
    </section>
  );
}
