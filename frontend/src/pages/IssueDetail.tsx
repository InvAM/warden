import { Term } from "../components/Term";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { eventSections, issueActions, issueMoreActions, issuePanels } from "../features";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, errorMessage, type EventDetail, type IssueDetail, type IssueStatus, type TagSummary } from "../api";
import { useCanWrite, useMe, useOrg, useProject } from "../session";
import { ReadOnlyBadge } from "../components/RequireWrite";
import { PageHeader } from "../layout/AppShell";
import { NotFoundPanel } from "../layout/guards";
import { BarChart } from "../components/Charts";
import { Tabs } from "../components/Tabs";
import { Icon } from "../components/Icon";
import { CopyButton, EmptyState, ErrorState, KVTable, LevelBadge, LoadingBlock, RelTime, Spinner, StatusPill, levelKey } from "../components/ui";
import { useConfirm, useToast } from "../components/feedback";
import { ExceptionChain } from "../components/event/StackTrace";
import { Breadcrumbs, ContextsSection, RequestSection, Section, TagsSection, UserSection } from "../components/event/EventSections";
import { useAsync, useDocumentTitle } from "../lib/hooks";
import { formatCount, str, stringify } from "../lib/format";
import { absoluteTime, dailyBuckets, formatDay, formatHour, hourlyBuckets } from "../lib/time";
import { IssueActivity, IssueFingerprints, type WorkflowIssueDetail } from "../features/issues-workflow";
import { Button } from "../components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover";
import { Disclosure } from "../components/Disclosure";
import { Separator } from "../components/ui/separator";
import { AnchorNav, type AnchorItem } from "../components/scrollspy";

type DetailTab = "details" | "events" | "activity" | "grouping";
const EXTRA_TABS = new Set<string>(["events", "activity", "grouping"]);

