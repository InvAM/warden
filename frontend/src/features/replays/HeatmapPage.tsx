// Heatmaps: where people click, where the pointer goes and how far they scroll on each page, drawn over the page
// itself (rebuilt from a recording, masked like every replay), plus the signs of frustration (rage clicks), the
// most clicked elements and the sessions worth watching. Pick a page on the left; everything stays on this page.
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { EmptyState, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { FilterSelect } from "../../components/FilterSelect";
import { buttonVariants } from "../../components/ui/button";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { cn } from "../../lib/cn";
import { formatDuration, replaysApi, type Heatmap, type HeatDevice, type RecordingEvent } from "./api";
import "./replays.css";
import "./heatmap.css";

type Mode = "clicks" | "moves" | "scroll";
const DEVICES: { id: HeatDevice; label: string }[] = [
  { id: "desktop", label: "Computadora" },
  { id: "tablet", label: "Tablet" },
  { id: "mobile", label: "Teléfono" },
];
const DAYS = [1, 7, 14, 30];

export function HeatmapPage() {
  const { org } = useOrg();
  const { project } = useProject();
  useDocumentTitle(`Mapas de calor · ${project.name}`);
  const [params, setParams] = useSearchParams();
  const device = (params.get("dispositivo") as HeatDevice) || "desktop";
  const days = Number(params.get("dias")) || 7;
  const mode = (params.get("ver") as Mode) || "clicks";
  const set = (changes: Record<string, string | null>) =>
    setParams(
      (p) => {
        const next = new URLSearchParams(p);
        for (const [k, v] of Object.entries(changes)) v ? next.set(k, v) : next.delete(k);
        return next;
      },
      { replace: true },
    );
  const pages = useAsync(() => replaysApi.heatPages(org.slug, project.slug, device, days), [org.slug, project.slug, device, days]);
  const path = params.get("pagina") ?? pages.data?.pages[0]?.path ?? null;
  const base = `/${org.slug}/${project.slug}`;

  return (
    <div className="page page-wide hm-page">
      <PageHeader
        title="Mapas de calor"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: base },
          { label: "Grabaciones", to: `${base}/replays` },
          { label: "Mapas de calor" },
        ]}
        actions={
          <Link to={`${base}/replays`} className={buttonVariants({ variant: "outline", size: "sm" })}>
            <Icon name="video" size={14} /> Ver grabaciones
          </Link>
        }
      >
        <p className="page-sub">
          Dónde hace clic la gente, por dónde pasa el cursor, hasta dónde baja y dónde se frustra en cada página, sumando todas las
          sesiones grabadas. Solo se guardan posiciones, nunca lo que escribieron.
        </p>
      </PageHeader>

      <div className="hm-bar">
        <Tabs idPrefix="hm-device" label="Dispositivo" variant="segmented" value={device} onChange={(v) => set({ dispositivo: v, pagina: null })} tabs={DEVICES} />
        <Tabs
          idPrefix="hm-mode"
          label="Qué ver"
          variant="segmented"
          value={mode}
          onChange={(v) => set({ ver: v })}
          tabs={[
            { id: "clicks", label: "Clics" },
            { id: "moves", label: "Movimiento" },
            { id: "scroll", label: "Scroll" },
          ]}
        />
        <FilterSelect
          id="hm-days"
          label="Periodo"
          icon="clock"
          value={String(days)}
          onChange={(v) => set({ dias: v, pagina: null })}
          options={DAYS.map((d) => ({ id: String(d), label: d === 1 ? "Último día" : `Últimos ${d} días` }))}
        />
      </div>

      {pages.error && <ErrorState message={pages.error} onRetry={pages.reload} />}
      {!pages.data && !pages.error && <LoadingBlock rows={6} />}
      {pages.data && pages.data.pages.length === 0 && (
        <EmptyState
          icon="video"
          title="Todavía no hay clics grabados en este dispositivo"
          action={
            <Link to={`${base}/replays/settings`} className={buttonVariants({ size: "sm" })}>
              Configurar grabaciones
            </Link>
          }
        >
            <>
              Los mapas se arman con las grabaciones de sesión. Para grabar todas las visitas (no solo las que tienen error) usa{" "}
              <code>replaysSessionSampleRate: 1.0</code> en el SDK y activa las grabaciones del proyecto.
            </>
        </EmptyState>
      )}
      {pages.data && pages.data.pages.length > 0 && (
        <div className="hm">
          <aside className="hm-pages" aria-label="Páginas">
            <p className="hm-h">Páginas</p>
            <ul>
              {pages.data.pages.map((p) => (
                <li key={p.path}>
                  <button type="button" aria-current={p.path === path ? "true" : undefined} onClick={() => set({ pagina: p.path })}>
                    <span className="hm-path">{p.path}</span>
                    <span className="hm-meta">
                      {formatCount(p.clicks)} clics · {formatCount(p.sessions)} sesion{p.sessions === 1 ? "" : "es"}
                      {p.rage > 0 && <span className="hm-rage-tag"> · {formatCount(p.rage)} de frustración</span>}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </aside>
          {path && <HeatView key={`${path}|${device}|${days}`} org={org.slug} project={project.slug} path={path} device={device} days={days} mode={mode} base={base} />}
        </div>
      )}
    </div>
  );
}

function HeatView({
  org,
  project,
  path,
  device,
  days,
  mode,
  base,
}: {
  org: string;
  project: string;
  path: string;
  device: HeatDevice;
  days: number;
  mode: Mode;
  base: string;
}) {
  const heat = useAsync(() => replaysApi.heatmap(org, project, path, device, days), [org, project, path, device, days]);
  const sample = heat.data?.sample ?? null;
  const recording = useAsync(
    () => (sample ? replaysApi.recording(org, project, sample.replayId).catch(() => null) : Promise.resolve(null)),
    [org, project, sample?.replayId],
  );
  if (heat.error) return <ErrorState message={heat.error} onRetry={heat.reload} />;
  if (!heat.data) return <LoadingBlock rows={8} />;
  const h = heat.data;
  const fold = h.scroll.find((s) => s.y >= h.viewport.height);
  const half = h.scroll.find((s) => s.pct <= 50);
  return (
    <section className="hm-view" aria-label={`Mapa de ${path}`}>
      <div className="hm-stats">
        <span>
          <b>{formatCount(h.clicks)}</b> clics
        </span>
        <span>
          <b>{formatCount(h.sessions)}</b> sesiones
        </span>
        {h.rage.length > 0 && (
          <span className="hm-rage-tag">
            <b>{formatCount(h.rage.length)}</b> clics de frustración
          </span>
        )}
        {mode === "scroll" && fold && (
          <span>
            <b>{Math.round(fold.pct)} %</b> baja más allá de la primera pantalla
          </span>
        )}
        {mode === "scroll" && half && (
          <span>
            la mitad se queda antes de <b>{half.y} px</b>
          </span>
        )}
      </div>
      {mode === "moves" && h.moves.length === 0 && (
        <p className="muted small">Sin movimiento de cursor grabado aquí (en teléfonos y tablets no hay cursor).</p>
      )}
      {mode === "clicks" && h.rage.length > 0 && (
        <p className="muted small">
          Los anillos rojos marcan clics de frustración: alguien hizo clic 3 veces o más en el mismo punto en menos de un segundo, casi siempre
          porque algo no respondió.
        </p>
      )}
      <div className="hm-lists">
        <div>
          <p className="hm-h">Elementos más clicados</p>
          {h.elements.length === 0 ? (
            <p className="muted small">Sin nombres de elementos para estos clics.</p>
          ) : (
            <ol className="hm-elements">
              {h.elements.slice(0, 8).map((el) => (
                <li key={el.target}>
                  <span className="hm-bar-fill" style={{ width: `${Math.max(2, el.pct)}%` }} aria-hidden="true" />
                  <code>{el.target}</code>
                  <span className="hm-num">
                    {formatCount(el.clicks)} · {el.pct} %
                  </span>
                </li>
              ))}
            </ol>
          )}
        </div>
        <div>
          <p className="hm-h">Sesiones para ver</p>
          {h.recordings.length === 0 ? (
            <p className="muted small">Sin sesiones.</p>
          ) : (
            <ul className="hm-recs">
              {h.recordings.slice(0, 6).map((r) => (
                <li key={r.replayId}>
                  <Link to={`${base}/replays/${r.replayId}`}>
                    <Icon name="play" size={13} />
                    <span>
                      <RelTime value={r.startedAt} /> · {formatDuration(r.durationMs)}
                    </span>
                    <span className="hm-num">
                      {r.clicks} clics
                      {r.rage > 0 && <span className="hm-rage-tag"> · {r.rage} de frustración</span>}
                      {r.errorCount > 0 && <span className="hm-rage-tag"> · {r.errorCount} error{r.errorCount === 1 ? "" : "es"}</span>}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      {mode === "scroll" && h.scrollSessions === 0 && (
        <p className="muted small">Sin datos de scroll para esta página en el periodo elegido. Prueba con un periodo más largo.</p>
      )}
      {h.truncated && <p className="muted small">Se dibujan los {formatCount(h.points.length)} clics más recientes.</p>}
      <HeatStage heat={h} mode={mode} events={recording.data ?? null} loadingPage={!!sample && recording.loading} />
    </section>
  );
}

/** The page (rrweb snapshot of a sample session, full height) with the heat drawn on a canvas above it. */
function HeatStage({ heat, mode, events, loadingPage }: { heat: Heatmap; mode: Mode; events: RecordingEvent[] | null; loadingPage: boolean }) {
  const boxRef = useRef<HTMLDivElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [pageHeight, setPageHeight] = useState(heat.pageHeight);
  const [scale, setScale] = useState(1);
  const [hasPage, setHasPage] = useState(false);
  const width = heat.viewport.width;
  const height = Math.max(pageHeight, heat.pageHeight, heat.viewport.height);

  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const fit = () => setScale(Math.min(1, box.clientWidth / width));
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(box);
    return () => ro.disconnect();
  }, [width]);

  // Background: replay the sample session up to its first click on this page and stretch the frame to the full page.
  useEffect(() => {
    const root = rootRef.current;
    if (!events || !root || !heat.sample) return;
    const playable = events.filter((ev) => ev.type !== 5).sort((a, b) => a.timestamp - b.timestamp);
    if (playable.length < 2 || !playable.some((ev) => ev.type === 2)) return;
    let cancelled = false;
    let replayer: { destroy: () => void } | null = null;
    import("@sentry/rrweb")
      .then(({ Replayer }) => {
        if (cancelled) return;
        root.replaceChildren();
        const r = new Replayer(playable as never[], {
          root,
          showWarning: false,
          mouseTail: false,
          UNSAFE_replayCanvas: false,
          insertStyleRules: ["a, button, input { pointer-events: none !important; }", ".replayer-mouse { display: none !important; }"],
        });
        replayer = r;
        r.pause(Math.max(0, heat.sample!.epochMs - r.getMetaData().startTime - 50));
        window.setTimeout(() => {
          if (cancelled) return;
          const frame = r.iframe;
          const doc = frame.contentDocument;
          const full = Math.max(doc?.documentElement.scrollHeight ?? 0, doc?.body?.scrollHeight ?? 0, heat.pageHeight);
          frame.style.width = `${width}px`;
          frame.style.height = `${full}px`;
          frame.contentWindow?.scrollTo(0, 0);
          setPageHeight(full);
          setHasPage(true);
        }, 250);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
      replayer?.destroy();
    };
  }, [events, heat.sample, heat.pageHeight, width]);

  const bands = useMemo(() => heat.scroll, [heat.scroll]);
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.clearRect(0, 0, width, height);
    if (mode === "clicks") drawClicks(ctx, heat.points, width, height);
    else if (mode === "moves") drawClicks(ctx, heat.moves, width, height, 1.5);
    else drawScroll(ctx, bands, width, height);
  }, [heat.points, heat.moves, bands, mode, width, height]);

  return (
    <div className="hm-box" ref={boxRef} style={{ height: Math.round(height * scale) }}>
      <div className={cn("hm-stage", !hasPage && "is-blank")} style={{ width, height, transform: `scale(${scale})` }}>
        <div className="hm-root" ref={rootRef} />
        <canvas
          ref={canvasRef}
          className="hm-canvas"
          role="img"
          aria-label={mode === "clicks" ? "Mapa de clics" : mode === "moves" ? "Mapa de movimiento del cursor" : "Mapa de scroll"}
        />
        {mode === "clicks" &&
          heat.rage.map(([fx, y], i) => <span key={i} className="hm-rage" style={{ left: fx * width, top: y }} aria-hidden="true" />)}
        {mode === "scroll" && (
          <div className="hm-fold" style={{ top: heat.viewport.height }}>
            <span>Fin de la primera pantalla</span>
          </div>
        )}
        {mode === "scroll" &&
          bands
            .filter((b, i) => b.y > 0 && i % 2 === 0 && Math.abs(b.y - heat.viewport.height) > 60)
            .map((b) => (
              <span key={b.y} className="hm-pct" style={{ top: b.y }}>
                {Math.round(b.pct)} % llega aquí
              </span>
            ))}
      </div>
      {!hasPage && (
        <p className="hm-note">{loadingPage ? "Reconstruyendo la página…" : "Sin imagen de la página: se muestra solo el mapa."}</p>
      )}
    </div>
  );
}

/** Classic heat: soft dots add up in the alpha channel, then alpha is mapped to blue → green → yellow → red. */
function drawClicks(ctx: CanvasRenderingContext2D, points: [number, number][], width: number, height: number, spread = 1) {
  const radius = Math.max(22, Math.round(width / 38)) * spread;
  const alpha = points.length > 400 ? 0.12 : points.length > 80 ? 0.22 : 0.4;
  for (const [fx, y] of points) {
    const x = fx * width;
    const g = ctx.createRadialGradient(x, y, 0, x, y, radius);
    g.addColorStop(0, `rgba(0,0,0,${alpha})`);
    g.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = g;
    ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
  }
  const image = ctx.getImageData(0, 0, width, height);
  const px = image.data;
  for (let i = 0; i < px.length; i += 4) {
    const a = px[i + 3] / 255;
    if (a === 0) continue;
    const [r, g, b] = heatColor(a);
    px[i] = r;
    px[i + 1] = g;
    px[i + 2] = b;
    px[i + 3] = Math.min(235, 70 + a * 240);
  }
  ctx.putImageData(image, 0, 0);
}

function heatColor(v: number): [number, number, number] {
  // 0 → blue, .35 → green, .65 → yellow, 1 → red
  const stops: [number, [number, number, number]][] = [
    [0, [43, 108, 255]],
    [0.35, [0, 200, 120]],
    [0.65, [255, 214, 10]],
    [1, [235, 40, 40]],
  ];
  for (let i = 1; i < stops.length; i++) {
    if (v <= stops[i][0]) {
      const [a, ca] = stops[i - 1];
      const [b, cb] = stops[i];
      const p = (v - a) / (b - a);
      return [0, 1, 2].map((k) => Math.round(ca[k] + (cb[k] - ca[k]) * p)) as [number, number, number];
    }
  }
  return stops[stops.length - 1][1];
}

function drawScroll(ctx: CanvasRenderingContext2D, bands: { y: number; pct: number }[], width: number, height: number) {
  for (let i = 0; i < bands.length; i++) {
    const top = bands[i].y;
    const bottom = bands[i + 1]?.y ?? height;
    const [r, g, b] = heatColor(bands[i].pct / 100);
    ctx.fillStyle = `rgba(${r},${g},${b},0.34)`;
    ctx.fillRect(0, top, width, bottom - top);
  }
}
