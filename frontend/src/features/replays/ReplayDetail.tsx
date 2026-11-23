import { Suspense, lazy, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { errorMessage } from "../../api";
import { useOrg, useProject, useMe } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { Icon, type IconName } from "../../components/Icon";
import { CopyButton, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { Tabs } from "../../components/Tabs";
import { useConfirm, useToast } from "../../components/feedback";
import { useAsync, useDocumentTitle, type AsyncState } from "../../lib/hooks";
import { absoluteTime } from "../../lib/time";
import { formatBytes, formatDuration, named, pageLabel, replaysApi, shortUrl, type RecordingEvent, type ReplayDetail as Detail, type TimelineItem, type TimelineKind } from "./api";
import type { PlayerHandle, PlayerMarker } from "./Player";
import "./replays.css";
import { Button } from "../../components/ui/button";
import { Kpi, KpiRow } from "../../components/Kpi";
import { Disclosure } from "../../components/Disclosure";

const Player = lazy(() => import("./Player"));

type Filter = "all" | "error" | "console" | "navigation" | "ui" | "network";
const FILTERS: { id: Filter; label: string; kinds: TimelineKind[] | null }[] = [
  { id: "all", label: "Todo", kinds: null },
  { id: "error", label: "Errores", kinds: ["error"] },
  { id: "console", label: "Consola", kinds: ["console"] },
  { id: "navigation", label: "Navegación", kinds: ["navigation"] },
  { id: "ui", label: "Clics", kinds: ["click", "input", "multiClick", "slowClick"] },
  { id: "network", label: "Red", kinds: ["network"] },
];

const KIND: Record<TimelineKind, { icon: IconName; label: string }> = {
  click: { icon: "mousePointer", label: "Clic" },
  input: { icon: "code", label: "Escritura" },
  multiClick: { icon: "mousePointer", label: "Clics repetidos" },
  slowClick: { icon: "clock", label: "Clic sin respuesta" },
  console: { icon: "terminal", label: "Consola" },
  navigation: { icon: "navigation", label: "Navegación" },
  network: { icon: "globe", label: "Petición" },
  error: { icon: "bug", label: "Error" },
  breadcrumb: { icon: "dot", label: "Evento" },
};

export function ReplayDetail() {
  const { org } = useOrg();
  // Deleting a replay (ingested data) is reserved to Pattern admins.
  const platformAdmin = useMe().user.platformRole === "admin";
  const { project } = useProject();
  const { replayId = "" } = useParams();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const base = `/${org.slug}/${project.slug}`;
  useDocumentTitle(`Grabación ${replayId.slice(0, 8)} · ${project.name}`);

  const detail = useAsync(() => replaysApi.detail(org.slug, project.slug, replayId), [org.slug, project.slug, replayId]);
  const recording = useAsync(() => replaysApi.recording(org.slug, project.slug, replayId), [org.slug, project.slug, replayId]);
  const replay = detail.data;

  const remove = async () => {
    const ok = await confirm({
      title: "¿Eliminar esta grabación?",
      body: "Se borrarán la grabación y su línea de tiempo de forma permanente. Los errores relacionados se mantienen.",
      confirmLabel: "Eliminar",
      danger: true,
    });
    if (!ok) return;
    try {
      await replaysApi.remove(org.slug, project.slug, replayId);
      toast.success("Grabación eliminada");
      navigate(`${base}/replays`);
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const crumbs = [
    { label: org.name, to: `/${org.slug}` },
    { label: project.name, to: base },
    { label: "Grabaciones", to: `${base}/replays` },
    { label: replayId.slice(0, 8) },
  ];

  if (detail.error && !replay) {
    return (
      <div className="page page-wide">
        <PageHeader title="Grabación" crumbs={crumbs} />
        <ErrorState
          title={detail.errorStatus === 404 ? "Grabación no encontrada" : "No se pudo cargar la grabación"}
          message={
            detail.errorStatus === 404
              ? "No se capturó, las grabaciones estaban desactivadas, o expiró por la política de retención."
              : detail.error
          }
          onRetry={detail.errorStatus === 404 ? undefined : detail.reload}
        />
      </div>
    );
  }

  return (
    <div className="page page-wide rp-detail">
      <PageHeader
        title={replay ? `Grabación · ${pageLabel(replay.url)}` : "Grabación"}
        crumbs={crumbs}
        description="Lo que vio el usuario, con la línea de tiempo (clics, consola, red, errores) al lado. Haz clic en un momento para saltar a él."
        actions={
          platformAdmin && replay ? (
            <Button type="button" variant="ghost" size="sm" onClick={remove}>
              <Icon name="trash" size={14} /> Eliminar
            </Button>
          ) : undefined
        }
      >
        {replay && (
          <p className="page-sub muted small rp-id">
            <code>{replay.id}</code> <CopyButton text={replay.id} compact label="Copiar ID de la grabación" />
          </p>
        )}
      </PageHeader>
      {!replay ? <LoadingBlock rows={8} /> : <Body replay={replay} recording={recording} base={base} startAt={params.get("t")} />}
    </div>
  );
}

function Body({
  replay,
  recording,
  base,
  startAt,
}: {
  replay: Detail;
  recording: AsyncState<RecordingEvent[]>;
  base: string;
  startAt: string | null;
}) {
  const player = useRef<PlayerHandle>(null);
  const [now, setNow] = useState<number | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const listRef = useRef<HTMLOListElement>(null);

  const items = useMemo(
    () => replay.timeline.map((item) => ({ ...item, epochMs: Date.parse(item.timestamp) })),
    [replay.timeline],
  );
  const markers: PlayerMarker[] = useMemo(
    () =>
      items
        .filter((i) => i.kind === "error" || i.kind === "navigation")
        .map((i) => ({ epochMs: i.epochMs, kind: i.kind as PlayerMarker["kind"], label: i.kind === "error" ? i.message : `Navegación: ${shortUrl(i.message)}` })),
    [items],
  );
  const kinds = FILTERS.find((f) => f.id === filter)?.kinds;
  const shown = kinds ? items.filter((i) => kinds.includes(i.kind)) : items;
  const counts = Object.fromEntries(FILTERS.map((f) => [f.id, f.kinds ? items.filter((i) => f.kinds!.includes(i.kind)).length : items.length]));
  const activeIndex = now === null ? -1 : shown.reduce((acc, item, idx) => (item.epochMs <= now ? idx : acc), -1);

  // `?t=<epoch ms>` (from an error event) starts the player a few seconds before that moment.
  useEffect(() => {
    if (!startAt || !recording.data) return;
    const t = Number(startAt);
    if (!Number.isFinite(t)) return;
    const timer = window.setTimeout(() => player.current?.seekTo(t - 3000), 300);
    return () => window.clearTimeout(timer);
  }, [startAt, recording.data]);

  useEffect(() => {
    if (activeIndex < 0) return;
    const el = listRef.current?.querySelector<HTMLElement>(`[data-index="${activeIndex}"]`);
    el?.scrollIntoView({ block: "nearest" });
  }, [activeIndex]);

  const masking = replay.masking;
  const unmasked = masking && (masking.maskAllText === false || masking.maskAllInputs === false || masking.blockAllMedia === false);
  const facts: [string, ReactNode][] = [
    ["Inicio", <span title={absoluteTime(replay.startedAt)}><RelTime value={replay.startedAt} /></span>],
    ["Duración", formatDuration(replay.durationMs)],
    ["Errores", String(replay.errorCount)],
    ["Entorno", replay.environment],
    ["Release", replay.release],
    ["Navegador", named(replay.browser)],
    ["Sistema", named(replay.os)],
    ["Usuario", replay.user?.id ?? null],
    ["Modo", replay.replayType === "buffer" ? "Por error (buffer)" : "Sesión"],
    ["Tamaño", formatBytes(replay.sizeBytes)],
  ];

  return (
    <>
      <KpiRow>
        <Kpi label="Duración" value={formatDuration(replay.durationMs)} />
        <Kpi label="Errores" value={replay.errorCount} tone={replay.errorCount > 0 ? "bad" : undefined} />
        <Kpi label="Navegador" value={<span className="text-base">{named(replay.browser) ?? "—"}</span>} hint={named(replay.os) ?? undefined} />
        <Kpi label="Inicio" value={<span className="text-base"><RelTime value={replay.startedAt} /></span>} hint={absoluteTime(replay.startedAt)} />
      </KpiRow>
      <Disclosure icon="info" title="Detalles de la sesión" hint="Entorno, release, usuario, modo de grabación y tamaño." className="mb-4">
        <div className="event-facts">
          {facts
            .filter(([, v]) => v !== null && v !== undefined && v !== "")
            .map(([k, v]) => (
              <div key={k} className="fact">
                <span className="fact-k">{k}</span>
                <span className="fact-v">{v}</span>
              </div>
            ))}
        </div>
      </Disclosure>
      {unmasked && (
        <div className="callout rp-warn" role="note">
          <Icon name="alert" size={16} /> El SDK grabó esta sesión <strong>sin enmascarar</strong>
          {masking?.maskAllText === false ? " el texto" : ""}
          {masking?.maskAllInputs === false ? " los campos" : ""}
          {masking?.blockAllMedia === false ? " las imágenes" : ""}: puede contener datos personales.
        </div>
      )}
      <div className="rp-layout">
        <section className="rp-main" aria-label="Reproductor">
          {recording.error && !recording.data ? (
            <ErrorState message={recording.error} onRetry={recording.reload} />
          ) : !recording.data ? (
            <div className="rp-player rp-player-empty">Descargando grabación…</div>
          ) : (
            <Suspense fallback={<div className="rp-player rp-player-empty">Cargando reproductor…</div>}>
              <Player ref={player} events={recording.data} markers={markers} onTime={setNow} />
            </Suspense>
          )}
          {replay.errors.length > 0 && (
            <div className="rp-errors-list">
              <h2 className="rp-h2">Errores en esta sesión</h2>
              <ul>
                {replay.errors.map((err) => (
                  <li key={err.eventId}>
                    <Icon name="bug" size={14} />
                    <Link to={`${base}/issues/${err.issueId}?event=${err.eventId}`}>{err.shortId}</Link>
                    <span className="rp-error-title">{err.title}</span>
                    <Button type="button" variant="ghost" size="sm" onClick={() => player.current?.seekTo(Date.parse(err.timestamp) - 3000)}>
                      Ver momento
                    </Button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {replay.urls.length > 0 && (
            <Disclosure variant="plain" icon="globe" title={`Páginas visitadas (${replay.urls.length})`} className="rp-urls">
              <ul>
                {replay.urls.map((u) => (
                  <li key={u} className="mono small break-all">
                    {u}
                  </li>
                ))}
              </ul>
            </Disclosure>
          )}
        </section>
        <aside className="rp-side" aria-label="Línea de tiempo">
          <Tabs
            idPrefix="rp-tl"
            label="Filtrar la línea de tiempo"
            variant="segmented"
            className="rp-tabs"
            tabs={FILTERS.map((f) => ({ id: f.id, label: f.label, count: counts[f.id] }))}
            value={filter}
            onChange={setFilter}
          />
          <div id="rp-tl-panel" role="tabpanel" aria-labelledby={`rp-tl-tab-${filter}`} className="rp-tl-panel">
            {shown.length === 0 ? (
              <p className="muted small rp-empty">Nada que mostrar en esta categoría.</p>
            ) : (
              <ol className="rp-timeline" ref={listRef}>
                {shown.map((item, idx) => (
                  <TimelineRow
                    key={`${item.timestamp}-${idx}`}
                    item={item}
                    index={idx}
                    active={idx === activeIndex}
                    past={now !== null && item.epochMs <= now}
                    start={Date.parse(replay.startedAt)}
                    base={base}
                    onSeek={() => player.current?.seekTo(item.epochMs)}
                  />
                ))}
              </ol>
            )}
          </div>
        </aside>
      </div>
    </>
  );
}

function TimelineRow({
  item,
  index,
  active,
  past,
  start,
  base,
  onSeek,
}: {
  item: TimelineItem & { epochMs: number };
  index: number;
  active: boolean;
  past: boolean;
  start: number;
  base: string;
  onSeek: () => void;
}) {
  const kind = KIND[item.kind] ?? KIND.breadcrumb;
  const level = item.kind === "error" ? "error" : item.kind === "console" ? item.level ?? "log" : null;
  const status = item.data && typeof item.data.statusCode === "number" ? item.data.statusCode : null;
  const label = item.kind === "breadcrumb" ? item.category || kind.label : kind.label;
  return (
    <li
      data-index={index}
      className={`rp-item rp-kind-${item.kind}${level ? ` rp-level-${level}` : ""}${active ? " is-active" : ""}${past ? " is-past" : ""}`}
    >
      <button type="button" className="rp-item-btn" onClick={onSeek} title="Ir a este momento">
        <span className="rp-item-icon" aria-hidden="true">
          <Icon name={kind.icon} size={14} />
        </span>
        <span className="rp-item-body">
          <span className="rp-item-head">
            <span className="rp-item-kind">{label}</span>
            {status !== null && <span className={`rp-status${status >= 400 ? " is-bad" : ""}`}>{status}</span>}
            {item.data && typeof item.data.durationMs === "number" && <span className="muted small">{item.data.durationMs} ms</span>}
            <span className="rp-item-time mono">{formatDuration(item.epochMs - start)}</span>
          </span>
          <span className="rp-item-msg">{item.message || item.category}</span>
        </span>
      </button>
      {item.kind === "error" && item.data && (
        <Link className="rp-item-link small" to={`${base}/issues/${item.data.issueId}?event=${item.data.eventId}`}>
          {String(item.data.shortId)} <Icon name="arrowUpRight" size={12} />
        </Link>
      )}
    </li>
  );
}