export function IssueDetailPage() {
  const { id = "" } = useParams();
  const { org, projects } = useOrg();
  const canWrite = useCanWrite();
  // Deleting an issue (and its events) is reserved to Pattern admins.
  const platformAdmin = useMe().user.platformRole === "admin";
  const { project } = useProject();
  const navigate = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const [params, setParams] = useSearchParams();
  const eventRef = params.get("event") || "latest";
  const tabParam = params.get("tab") ?? "";
  const tab: DetailTab = EXTRA_TABS.has(tabParam) ? (tabParam as DetailTab) : "details";
  const issueState = useAsync(() => api.issue(org.slug, project.slug, id), [org.slug, project.slug, id]);
  const issue = issueState.data;
  const [statusBusy, setStatusBusy] = useState<IssueStatus | null>(null);
  const [moreOpen, setMoreOpen] = useState(false);
  useDocumentTitle(issue ? `${issue.shortId} · ${issue.title}` : "Issue");

  const listHref = `/${org.slug}/${project.slug}`;

  const setStatus = async (status: IssueStatus, undoable = true) => {
    const prev = issue?.status;
    setStatusBusy(status);
    try {
      const updated = await api.updateIssue(org.slug, project.slug, id, status);
      issueState.setData(updated);
      projects.reload();
      const label = issue?.shortId ?? "Issue";
      const msg = status === "resolved" ? `${label} corregido` : status === "ignored" ? `${label} ignorado` : `${label} reabierto`;
      // I: every status change can be taken back for a few seconds (button, Ctrl+Z or u).
      if (undoable && prev && prev !== status) {
        toast.success(msg, { action: { label: "Deshacer", onClick: () => void setStatus(prev, false) } });
      } else {
        toast.success(undoable ? msg : "Cambio deshecho");
      }
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setStatusBusy(null);
    }
  };

  const copy = async (text: string, done: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(done);
    } catch {
      toast.error("No se pudo copiar al portapapeles");
    }
  };

  const onDelete = async () => {
    if (!issue) return;
    const ok = await confirm({
      title: `¿Eliminar ${issue.shortId}?`,
      body: "Se borrarán el issue y todos sus eventos. Si el error vuelve a ocurrir, se creará un issue nuevo.",
      confirmLabel: "Eliminar issue",
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteIssue(org.slug, project.slug, id);
      projects.reload();
      toast.success(`${issue.shortId} eliminado`);
      navigate(listHref, { replace: true });
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const goEvent = (eventId: string | null) => {
    if (!eventId) return;
    const next = new URLSearchParams(params);
    next.set("event", eventId);
    next.delete("tab");
    setParams(next);
  };

  if (issueState.error && !issue) {
    return (
      <div className="page">
        {issueState.errorStatus === 404 ? (
          <NotFoundPanel
            title="Issue no encontrado"
            body="Puede que lo hayan eliminado o que ya no tenga eventos."
            home={{ to: listHref, label: "Ir a los issues" }}
          />
        ) : (
          <ErrorState message={issueState.error} onRetry={issueState.reload} />
        )}
      </div>
    );
  }
  if (!issue) {
    return (
      <div className="page page-wide">
        <LoadingBlock rows={8} />
      </div>
    );
  }

  const type = issue.metadata?.type;
  const value = issue.metadata?.value;

  return (
    <div className="page page-wide issue-page">
      <PageHeader
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: listHref },
          { label: issue.shortId },
        ]}
        title={
          <span className={`issue-heading level-stripe-${levelKey(issue.level)}`}>
            {type ? (
              <>
                <span className="issue-heading-type">{type}</span>
                {value && <span className="issue-heading-value">{value}</span>}
              </>
            ) : (
              <span className="issue-heading-type">{issue.title}</span>
            )}
          </span>
        }
        actions={
          <div className="status-actions" role="group" aria-label="Acciones del issue">
            {canWrite ? (
              <span className="status-swap" key={issue.status}>
                {issue.status === "unresolved" ? (
                  <>
                    <Button type="button" disabled={!!statusBusy} onClick={() => setStatus("resolved")}>
                      {statusBusy === "resolved" ? <Spinner size={14} /> : <Icon name="check" size={16} />} Marcar corregido
                    </Button>
                    <Button type="button" variant="outline" disabled={!!statusBusy} onClick={() => setStatus("ignored")}>
                      {statusBusy === "ignored" ? <Spinner size={14} /> : <Icon name="eyeOff" size={16} />} Ignorar
                    </Button>
                  </>
                ) : (
                  <Button type="button" variant="outline" disabled={!!statusBusy} onClick={() => setStatus("unresolved")}>
                    {statusBusy ? <Spinner size={14} /> : <Icon name="undo" size={16} />}
                    {issue.status === "resolved" ? "Reabrir" : "Dejar de ignorar"}
                  </Button>
                )}
              </span>
            ) : (
              <ReadOnlyBadge />
            )}
            {canWrite && (
              <span className="issue-tools">
                {issueActions().map((Action, i) => (
                  <Action key={i} org={org} project={project} issue={issue} reload={issueState.reload} />
                ))}
              </span>
            )}
            <Popover open={moreOpen} onOpenChange={setMoreOpen}>
              <PopoverTrigger asChild>
                <Button type="button" variant="outline" size="icon" className="issue-more" aria-label="Más acciones" title="Más acciones">
                  <Icon name="more" size={18} />
                </Button>
              </PopoverTrigger>
              <PopoverContent align="end" className="issue-more-menu flex w-auto min-w-64 flex-col items-stretch gap-0.5 p-1.5 [&_[data-slot=button]]:justify-start">
                <Button
                  type="button"
                  variant="ghost"
                  onClick={() => {
                    setMoreOpen(false);
                    void copy(`${window.location.origin}/${org.slug}/${project.slug}/issues/${issue.id}`, "Enlace copiado");
                  }}
                >
                  <Icon name="link" size={16} /> Copiar enlace al issue
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  onClick={() => {
                    setMoreOpen(false);
                    void copy(issue.shortId, `${issue.shortId} copiado`);
                  }}
                >
                  <Icon name="copy" size={16} /> Copiar ID ({issue.shortId})
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  onClick={() => {
                    setMoreOpen(false);
                    const next = new URLSearchParams(params);
                    next.set("tab", "events");
                    setParams(next);
                  }}
                >
                  <Icon name="layers" size={16} /> Ver todos los eventos
                </Button>
                {canWrite && issueMoreActions().length > 0 && (
                  <>
                    <Separator className="my-1" />
                    {issueMoreActions().map((Action, i) => (
                      <Action key={i} org={org} project={project} issue={issue} reload={issueState.reload} />
                    ))}
                  </>
                )}
                {canWrite && platformAdmin && (
                  <>
                    <Separator className="my-1" />
                    <Button type="button" variant="ghost" className="text-destructive hover:bg-danger-soft hover:text-destructive" onClick={() => {
                        setMoreOpen(false);
                        // Let the popover hand focus back to "···" first, so the dialog returns it there.
                        requestAnimationFrame(() => void onDelete());
                      }}
                    >
                      <Icon name="trash" size={16} /> Eliminar issue…
                    </Button>
                  </>
                )}
              </PopoverContent>
            </Popover>
          </div>
        }
      >
        <div className="issue-sub">
          <LevelBadge level={issue.level} />
          <span className="issue-shortid">{issue.shortId}</span>
          <CopyButton text={issue.shortId} compact label="Copiar ID" />
          <StatusPill status={issue.status} />
          {issue.culprit && <code className="issue-culprit-lg">{issue.culprit}</code>}
        </div>
        <dl className="issue-stats">
          <div>
            <dt>Eventos</dt>
            <dd className="stat-big">{formatCount(issue.count)}</dd>
          </div>
          <div>
            <dt>Usuarios</dt>
            <dd className="stat-big">{formatCount(issue.userCount)}</dd>
          </div>
          <div>
            <dt>Primera vez</dt>
            <dd>
              <RelTime value={issue.firstSeen} />
              {issue.firstRelease && <span className="release-chip" title="Release">{issue.firstRelease}</span>}
            </dd>
          </div>
          <div>
            <dt>Última vez</dt>
            <dd>
              <RelTime value={issue.lastSeen} />
              {issue.lastRelease && <span className="release-chip" title="Release">{issue.lastRelease}</span>}
            </dd>
          </div>
        </dl>
      </PageHeader>

      <div className="issue-layout">
        <div className="issue-main-col">
          <Tabs<DetailTab>
            idPrefix="issue"
            label="Vista del issue"
            value={tab}
            onChange={(t) => {
              const next = new URLSearchParams(params);
              if (t !== "details") next.set("tab", t);
              else next.delete("tab");
              setParams(next);
            }}
            tabs={[
              { id: "details", label: "Último evento" },
              { id: "events", label: "Todos los eventos", count: issue.count },
              { id: "activity", label: "Actividad", count: (issue as WorkflowIssueDetail).numComments || null },
              { id: "grouping", label: "Agrupación" },
            ]}
          />
          <div id="issue-panel" role="tabpanel" aria-labelledby={`issue-tab-${tab}`}>
            {tab === "details" ? (
              <EventView issue={issue} eventRef={eventRef} onNavigate={goEvent} issuesHref={listHref} />
            ) : tab === "activity" ? (
              <IssueActivity issueId={issue.id} onChanged={issueState.reload} />
            ) : tab === "grouping" ? (
              <IssueFingerprints issueId={issue.id} onChanged={issueState.reload} />
            ) : (
              <EventList issueId={issue.id} onPick={goEvent} />
            )}
          </div>
        </div>
        <aside className="issue-side" aria-label="Resumen del issue">
          <ChartCard issue={issue} />
          <TagDistribution issue={issue} />
          {issuePanels().map((Panel, i) => (
            <Panel key={i} org={org} project={project} issue={issue} reload={issueState.reload} />
          ))}
        </aside>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- Charts

function ChartCard({ issue }: { issue: IssueDetail }) {
  const [range, setRange] = useState<"24h" | "14d">("24h");
  const now = new Date();
  return (
    <section className="side-card" aria-labelledby="chart-title">
      <div className="side-card-head">
        <h2 id="chart-title">Eventos</h2>
        <Tabs<"24h" | "14d">
          idPrefix="chart"
          label="Rango del gráfico"
          variant="segmented"
          value={range}
          onChange={setRange}
          tabs={[
            { id: "24h", label: "24 h" },
            { id: "14d", label: "14 días" },
          ]}
        />
      </div>
      <div id="chart-panel" role="tabpanel" aria-labelledby={`chart-tab-${range}`}>
        {range === "24h" ? (
          <BarChart
            label="Eventos por hora en las últimas 24 horas"
            data={issue.series24h}
            buckets={hourlyBuckets(issue.series24h.length, now)}
            formatTick={formatHour}
            formatBucket={(d) => `${formatDay(d)}, ${formatHour(d)}`}
          />
        ) : (
          <BarChart
            label="Eventos por día en los últimos 14 días"
            data={issue.series14d}
            buckets={dailyBuckets(issue.series14d.length, now)}
            formatTick={formatDay}
            formatBucket={formatDay}
          />
        )}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- Tags

function TagDistribution({ issue }: { issue: IssueDetail }) {
  const [all, setAll] = useState(false);
  const envTag: TagSummary | null =
    issue.environments.length > 0 && !issue.tags.some((t) => t.key === "environment")
      ? {
          key: "environment",
          totalValues: issue.environments.reduce((a, e) => a + e.count, 0),
          topValues: issue.environments.map((e) => ({ value: e.name, count: e.count })),
        }
      : null;
  const tags = envTag ? [envTag, ...issue.tags] : issue.tags;
  const shown = all ? tags : tags.slice(0, 6);
  return (
    <section className="side-card" aria-labelledby="tags-title">
      <div className="side-card-head">
        <h2 id="tags-title">Etiquetas</h2>
      </div>
      {tags.length === 0 ? (
        <p className="muted small">Este issue no tiene etiquetas.</p>
      ) : (
        <div className="tag-dists">
          {shown.map((t) => (
            <TagBars key={t.key} tag={t} />
          ))}
          {tags.length > 6 && (
            <Button type="button" variant="ghost" size="sm" onClick={() => setAll((v) => !v)}>
              {all ? "Mostrar menos" : `Ver las ${tags.length} etiquetas`}
            </Button>
          )}
        </div>
      )}
    </section>
  );
}

function TagBars({ tag }: { tag: TagSummary }) {
  const total = Math.max(tag.totalValues, tag.topValues.reduce((a, v) => a + v.count, 0), 1);
  const top = tag.topValues.slice(0, 5);
  const rest = total - top.reduce((a, v) => a + v.count, 0);
  const rows = rest > 0 ? [...top, { value: "Otros", count: rest, other: true }] : top;
  return (
    <div className="tag-dist">
      <h3 className="tag-dist-key">{tag.key}</h3>
      <ul>
        {rows.map((v) => {
          const pct = (v.count / total) * 100;
          return (
            <li key={v.value} className={"other" in v ? "is-other" : undefined}>
              <span className="tag-dist-bar" style={{ width: `${Math.max(pct, 1.5)}%` }} aria-hidden="true" />
              <span className="tag-dist-value" title={v.value}>
                {v.value || "(vacío)"}
              </span>
              <span className="tag-dist-pct">{pct >= 10 ? Math.round(pct) : pct.toFixed(1)}%</span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// ---------------------------------------------------------------- Event list

function EventList({ issueId, onPick }: { issueId: number; onPick: (id: string) => void }) {
  const { org } = useOrg();
  const { project } = useProject();
  const [page, setPage] = useState(1);
  const state = useAsync(() => api.issueEvents(org.slug, project.slug, issueId, page, 25), [org.slug, project.slug, issueId, page]);
  if (state.error) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={6} />;
  const d = state.data;
  if (!d.results.length) return <EmptyState icon="layers" title="Sin eventos">Este issue ya no tiene eventos guardados.</EmptyState>;
  return (
    <div className="event-list">
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th scope="col">Evento</th>
              <th scope="col">Cuándo</th>
              <th scope="col">Entorno</th>
              <th scope="col"><Term k="release">Release</Term></th>
              <th scope="col">Usuario</th>
            </tr>
          </thead>
          <tbody>
            {d.results.map((e) => {
              const user = e.user ? str(e.user, "email") ?? str(e.user, "username") ?? str(e.user, "id") ?? str(e.user, "ip_address") : null;
              return (
                <tr key={e.eventId}>
                  <td>
                    <button type="button" className="link-btn mono" onClick={() => onPick(e.eventId)}>
                      {e.eventId.slice(0, 12)}
                    </button>
                  </td>
                  <td title={absoluteTime(e.timestamp)}>
                    <RelTime value={e.timestamp} />
                  </td>
                  <td>{e.environment || "—"}</td>
                  <td className="mono small">{e.release || "—"}</td>
                  <td className="truncate">{user ?? <span className="muted">—</span>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {d.pages > 1 && (
        <nav className="pager" aria-label="Paginación de eventos">
          <span className="muted small">
            Página {d.page} de {d.pages}
          </span>
          <div className="pager-btns">
            <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
              <Icon name="chevronLeft" size={14} /> Más recientes
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={page >= d.pages} onClick={() => setPage(page + 1)}>
              Más antiguos <Icon name="chevronRight" size={14} />
            </Button>
          </div>
        </nav>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- Event view

function EventView({
  issue,
  eventRef,
  onNavigate,
  issuesHref,
}: {
  issue: IssueDetail;
  eventRef: string;
  onNavigate: (id: string | null) => void;
  issuesHref: string;
}) {
  const { org } = useOrg();
  const { project } = useProject();
  const state = useAsync(() => api.event(org.slug, project.slug, issue.id, eventRef), [org.slug, project.slug, issue.id, eventRef]);
  const ev = state.data;

  // Keep keyboard navigation handy: j / k for older / newer.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target instanceof Element ? e.target : null;
      if (t?.closest("input, textarea, select, [contenteditable]") || e.metaKey || e.ctrlKey || e.altKey) return;
      if (document.querySelector('[role="dialog"][data-state="open"], [role="alertdialog"][data-state="open"]')) return;
      if (e.key === "j" && ev?.previousEventId) onNavigate(ev.previousEventId);
      if (e.key === "k" && ev?.nextEventId) onNavigate(ev.nextEventId);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [ev, onNavigate]);

  if (state.error && !ev) {
    const notFound = state.errorStatus === 404;
    return (
      <ErrorState
        title={notFound ? "Evento no encontrado" : "No se pudo cargar el evento"}
        message={notFound ? "Puede que haya expirado por la política de retención." : state.error}
        onRetry={notFound ? () => onNavigate(issue.latestEventId) : state.reload}
      />
    );
  }
  if (!ev) return <LoadingBlock rows={8} />;

  const isLatest = ev.eventId === issue.latestEventId || !ev.nextEventId;
  const isOldest = ev.eventId === issue.oldestEventId || !ev.previousEventId;

  return (
    <div className={`event-view reveal-in${state.loading ? " is-refreshing" : ""}`}>
      <div className="event-nav" role="toolbar" aria-label="Navegación entre eventos">
        <div className="event-nav-id">
          <span className="muted small">Evento</span>
          <code title={ev.eventId}>{ev.eventId.slice(0, 12)}</code>
          <CopyButton text={ev.eventId} compact label="Copiar ID del evento" />
          <span className="muted small" title={absoluteTime(ev.timestamp)}>
            <RelTime value={ev.timestamp} />
          </span>
          {state.loading && <Spinner size={14} label="Cargando evento" />}
        </div>
        <div className="event-nav-btns">
          <Button type="button" variant="outline" size="sm" disabled={isOldest} onClick={() => onNavigate(issue.oldestEventId)} aria-label="Evento más antiguo" title="Más antiguo">
            <Icon name="chevronsLeft" size={14} />
          </Button>
          <Button type="button" variant="outline" size="sm" disabled={!ev.previousEventId} onClick={() => onNavigate(ev.previousEventId)} title="Atajo: j">
            <Icon name="chevronLeft" size={14} /> Anterior
          </Button>
          <Button type="button" variant="outline" size="sm" disabled={!ev.nextEventId} onClick={() => onNavigate(ev.nextEventId)} title="Atajo: k">
            Siguiente <Icon name="chevronRight" size={14} />
          </Button>
          <Button type="button" variant="outline" size="sm" disabled={isLatest} onClick={() => onNavigate(issue.latestEventId)} aria-label="Evento más reciente" title="Más reciente">
            <Icon name="chevronsRight" size={14} />
          </Button>
        </div>
      </div>

      <div className="event-facts">
        {[
          ["Entorno", ev.environment],
          ["Release", ev.release],
          ["Transacción", ev.transaction],
        ]
          .filter(([, v]) => v)
          .map(([k, v]) => (
            <div key={k as string} className="fact">
              <span className="fact-k">{k}</span>
              <span className="fact-v">{v}</span>
            </div>
          ))}
      </div>

      <SectionIndex watch={ev.eventId} />
      <EventBody ev={ev} issuesHref={issuesHref} />
      <Disclosure
        icon="braces"
        title="Detalles técnicos"
        hint={[ev.serverName && `servidor ${ev.serverName}`, ev.platform, ev.sdk && `${str(ev.sdk, "name") ?? ""} ${str(ev.sdk, "version") ?? ""}`.trim(), "JSON completo"]
          .filter(Boolean)
          .join(" · ")}
      >
        <KVTable
          rows={[
            ["ID del evento", ev.eventId],
            ["Servidor", ev.serverName ?? "—"],
            ["Plataforma", ev.platform ?? "—"],
            ["SDK", ev.sdk ? `${str(ev.sdk, "name") ?? ""} ${str(ev.sdk, "version") ?? ""}`.trim() : "—"],
          ]}
        />
        <RawJson event={ev} />
      </Disclosure>
    </div>
  );
}

/** I: sticky map of the event's sections with scrollspy (shared AnchorNav strip). Shown from 3 sections up. */
function SectionIndex({ watch }: { watch: string }) {
  const navRef = useRef<HTMLElement>(null);
  const [items, setItems] = useState<AnchorItem[]>([]);

  useLayoutEffect(() => {
    const host = navRef.current?.parentElement;
    if (!host) return;
    const collect = () => {
      const next = Array.from(host.querySelectorAll<HTMLElement>(".ev-section[data-toc]")).map((el) => ({
        id: el.getAttribute("aria-labelledby") ?? "",
        label: el.dataset.toc ?? "",
      }));
      setItems((prev) => (prev.length === next.length && prev.every((p, i) => p.id === next[i].id) ? prev : next));
    };
    collect();
    const mo = new MutationObserver(collect);
    mo.observe(host, { childList: true, subtree: true });
    return () => mo.disconnect();
  }, [watch]);

  if (items.length < 3) return <nav ref={navRef} hidden aria-hidden="true" />;
  return <AnchorNav items={items} label="Secciones del evento" variant="strip" className="toc" navRef={navRef} />;
}

function FeatureEventSections({ ev }: { ev: EventDetail }) {
  const { org } = useOrg();
  const { project } = useProject();
  return (
    <>
      {eventSections().map((Section, i) => (
        <Section key={i} org={org} project={project} event={ev} />
      ))}
    </>
  );
}

function EventBody({ ev, issuesHref }: { ev: EventDetail; issuesHref: string }) {
  const values = ev.exception?.values ?? [];
  const threadFrames = !values.length ? threadStack(ev.threads) : null;
  return (
    <>
      {values.length > 0 ? (
        <Section id="exception" title="Excepción" icon="bug">
          <ExceptionChain values={values} />
        </Section>
      ) : threadFrames ? (
        <Section id="exception" title="Stack trace" icon="bug">
          {ev.message && <p className="event-message">{ev.message}</p>}
          <ExceptionChain values={[{ type: "Hilo", value: null, module: null, mechanism: null, stacktrace: { frames: threadFrames } }]} />
        </Section>
      ) : (
        <Section id="message" title="Mensaje" icon="message">
          <p className="event-message">{ev.message || ev.title}</p>
        </Section>
      )}
      {values.length > 0 && ev.message && (
        <Section id="message" title="Mensaje" icon="message">
          <p className="event-message">{ev.message}</p>
        </Section>
      )}
      {ev.breadcrumbs.length > 0 && <Breadcrumbs crumbs={ev.breadcrumbs} />}
      {ev.request && Object.keys(ev.request).length > 0 && <RequestSection request={ev.request} />}
      {ev.user && Object.keys(ev.user).length > 0 && <UserSection user={ev.user} />}
      <FeatureEventSections ev={ev} />
      <ContextsSection contexts={ev.contexts ?? {}} defaultOpen={false} />
      <TagsSection tags={ev.tags} issuesHref={issuesHref} defaultOpen={false} />
      {ev.extra && Object.keys(ev.extra).length > 0 && (
        <Section id="extra" title="Datos adicionales" icon="database" defaultOpen={false} summary={`${Object.keys(ev.extra).length} campos`}>
          <KVTable rows={Object.entries(ev.extra).map(([k, v]) => [k, <pre className="kv-pre">{stringify(v)}</pre>])} />
        </Section>
      )}
      <Section id="meta" title="Agrupación" icon="layers" defaultOpen={false} summary="Huella y fechas de recepción">
        <KVTable
          rows={[
            ["Fingerprint", ev.fingerprint?.length ? ev.fingerprint.join(", ") : "Por defecto"],
            ["Recibido", absoluteTime(ev.receivedAt)],
            ["Ocurrió", absoluteTime(ev.timestamp)],
          ]}
        />
      </Section>
    </>
  );
}

/** Fallback when the event only carries thread stacktraces. */
function threadStack(threads: EventDetail["threads"]) {
  const values = (threads as { values?: unknown } | null)?.values;
  if (!Array.isArray(values)) return null;
  const pick =
    values.find((t) => t && typeof t === "object" && (t as { crashed?: boolean }).crashed) ??
    values.find((t) => t && typeof t === "object" && (t as { current?: boolean }).current) ??
    values[0];
  const frames = (pick as { stacktrace?: { frames?: unknown } } | undefined)?.stacktrace?.frames;
  if (!Array.isArray(frames) || !frames.length) return null;
  return frames.map((f: Record<string, unknown>) => ({
    filename: (f.filename as string) ?? null,
    absPath: (f.absPath as string) ?? (f.abs_path as string) ?? null,
    module: (f.module as string) ?? null,
    function: (f.function as string) ?? null,
    lineno: (f.lineno as number) ?? null,
    colno: (f.colno as number) ?? null,
    inApp: ((f.inApp ?? f.in_app) as boolean) ?? null,
    contextLine: ((f.contextLine ?? f.context_line) as string) ?? null,
    preContext: ((f.preContext ?? f.pre_context) as string[]) ?? [],
    postContext: ((f.postContext ?? f.post_context) as string[]) ?? [],
    vars: (f.vars as Record<string, unknown>) ?? null,
  }));
}

function RawJson({ event }: { event: EventDetail }) {
  const text = JSON.stringify(event, null, 2);
  const download = () => {
    const blob = new Blob([text], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `evento-${event.eventId}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[13px] font-medium">JSON del evento</span>
        <span className="flex gap-1">
          <CopyButton text={text} />
          <Button type="button" variant="ghost" size="sm" onClick={download}>
            Descargar
          </Button>
        </span>
      </div>
      <pre className="json-pre json-raw" tabIndex={0}>
        {text}
      </pre>
    </div>
  );
}
