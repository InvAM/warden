import { useState } from "react";
import { Link } from "react-router-dom";
import { errorMessage } from "../../api";
import type { EventSectionProps, IssuePanelProps } from "../../features";
import { useAsync } from "../../lib/hooks";
import { RelTime, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useToast } from "../../components/feedback";
import { ExceptionChain } from "../../components/event/StackTrace";
import { Section } from "../../components/event/EventSections";
import { releasesApi } from "./api";
import { CommitLine } from "./ReleaseDetailPage";
import "./releases.css";
import { Button } from "../../components/ui/button";
import { useCanWrite } from "../../session";

// ---------------------------------------------------------------- Suspect commits (issue panel)

export function SuspectCommitsPanel({ org, project, issue }: IssuePanelProps) {
  const state = useAsync(() => releasesApi.suspectCommits(org.slug, project.slug, issue.id), [org.slug, project.slug, issue.id]);
  const releasesHref = `/${org.slug}/${project.slug}/releases`;
  return (
    <section className="side-card" aria-labelledby="suspects-title">
      <div className="side-card-head">
        <h2 id="suspects-title">Commits sospechosos</h2>
      </div>
      {state.error ? (
        <p className="muted small">{state.error}</p>
      ) : !state.data ? (
        <Spinner size={16} label="Cargando commits" />
      ) : state.data.commits.length === 0 ? (
        <p className="muted small">
          {state.data.releases.length === 0 ? (
            <>
              Sin commits asociados. Registra commits en tus <Link to={releasesHref}>releases</Link> con{" "}
              <code>sentry-cli releases set-commits</code>.
            </>
          ) : (
            <>Ningún commit de {state.data.releases.join(", ")} toca los archivos de este error.</>
          )}
        </p>
      ) : (
        <ul className="suspect-list">
          {state.data.commits.map((c) => (
            <li key={c.id}>
              <CommitLine
                commit={c}
                extra={
                  <div className="suspect-files small">
                    {c.files.map((f) => (
                      <span key={f.filename} className="mono" title={`Funciones: ${f.functions.join(", ")}`}>
                        {f.filename}
                      </span>
                    ))}
                    {c.release && (
                      <Link to={`${releasesHref}/${encodeURIComponent(c.release)}`} className="muted">
                        en {c.release}
                      </Link>
                    )}
                  </div>
                }
              />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- Resolve in next release (issue action)

/** G4: set / cancel "resolve in the next release"; either way the toast offers Deshacer, so no confirmation is needed. */
export function ResolveNextReleaseAction({ org, project, issue, reload }: IssuePanelProps) {
  const toast = useToast();
  const canWrite = useCanWrite();
  const state = useAsync(() => releasesApi.resolveNext(org.slug, project.slug, issue.id), [org.slug, project.slug, issue.id, issue.status]);
  const [busy, setBusy] = useState(false);
  const pending = state.data?.pending;
  if (issue.status !== "unresolved" && !pending) return null;
  const current = state.data?.currentRelease;

  const run = async (next: boolean, { undo = true }: { undo?: boolean } = {}) => {
    setBusy(true);
    try {
      if (!next) {
        await releasesApi.cancelResolveNext(org.slug, project.slug, issue.id);
        toast.success(
          "Se canceló la resolución en la próxima versión",
          undo ? { action: { label: "Deshacer", onClick: () => void run(true, { undo: false }) } } : undefined,
        );
      } else {
        const res = await releasesApi.setResolveNext(org.slug, project.slug, issue.id);
        toast.success(
          res.currentRelease
            ? `Se marcará como corregido cuando aparezca una versión posterior a ${res.currentRelease}`
            : "Se marcará como corregido cuando aparezca la próxima versión",
          undo ? { action: { label: "Deshacer", onClick: () => void run(false, { undo: false }) } } : undefined,
        );
      }
      state.reload();
      reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (!canWrite) return null;
  // Lives in the issue's "···" menu (main's IA): one menu row that sets or cancels it; the toast offers Deshacer.
  return (
    <Button
      type="button"
      variant="ghost"
      className={pending ? "next-release-pending" : undefined}
      onClick={() => void run(!pending)}
      disabled={busy || state.loading}
      title={
        pending
          ? `Pendiente: se marcará como corregido con la versión que siga a ${current ?? "la actual"}. Clic para cancelar.`
          : current
            ? `Marcar como corregido cuando se publique una versión posterior a ${current}`
            : "Marcar como corregido cuando se publique la próxima versión del proyecto"
      }
    >
      {busy ? <Spinner size={14} /> : <Icon name={pending ? "x" : "tag"} size={16} />}
      {pending ? "Cancelar «corregido en la próxima versión»" : "Corregido en la próxima versión"}
    </Button>
  );
}

// ---------------------------------------------------------------- Minified / original frames (event section)

const ERROR_TEXT: Record<string, string> = {
  js_no_source: "No se encontró el archivo minificado en los artefactos del release",
  js_missing_source_map: "El archivo minificado apunta a un source map que no se subió",
  js_invalid_source_map: "El source map no es válido",
  js_invalid_source_mapping: "La posición del frame no existe en el source map",
  proguard_missing_mapping: "Falta el mapping de ProGuard/R8",
  native_missing_dsym: "Faltan los símbolos de depuración de una librería",
};

function errorDetail(e: Record<string, unknown>): string {
  const parts = ["url", "sourcemap", "image", "debug_id", "mapping_uuid"]
    .map((k) => (typeof e[k] === "string" ? (e[k] as string) : null))
    .filter(Boolean);
  return parts.join(" · ");
}

export function SymbolicationSection({ org, project, event }: EventSectionProps) {
  const state = useAsync(
    () => releasesApi.symbolication(org.slug, project.slug, event.eventId),
    [org.slug, project.slug, event.eventId],
  );
  const [showRaw, setShowRaw] = useState(false);
  const data = state.data;
  if (!data || (!data.hasRawStacktrace && data.errors.length === 0)) return null;

  const infos = data.exceptions.flatMap((e) => e.frames.filter((f): f is NonNullable<typeof f> => !!f));
  const resolved = infos.filter((f) => f.symbolicated);
  const how = new Set(resolved.map((f) => f.resolvedWith).filter(Boolean));
  const maps = new Set(resolved.map((f) => f.sourcemap).filter(Boolean));
  const kind = how.has("proguard") ? "deobfuscated" : how.has("debug-id") || how.has("release") ? "js" : "native";
  const rawValues = data.exceptions
    .filter((e) => e.rawStacktrace)
    .map((e) => ({ type: e.type, value: e.value, module: e.module, mechanism: e.mechanism, stacktrace: e.rawStacktrace }));

  return (
    <Section
      id="symbolication"
      title={kind === "js" ? "Source maps" : kind === "deobfuscated" ? "Desofuscación" : "Simbolización"}
      icon={kind === "native" ? "cpu" : "code"}
      actions={
        rawValues.length > 0 ? (
          <Button type="button" variant="outline" size="sm" aria-pressed={showRaw} onClick={() => setShowRaw((v) => !v)}>
            <Icon name={showRaw ? "eyeOff" : "eye"} size={14} />
            {showRaw ? "Ocultar original" : kind === "js" ? "Ver minificado" : "Ver frames originales"}
          </Button>
        ) : undefined
      }
    >
      {resolved.length > 0 && (
        <p className="symb-summary small">
          <Icon name="check" size={14} /> {resolved.length} frame(s) resueltos
          {how.has("debug-id") && " por debug ID"}
          {how.has("release") && " por release + URL"}
          {how.has("proguard") && " con el mapping de ProGuard"}
          {(how.has("elf") || how.has("macho") || how.has("breakpad")) && " con símbolos nativos"}
          {maps.size > 0 && (
            <>
              {" · "}
              {[...maps].map((m) => (
                <code key={m} className="symb-map">
                  {m}
                </code>
              ))}
            </>
          )}
        </p>
      )}
      {data.errors.length > 0 && (
        <ul className="symb-errors">
          {data.errors.map((e, i) => (
            <li key={i}>
              <Icon name="alert" size={14} />
              <span>
                {ERROR_TEXT[e.type] ?? e.type}
                {errorDetail(e) && <span className="mono muted small"> {errorDetail(e)}</span>}
              </span>
            </li>
          ))}
        </ul>
      )}
      {showRaw && rawValues.length > 0 && (
        <div className="symb-raw">
          <p className="muted small">
            Stack trace tal como lo envió el SDK{kind === "js" ? " (código minificado)" : ""}, antes de procesarlo el{" "}
            <RelTime value={event.receivedAt} />.
          </p>
          <ExceptionChain values={rawValues} />
        </div>
      )}
    </Section>
  );
}
