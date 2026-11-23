import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, errorMessage } from "../../api";
import { dsnOrPlaceholder, useOrg, useProject, useCanWrite, useMe } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { Tabs } from "../../components/Tabs";
import { Icon, type IconName } from "../../components/Icon";
import { Avatar, EmptyState, ErrorState, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { useConfirm, useToast } from "../../components/feedback";
import { useAsync, useDebounced, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { SOURCE_LABEL, feedbackApi, shortUserAgent, type Feedback, type FeedbackStatus } from "./api";
import { LoadSwap } from "../../components/motion";
import { feedbackSnippet } from "./snippet";
import "./feedback.css";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { FilterSelect } from "../../components/FilterSelect";
import { MobileFold } from "../../components/MobileFold";
import { CheckboxInput } from "../../components/ui/checkbox";

type StatusTab = FeedbackStatus | "all";
const TABS: { id: StatusTab; label: string }[] = [
  { id: "unresolved", label: "Pendientes" },
  { id: "resolved", label: "Atendidos" },
  { id: "archived", label: "Archivados" },
  { id: "all", label: "Todos" },
];
const LIMIT = 25;

export function FeedbackPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Feedback · ${project.name}`);
  const toast = useToast();
  const confirm = useConfirm();
  const [params, setParams] = useSearchParams();
  const status = (params.get("status") as StatusTab) || "unresolved";
  const query = params.get("query") ?? "";
  const environment = params.get("environment") ?? "";
  const source = params.get("source") ?? "";
  const linked = params.get("linked") ?? "";
  const issue = params.get("issue") ?? "";
  const page = Math.max(1, Number(params.get("page")) || 1);

  const update = (patch: Record<string, string | number | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === "" || (k === "status" && v === "unresolved") || (k === "page" && v === 1)) next.delete(k);
      else next.set(k, String(v));
    }
    if (!("page" in patch)) next.delete("page");
    setParams(next);
  };

  const [search, setSearch] = useState(query);
  const debounced = useDebounced(search, 400);
  useEffect(() => setSearch(query), [query]);
  useEffect(() => {
    if (debounced.trim() !== query) update({ query: debounced.trim() });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debounced]);

  const environments = useAsync(() => api.environments(org.slug, project.slug), [org.slug, project.slug]);
  const list = useAsync(
    () =>
      feedbackApi.list(org.slug, project.slug, {
        status,
        query,
        environment,
        source,
        linked: linked === "true" || linked === "false" ? linked : undefined,
        issue: issue ? Number(issue) : undefined,
        page,
        limit: LIMIT,
      }),
    [org.slug, project.slug, status, query, environment, source, linked, issue, page],
  );
  const data = list.data;
  const results = data?.results ?? [];
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState<number | "bulk" | null>(null);
  useEffect(() => setSelected(new Set()), [data]);

  const filtered = !!(query || environment || source || linked || issue);
  // Deleting feedback (ingested data) is reserved to Pattern admins.
  const platformAdmin = useMe().user.platformRole === "admin";
  // A5 / G1: a project that never received feedback gets the setup guide instead of empty tabs and filters.
  const neverAny = !!data && !filtered && Object.values(data.counts).reduce((a, b) => a + b, 0) === 0;
  const clearFilters = () => update({ query: null, environment: null, source: null, linked: null, issue: null });
  const issueLabel = issue ? (results.find((f) => f.issue?.id === Number(issue))?.issue?.shortId ?? `#${issue}`) : null;

  const setStatus = async (fb: Feedback, next: FeedbackStatus, { undo = true }: { undo?: boolean } = {}) => {
    setBusy(fb.id);
    try {
      await feedbackApi.setStatus(org.slug, project.slug, fb.id, next);
      const prev = fb.status;
      // P1: one click, undoable (no confirmation).
      toast.success(
        next === "resolved" ? "Feedback atendido" : next === "archived" ? "Feedback archivado" : "Feedback reabierto",
        undo && prev !== next
          ? { action: { label: "Deshacer", onClick: () => void setStatus({ ...fb, status: next }, prev, { undo: false }) } }
          : undefined,
      );
      list.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const bulk = async (next: FeedbackStatus) => {
    setBusy("bulk");
    try {
      // Remember where each one was, so Deshacer can put them back.
      const before = new Map<FeedbackStatus, number[]>();
      for (const fb of results) {
        if (!selected.has(fb.id) || fb.status === next) continue;
        before.set(fb.status, [...(before.get(fb.status) ?? []), fb.id]);
      }
      const { updated } = await feedbackApi.bulkStatus(org.slug, project.slug, [...selected], next);
      toast.success(`${updated} ${updated === 1 ? "feedback actualizado" : "feedback actualizados"}`, {
        action: {
          label: "Deshacer",
          onClick: () =>
            void Promise.all([...before].map(([prev, ids]) => feedbackApi.bulkStatus(org.slug, project.slug, ids, prev)))
              .then(() => list.reload())
              .catch((err) => toast.error(errorMessage(err))),
        },
      });
      list.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (fb: Feedback) => {
    const ok = await confirm({
      title: "¿Eliminar este feedback?",
      body: "Se borrará de forma permanente. Si sólo quieres ocultarlo, archívalo.",
      confirmLabel: "Eliminar",
      danger: true,
    });
    if (!ok) return;
    try {
      await feedbackApi.remove(org.slug, project.slug, fb.id);
      toast.success("Feedback eliminado");
      list.reload();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const toggle = (id: number) =>
    setSelected((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div className="page page-wide">
      <PageHeader
        title="Feedback de usuarios"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Feedback" },
        ]}
      >
        <p className="page-sub muted">
          Comentarios enviados por tus usuarios con el widget de feedback, el diálogo de error (<code>showReportDialog</code>) o la API. Se
          enlazan al issue del error cuando incluyen su <code>event_id</code>.
        </p>
      </PageHeader>

      {neverAny ? (
        <EmptyState
          icon="message"
          beam
          title="Escucha a tus usuarios"
          setupLink
          snippet={{ code: feedbackSnippet(project.platform, dsnOrPlaceholder(project.dsn)), lang: "javascript" }}
          steps={[
            <>
              <strong>Agrega el widget de feedback</strong> al SDK de navegador con el fragmento de abajo
              {project.dsn ? " (ya lleva el DSN de este proyecto)." : "."}
            </>,
            <>
              <strong>O pide comentarios después de un error</strong> con <code>Sentry.showReportDialog()</code>: el mensaje queda enlazado al
              issue.
            </>,
            <>
              <strong>Revisa y responde aquí.</strong> Márcalo como atendido o archívalo; los enlazados a un issue también se ven en su detalle.
            </>,
          ]}
          action={
            <Button type="button" variant="outline" size="sm" onClick={list.reload}>
              <Icon name="refresh" size={14} /> Comprobar de nuevo
            </Button>
          }
        >
          Todavía no llegó ningún comentario a este proyecto. Los usuarios pueden contarte qué pasó con un botón en tu app o en el diálogo que
          aparece después de un error.
        </EmptyState>
      ) : (
      <div className="issues-toolbar">
        <Tabs
          idPrefix="feedback"
          label="Estado del feedback"
          tabs={TABS.map((t) => ({
            ...t,
            count: data ? (t.id === "all" ? Object.values(data.counts).reduce((a, b) => a + b, 0) : data.counts[t.id]) : undefined,
          }))}
          value={status}
          onChange={(v) => update({ status: v })}
        />
        <div className="filters">
          <div className="search-box">
            <Icon name="search" size={16} />
            <label htmlFor="feedback-search" className="sr-only">
              Buscar feedback
            </label>
            <Input
              id="feedback-search"
              type="search"
              className="h-[34px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0"
              placeholder="Buscar por mensaje, correo, nombre, URL o event ID"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") update({ query: search.trim() });
              }}
            />
          </div>
          <MobileFold
            count={[environment, source, linked].filter(Boolean).length}
            className="flex-wrap gap-2 max-sm:w-full max-sm:flex-col"
          >
            <FilterSelect
              id="fb-env"
              label="Entorno"
              value={environment}
              onChange={(v) => update({ environment: v })}
              options={[{ id: "", label: "Todos los entornos" }, ...(environments.data ?? []).map((e) => ({ id: e, label: e }))]}
            />
            <FilterSelect
              id="fb-source"
              label="Origen"
              value={source}
              onChange={(v) => update({ source: v })}
              options={[{ id: "", label: "Todos los orígenes" }, ...Object.entries(SOURCE_LABEL).map(([id, label]) => ({ id, label }))]}
            />
            <FilterSelect
              id="fb-linked"
              label="Issue"
              value={linked}
              onChange={(v) => update({ linked: v })}
              options={[
                { id: "", label: "Con y sin issue" },
                { id: "true", label: "Enlazados a un issue" },
                { id: "false", label: "Sin issue" },
              ]}
            />
          </MobileFold>
        </div>
        {issue && (
          <div className="fb-active-filter">
            <span>
              Mostrando el feedback del issue <strong>{issueLabel}</strong>
            </span>
            <Button type="button" variant="ghost" size="sm" onClick={() => update({ issue: null })}>
              <Icon name="x" size={14} /> Quitar filtro
            </Button>
          </div>
        )}
      </div>
      )}

      {!neverAny && (
      <section id="feedback-panel" role="tabpanel" aria-labelledby={`feedback-tab-${status}`} className="fb-panel">
        {selected.size > 0 && (
          <div className="bulk-bar fb-bulk" role="toolbar" aria-label="Acciones para el feedback seleccionado">
            <span className="bulk-count">
              {selected.size} {selected.size === 1 ? "seleccionado" : "seleccionados"}
            </span>
            <Button type="button" variant="outline" size="sm" disabled={busy === "bulk"} onClick={() => bulk("resolved")}>
              <Icon name="check" size={14} /> Marcar atendido
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={busy === "bulk"} onClick={() => bulk("archived")}>
              <Icon name="box" size={14} /> Archivar
            </Button>
            <Button type="button" variant="ghost" size="sm" onClick={() => setSelected(new Set())}>
              Cancelar
            </Button>
            {busy === "bulk" && <Spinner size={14} />}
          </div>
        )}

        {list.error && !data && <ErrorState message={list.error} onRetry={list.reload} />}
        <LoadSwap loading={!list.error && !data} skeleton={<LoadingBlock rows={6} />}>
        {data &&
          results.length === 0 &&
          !list.loading &&
          (filtered ? (
            <EmptyState
              icon="filter"
              title="Ningún feedback coincide con los filtros"
              action={
                <Button type="button" variant="outline" size="sm" onClick={clearFilters}>
                  Limpiar filtros
                </Button>
              }
            />
          ) : status === "unresolved" ? (
            <EmptyState icon="check" title="Todo al día">
              No hay feedback pendiente. Los mensajes atendidos y archivados siguen en sus pestañas.
            </EmptyState>
          ) : (
            <EmptyState
              icon="message"
              title={status === "resolved" ? "Nada atendido todavía" : status === "archived" ? "Nada archivado" : "No hay feedback aquí"}
            />
          ))}

        {results.length > 0 && (
          <ul className={`fb-list stagger${list.loading ? " is-refreshing" : ""}`} aria-busy={list.loading}>
            {results.map((fb) => (
              <FeedbackItem
                key={fb.id}
                fb={fb}
                base={`/${org.slug}/${project.slug}`}
                selected={selected.has(fb.id)}
                onToggle={() => toggle(fb.id)}
                busy={busy === fb.id}
                onStatus={(s) => setStatus(fb, s)}
                onDelete={platformAdmin ? () => remove(fb) : undefined}
              />
            ))}
          </ul>
        )}

        {data && data.pages > 1 && (
          <nav className="pager" aria-label="Paginación">
            <span className="muted small">
              {formatCount(data.total)} mensajes · página {data.page} de {data.pages}
            </span>
            <div className="pager-btns">
              <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => update({ page: page - 1 })}>
                <Icon name="chevronLeft" size={14} /> Anterior
              </Button>
              <Button type="button" variant="outline" size="sm" disabled={page >= data.pages} onClick={() => update({ page: page + 1 })}>
                Siguiente <Icon name="chevronRight" size={14} />
              </Button>
            </div>
          </nav>
        )}
        </LoadSwap>
      </section>
      )}
    </div>
  );
}

function FeedbackItem({
  fb,
  base,
  selected,
  onToggle,
  busy,
  onStatus,
  onDelete,
}: {
  fb: Feedback;
  base: string;
  selected: boolean;
  onToggle: () => void;
  busy: boolean;
  onStatus: (s: FeedbackStatus) => void;
  onDelete?: () => void;
}) {
  const canWrite = useCanWrite();
  const who = fb.name || fb.email || "Usuario anónimo";
  const ua = shortUserAgent(fb.userAgent);
  const actions: { to: FeedbackStatus; label: string; icon: IconName }[] =
    fb.status === "unresolved"
      ? [
          { to: "resolved", label: "Marcar atendido", icon: "check" },
          { to: "archived", label: "Archivar", icon: "box" },
        ]
      : [{ to: "unresolved", label: "Reabrir", icon: "undo" }];
  return (
    <li className={`fb-item${selected ? " is-selected" : ""}${fb.status !== "unresolved" ? " is-muted" : ""}`}>
      <label className="check fb-check">
        <CheckboxInput checked={selected} onChange={onToggle} disabled={!canWrite} aria-label={`Seleccionar feedback de ${who}`} />
      </label>
      <Avatar name={fb.name} email={fb.email} size={32} />
      <div className="fb-body">
        <div className="fb-head">
          <span className="fb-who">
            <strong>{who}</strong>
            {fb.email && fb.name && (
              <a className="fb-email" href={`mailto:${fb.email}`}>
                {fb.email}
              </a>
            )}
          </span>
          <RelTime value={fb.createdAt} className="fb-time" />
          {fb.status !== "unresolved" && (
            <span className={`fb-status fb-status-${fb.status}`}>{fb.status === "resolved" ? "Atendido" : "Archivado"}</span>
          )}
        </div>
        <p className="fb-message">{fb.message}</p>
        <div className="fb-meta">
          {fb.issue ? (
            <Link className="fb-chip fb-chip-issue" to={`${base}/issues/${fb.issue.id}${fb.eventId ? `?event=${fb.eventId}` : ""}`}>
              <Icon name="bug" size={13} />
              <span className="fb-chip-id">{fb.issue.shortId}</span>
              <span className="fb-chip-title">{fb.issue.title}</span>
            </Link>
          ) : fb.eventId ? (
            <span className="fb-chip" title="El evento todavía no llegó o fue eliminado">
              <Icon name="clock" size={13} /> Evento {fb.eventId.slice(0, 8)} (sin issue)
            </span>
          ) : null}
          {fb.url && (
            <a className="fb-chip fb-chip-url" href={fb.url} target="_blank" rel="noreferrer noopener" title={fb.url}>
              <Icon name="globe" size={13} />
              <span>{fb.url.replace(/^https?:\/\//, "")}</span>
            </a>
          )}
          {fb.environment && <span className="fb-chip">{fb.environment}</span>}
          {fb.release && <span className="release-chip">{fb.release}</span>}
          {ua && (
            <span className="fb-chip" title={fb.userAgent ?? undefined}>
              <Icon name="monitor" size={13} /> {ua}
            </span>
          )}
          <span className="fb-chip fb-chip-source">{SOURCE_LABEL[fb.source] ?? fb.source}</span>
        </div>
      </div>
      <div className="fb-actions">
        {canWrite && actions.map((a) => (
          <Button key={a.to} type="button" variant="outline" size="sm" disabled={busy} onClick={() => onStatus(a.to)}>
            {busy ? <Spinner size={12} /> : <Icon name={a.icon} size={14} />} {a.label}
          </Button>
        ))}
        {onDelete && (
          <Button type="button" variant="ghost" size="icon-xs" aria-label="Eliminar feedback" title="Eliminar" onClick={onDelete}>
            <Icon name="trash" size={15} />
          </Button>
        )}
      </div>
    </li>
  );
}
