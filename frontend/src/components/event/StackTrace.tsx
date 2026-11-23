import { useContext, useId, useMemo, useState } from "react";
import type { ExceptionValue, Frame } from "../../api";
import { frameLinks } from "../../features";
import { OrgContext, ProjectContext } from "../../session";
import { Icon } from "../Icon";
import { stringify } from "../../lib/format";
import { Button } from "../ui/button";
import { Switch } from "../ui/switch";
import { Label } from "../ui/label";

function frameFile(f: Frame): string {
  return f.filename || f.absPath || f.module || "<desconocido>";
}

function hasDetails(f: Frame): boolean {
  return !!(f.contextLine || f.preContext?.length || f.postContext?.length || (f.vars && Object.keys(f.vars).length));
}

type Item = { kind: "frame"; frame: Frame; key: string } | { kind: "group"; frames: Frame[]; key: string };

export function ExceptionChain({ values }: { values: ExceptionValue[] }) {
  const anyInApp = values.some((v) => v.stacktrace?.frames?.some((f) => f.inApp));
  const [inAppOnly, setInAppOnly] = useState(anyInApp);
  const [newestFirst, setNewestFirst] = useState(true);
  const ordered = useMemo(() => [...values].reverse(), [values]);
  const toggleId = useId();

  return (
    <div className="exception-chain">
      <div className="trace-controls" role="group" aria-label="Opciones del stack trace">
        <div className="flex items-center gap-2">
          <Switch
            id={`${toggleId}-app`}
            checked={inAppOnly && anyInApp}
            disabled={!anyInApp}
            onCheckedChange={(v) => setInAppOnly(v)} />
          <Label htmlFor={`${toggleId}-app`}>Sólo mi código</Label>
        </div>
        <Button
          type="button"
          variant="ghost" size="sm"
          onClick={() => setNewestFirst((v) => !v)}
          aria-label={newestFirst ? "Mostrar la llamada más antigua primero" : "Mostrar la llamada más reciente primero"}
        >
          <Icon name="sort" size={14} />
          {newestFirst ? "Más reciente primero" : "Más antigua primero"}
        </Button>
      </div>
      {ordered.map((exc, i) => (
        <div key={i} className="exception">
          {i > 0 && (
            <div className="exception-cause">
              <span>Causada por</span>
            </div>
          )}
          <ExceptionBlock exc={exc} inAppOnly={inAppOnly && anyInApp} newestFirst={newestFirst} primary={i === 0} />
        </div>
      ))}
    </div>
  );
}

function ExceptionBlock({
  exc,
  inAppOnly,
  newestFirst,
  primary,
}: {
  exc: ExceptionValue;
  inAppOnly: boolean;
  newestFirst: boolean;
  primary: boolean;
}) {
  const frames = useMemo(() => exc.stacktrace?.frames ?? [], [exc]);
  const handled = exc.mechanism?.handled;
  const mechType = typeof exc.mechanism?.type === "string" ? (exc.mechanism.type as string) : null;

  const items: Item[] = useMemo(() => {
    const list = newestFirst ? [...frames].reverse() : frames;
    const out: Item[] = [];
    let group: Frame[] = [];
    const flush = (idx: number) => {
      if (group.length) out.push({ kind: "group", frames: group, key: `g${idx}` });
      group = [];
    };
    list.forEach((f, idx) => {
      if (inAppOnly && !f.inApp) {
        group.push(f);
      } else {
        flush(idx);
        out.push({ kind: "frame", frame: f, key: `f${idx}` });
      }
    });
    flush(list.length);
    return out;
  }, [frames, inAppOnly, newestFirst]);

  // Open the most recent in-app frame (or the most recent frame) by default.
  const defaultOpen = useMemo(() => {
    const newest = [...frames].reverse();
    return newest.find((f) => f.inApp && hasDetails(f)) ?? newest.find(hasDetails) ?? null;
  }, [frames]);

  return (
    <div className={`exception-block${primary ? " is-primary" : ""}`}>
      <div className="exception-head">
        <h3 className="exception-type">{exc.type || "Error"}</h3>
        {handled === false && <span className="tag-pill tag-danger">No manejada</span>}
        {handled === true && <span className="tag-pill">Manejada</span>}
        {mechType && <span className="tag-pill tag-mono">{mechType}</span>}
      </div>
      {exc.value && <p className="exception-value">{exc.value}</p>}
      {exc.module && <p className="exception-module muted small">{exc.module}</p>}
      {frames.length === 0 ? (
        <p className="muted small">Este error no incluye stack trace.</p>
      ) : (
        <ol className="frames">
          {items.map((it) =>
            it.kind === "frame" ? (
              <FrameRow key={it.key} frame={it.frame} defaultOpen={it.frame === defaultOpen} />
            ) : (
              <FrameGroup key={it.key} frames={it.frames} />
            ),
          )}
        </ol>
      )}
    </div>
  );
}

