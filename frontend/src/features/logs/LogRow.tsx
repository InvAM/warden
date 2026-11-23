import { memo, useState } from "react";
import { Link } from "react-router-dom";
import { CopyButton, ErrorState, KVTable, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { errorMessage } from "../../api";
import { stringify } from "../../lib/format";
import { logsApi, type ContextResult, type LogEntry } from "./api";
import { Highlight, SEVERITY_LABEL, SeverityBadge, copyToClipboard } from "./shared";
import { useToast } from "../../components/feedback";
import { Button, buttonVariants } from "../../components/ui/button";
import { Disclosure } from "../../components/Disclosure";

const timeFmt = new Intl.DateTimeFormat("es-PE", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const dateFmt = new Intl.DateTimeFormat("es-PE", { day: "2-digit", month: "short" });

export function logTime(iso: string): { date: string; time: string } {
  const d = new Date(iso);
  return { date: dateFmt.format(d), time: `${timeFmt.format(d)}.${String(d.getMilliseconds()).padStart(3, "0")}` };
}

interface RowProps {
  entry: LogEntry;
  org: string;
  project: string;
  terms: string[];
  /** Label names hidden in the row because every result has the same value. */
  onAddLabel?: (name: string, value: string, exclude?: boolean) => void;
  isNew?: boolean;
}

function LabelChips({ labels, onAddLabel }: { labels: Record<string, string>; onAddLabel?: RowProps["onAddLabel"] }) {
  const entries = Object.entries(labels);
  if (!entries.length) return null;
  return (
    <span className="logs-chips">
      {entries.map(([k, v]) => (
        <span key={k} className="tag-chip logs-chip">
          <span className="tag-chip-key">{k}</span>
          {onAddLabel ? (
            <button type="button" className="tag-chip-value logs-chip-btn" title={`Filtrar ${k}="${v}"`} onClick={() => onAddLabel(k, v)}>
              {v}
            </button>
          ) : (
            <span className="tag-chip-value">{v}</span>
          )}
        </span>
      ))}
    </span>
  );
}

function ContextView({ org, project, entry }: { org: string; project: string; entry: LogEntry }) {
  const [state, setState] = useState<{ loading: boolean; data?: ContextResult; error?: string }>({ loading: false });
  const load = () => {
    setState({ loading: true });
    logsApi.context(org, project, entry.id).then(
      (data) => setState({ loading: false, data }),
      (err) => setState({ loading: false, error: errorMessage(err) }),
    );
  };
  if (!state.data && !state.loading && !state.error) {
    return (
      <Button type="button" variant="outline" size="sm" onClick={load}>
        <Icon name="layers" size={14} /> Ver contexto
      </Button>
    );
  }
  if (state.loading) return <Spinner label="Cargando contexto" />;
  if (state.error) return <ErrorState message={state.error} onRetry={load} />;
  const ctx = state.data!;
  const lines = [...ctx.before, ctx.entry, ...ctx.after];
  return (
    <div className="logs-context" aria-label="Contexto en el mismo stream">
      <div className="logs-context-head">
        <strong>Contexto</strong> · {ctx.before.length} antes y {ctx.after.length} después en el mismo stream
      </div>
      <ol className="logs-context-lines">
        {lines.map((line) => (
          <li key={line.id} className={line.id === entry.id ? "is-current" : undefined}>
            <span className="logs-context-time">{logTime(line.timestamp).time}</span>
            <SeverityBadge severity={line.severity} />
            <code>{line.body}</code>
          </li>
        ))}
      </ol>
    </div>
  );
}

function Details({ entry, org, project, onAddLabel }: RowProps) {
  const attrs = Object.entries(entry.attributes ?? {});
  const extracted = Object.entries(entry.extracted ?? {});
  const meta: [string, string][] = [
    ["Fecha", new Date(entry.timestamp).toLocaleString("es-PE")],
    ["Nivel", SEVERITY_LABEL[entry.severity] ?? entry.severity],
    ["Origen", entry.source === "sentry" ? "SDK de Sentry" : entry.source === "otlp" ? "OpenTelemetry (OTLP)" : "Loki push"],
  ];
  if (entry.environment) meta.push(["Entorno", entry.environment]);
  if (entry.release) meta.push(["Release", entry.release]);
  const technical: [string, string][] = [
    ["Fecha (UTC)", new Date(entry.timestamp).toISOString()],
    ["Recibido", new Date(entry.receivedAt).toISOString()],
  ];
  if (entry.severityNumber) technical.push(["Nivel numérico", String(entry.severityNumber)]);
  if (entry.traceId) technical.push(["Trace ID", entry.traceId]);
  if (entry.spanId) technical.push(["ID del paso (span)", entry.spanId]);
  const json = JSON.stringify(
    { timestamp: entry.timestamp, severity: entry.severity, body: entry.body, labels: entry.labels, attributes: entry.attributes, traceId: entry.traceId },
    null,
    2,
  );
  return (
    <div className="logs-details">
      <div className="logs-details-actions">
        <CopyButton text={entry.body} label="Copiar línea" />
        <CopyButton text={json} label="Copiar JSON" />
        {entry.traceId && (
          <Link className={buttonVariants({ variant: "outline", size: "sm" })} to={`/${org}/traces/${entry.traceId}${entry.spanId ? `?span=${entry.spanId}` : ""}`}>
            <Icon name="navigation" size={14} /> Ver traza
          </Link>
        )}
      </div>
      <pre className="logs-details-body" tabIndex={0}>
        {entry.body}
        {entry.truncated && <span className="logs-truncated"> … (línea truncada)</span>}
      </pre>
      <div className="logs-details-grid">
        <section>
          <h4>Resumen</h4>
          <KVTable rows={meta} mono={false} />
        </section>
        <section>
          <h4>Etiquetas del stream</h4>
          <LabelChips labels={entry.labels} onAddLabel={onAddLabel} />
        </section>
      </div>
      <Disclosure variant="plain" icon="logs" title="Líneas alrededor" hint="Lo que se escribió justo antes y después en el mismo stream.">
        <ContextView org={org} project={project} entry={entry} />
      </Disclosure>
      <Disclosure
        variant="plain"
        icon="braces"
        title="Detalles técnicos"
        hint={[
          attrs.length ? `${attrs.length} atributo${attrs.length === 1 ? "" : "s"}` : null,
          extracted.length ? `${extracted.length} campo${extracted.length === 1 ? "" : "s"} extraído${extracted.length === 1 ? "" : "s"}` : null,
          entry.traceId ? "traza y paso" : null,
          "fechas exactas",
        ]
          .filter(Boolean)
          .join(" · ")}
      >
        <KVTable rows={technical} />
        {attrs.length > 0 && (
          <>
            <h4>Atributos</h4>
            <KVTable rows={attrs.map(([k, v]) => [k, stringify(v)])} />
          </>
        )}
        {extracted.length > 0 && (
          <>
            <h4>Campos extraídos</h4>
            <KVTable rows={extracted.map(([k, v]) => [k, stringify(v)])} />
          </>
        )}
      </Disclosure>
    </div>
  );
}

/**
 * Where a line came from, in the few words worth a glance: origin (source + service, file or app) and host.
 * The level already has its own badge; every other label is one click away in the expanded row.
 */
function rowMeta(entry: LogEntry): { origin: string | null; host: string | null } {
  const l = entry.labels;
  const source = l.source ?? (entry.source === "sentry" ? "SDK" : entry.source === "otlp" ? "OTLP" : null);
  const detail = l.unit?.replace(/.service$/, "") ?? l.log ?? l.app ?? l.service_name ?? null;
  return { origin: [source, detail].filter(Boolean).join(" · ") || null, host: l.host ?? l.hostname ?? null };
}

/** One result line; click (or Enter) to expand. */
export const LogRow = memo(function LogRow(props: RowProps) {
  const { entry, terms, isNew } = props;
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const toast = useToast();
  const t = logTime(entry.timestamp);
  // N1: one-click copy of the line, without opening it.
  const copy = async () => {
    const ok = await copyToClipboard(entry.body);
    if (ok) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
      toast.success("Línea copiada");
    } else toast.error("No se pudo copiar la línea");
  };
  const meta = rowMeta(entry);
  return (
    <li className={`logs-row logs-row-${entry.severity}${open ? " is-open" : ""}${isNew ? " is-new" : ""}`}>
      <button type="button" className="logs-row-main" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <Icon name="dot" size={10} className="logs-row-caret" aria-hidden="true" />
        <span className="logs-row-time" title={new Date(entry.timestamp).toISOString()}>
          <span className="logs-row-date">{t.date}</span> {t.time}
        </span>
        <SeverityBadge severity={entry.severity} />
        <span className="logs-row-body">
          <Highlight text={entry.body.length > 2000 ? `${entry.body.slice(0, 2000)}…` : entry.body} terms={terms} />
        </span>
        {(meta.origin || meta.host) && (
          <span className="logs-row-meta">
            {meta.origin && <span title="Origen">{meta.origin}</span>}
            {meta.host && (
              <span title="Servidor">
                <Icon name="server" size={12} aria-hidden="true" /> {meta.host}
              </span>
            )}
          </span>
        )}
      </button>
      <button
        type="button"
        className={`logs-row-copy${copied ? " is-copied" : ""}`}
        onClick={copy}
        aria-label={`Copiar línea de las ${t.time}`}
        title="Copiar línea"
      >
        <Icon name={copied ? "check" : "copy"} size={13} />
      </button>
      {open && <Details {...props} />}
    </li>
  );
});