function FrameGroup({ frames }: { frames: Frame[] }) {
  const [open, setOpen] = useState(false);
  if (open) {
    return (
      <>
        {frames.map((f, i) => (
          <FrameRow key={i} frame={f} defaultOpen={false} />
        ))}
        <li className="frame-group">
          <button type="button" className="frame-group-btn" onClick={() => setOpen(false)}>
            <Icon name="chevronDown" size={14} style={{ transform: "rotate(180deg)" }} />
            Ocultar {frames.length} {frames.length === 1 ? "frame de librería" : "frames de librerías"}
          </button>
        </li>
      </>
    );
  }
  return (
    <li className="frame-group">
      <button type="button" className="frame-group-btn" onClick={() => setOpen(true)} aria-expanded={false}>
        <Icon name="layers" size={14} />
        {frames.length} {frames.length === 1 ? "frame de librería oculto" : "frames de librerías ocultos"}
      </button>
    </li>
  );
}

function FrameRow({ frame: f, defaultOpen }: { frame: Frame; defaultOpen: boolean }) {
  const expandable = hasDetails(f);
  const [open, setOpen] = useState(defaultOpen && expandable);
  const bodyId = useId();
  const file = frameFile(f);
  const head = (
    <>
      <span className="frame-chevron" aria-hidden="true">
        {expandable && <Icon name="chevronRight" size={14} />}
      </span>
      <span className="frame-loc">
        <span className="frame-file">{file}</span>
        {f.function && (
          <>
            <span className="frame-in"> en </span>
            <span className="frame-fn">{f.function}</span>
          </>
        )}
        {f.lineno !== null && f.lineno !== undefined && (
          <span className="frame-line">
            {" "}
            línea {f.lineno}
            {f.colno ? `:${f.colno}` : ""}
          </span>
        )}
      </span>
      {f.inApp ? <span className="frame-badge is-app">Tu código</span> : <span className="frame-badge">Librería</span>}
    </>
  );
  const headEl = expandable ? (
    <button type="button" className="frame-head" aria-expanded={open} aria-controls={bodyId} onClick={() => setOpen((o) => !o)}>
      {head}
    </button>
  ) : (
    <div className="frame-head is-static">{head}</div>
  );
  return (
    <li className={`frame${f.inApp ? " is-app" : ""}${open ? " is-open" : ""}`}>
      {frameLinks().length > 0 ? (
        <div className="frame-row">
          {headEl}
          <FrameLinks frame={f} />
        </div>
      ) : (
        headEl
      )}
      {open && (
        <div className="frame-body" id={bodyId}>
          {f.absPath && f.absPath !== file && <div className="frame-abspath">{f.absPath}</div>}
          <ContextLines frame={f} />
          {f.vars && Object.keys(f.vars).length > 0 && <VarsTable vars={f.vars} />}
        </div>
      )}
    </li>
  );
}

/** Feature-provided links for a frame (rendered next to the frame header, outside its toggle button). */
function FrameLinks({ frame }: { frame: Frame }) {
  const orgCtx = useContext(OrgContext);
  const projectCtx = useContext(ProjectContext);
  if (!orgCtx || !projectCtx) return null;
  return (
    <span className="frame-links">
      {frameLinks().map((Link, i) => (
        <Link key={i} org={orgCtx.org} project={projectCtx.project} frame={frame} />
      ))}
    </span>
  );
}

function ContextLines({ frame: f }: { frame: Frame }) {
  const pre = f.preContext ?? [];
  const post = f.postContext ?? [];
  if (!f.contextLine && !pre.length && !post.length) return null;
  const start = (f.lineno ?? pre.length + 1) - pre.length;
  const lines: { n: number; text: string; current: boolean }[] = [
    ...pre.map((t, i) => ({ n: start + i, text: t, current: false })),
    ...(f.contextLine !== null && f.contextLine !== undefined
      ? [{ n: start + pre.length, text: f.contextLine, current: true }]
      : []),
    ...post.map((t, i) => ({ n: start + pre.length + 1 + i, text: t, current: false })),
  ];
  return (
    <div className="context" tabIndex={0} aria-label={`Código alrededor de la línea ${f.lineno ?? ""}`}>
      <table>
        <tbody>
          {lines.map((l) => (
            <tr key={l.n} className={l.current ? "is-current" : undefined} aria-current={l.current ? "true" : undefined}>
              <td className="context-n">{l.n}</td>
              <td className="context-code">
                <pre>{l.text || " "}</pre>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function VarsTable({ vars }: { vars: Record<string, unknown> }) {
  return (
    <div className="vars">
      <div className="vars-title">Variables locales</div>
      <table className="kv-table is-mono">
        <tbody>
          {Object.entries(vars).map(([k, v]) => (
            <tr key={k}>
              <th scope="row">{k}</th>
              <td>
                <pre className="kv-pre">{stringify(v)}</pre>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
