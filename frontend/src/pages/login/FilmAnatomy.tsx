// The login film · "Anatomía de una petición": an app drawn like an anatomy plate (browser, API, services, data),
// filmed like a product video. A camera follows one purchase step by step: it zooms into the browser where someone
// presses "Pagar", travels down to the API and its logs, reaches the payments service that never answers, pulls back
// to show the diagnosis, the warning to the team and the fix. Zoomed in, every organ is a real component (a browser
// window, a log terminal, an HTTP call), so the film reads as the real thing and not as a diagram.
// Everything is a pure function of the clock (see film.tsx): the camera, the panels and the traffic.
import type { CSSProperties, ReactNode } from "react";
import { Cursor, backOut, countUp, easeInOut, easeOut, enter, lerp, seg, typed, type Chapter } from "./film";

export const ANATOMY_CHAPTERS: Chapter[] = [
  { id: "capas", label: "Capa por capa", duration: 4 },
  { id: "compra", label: "Una compra", duration: 8 },
  { id: "aviso", label: "Te avisa", duration: 4.6 },
  { id: "arreglo", label: "Se arregla", duration: 5.9 },
];

export const ANATOMY_CAPTIONS = [
  "Así es tu aplicación por dentro: navegador, API, servicios y datos. Warden mira cada capa.",
  "Sigue una compra paso a paso: el clic en «Pagar», la API que la recibe y el servicio de pagos que nunca responde.",
  "Warden junta los cientos de errores en un solo issue y avisa al equipo, solo de lo nuevo.",
  "Sale el arreglo, pagos vuelve a responder y el issue se cierra solo con esa versión.",
];

// Moments on the global clock (seconds).
const CLICK = 5.4; // the person presses "Pagar"
const AT_API = 7.0; // the request reaches checkout
const TO_PAGOS = 8.4; // checkout calls payments
const AT_PAGOS = 9.2;
const TIMEOUT = 10.6; // payments gives up
const CARD = 11.6;
const WARN = 13.4;
const FIX = 16.6;
const FIXED = 17.9;

const CX = 262;
const UX = 72;
const UY = 17;
const LAYERS = [
  { label: "Navegador", sub: "lo que ve la persona" },
  { label: "API", sub: "recibe cada petición" },
  { label: "Servicios", sub: "pagos y agentes de IA" },
  { label: "Datos", sub: "donde se guarda todo" },
];

interface Organ {
  id: string;
  label: string;
  layer: number;
  /** Position on the plate, -1..1 along its horizontal diagonal. */
  at: number;
  kind: "web" | "svc" | "db" | "ai";
}
const ORGANS: Organ[] = [
  { id: "web", label: "Tienda web", layer: 0, at: 0, kind: "web" },
  { id: "api", label: "API", layer: 1, at: -0.42, kind: "svc" },
  { id: "checkout", label: "Checkout", layer: 1, at: 0.42, kind: "svc" },
  { id: "agente", label: "Agente IA", layer: 2, at: -0.62, kind: "ai" },
  { id: "pagos", label: "Pagos", layer: 2, at: 0.62, kind: "svc" },
  { id: "db", label: "Base de datos", layer: 3, at: 0, kind: "db" },
];
const EDGES: [string, string, number][] = [
  ["web", "api", 0.42],
  ["web", "checkout", 0.36],
  ["api", "agente", 0.3],
  ["api", "db", 0.34],
  ["checkout", "db", 0.38],
  ["checkout", "pagos", 0.33],
];
const organ = Object.fromEntries(ORGANS.map((o) => [o.id, o]));
const FAIL_EDGE = "checkout-pagos";
const LAYER_Y = (i: number) => 92 + i * 74;
const home = (id: string) => ({ x: CX + organ[id].at * UX * 2, y: LAYER_Y(organ[id].layer) });

// Panels: designed at 252×176 and shown at a third of that above their organ; the camera's zoom makes them life-size.
const PANEL_W = 252;
const PANEL_H = 176;
const PANEL_SCALE = 1 / 3;
const panelCenter = (id: string) => ({ x: home(id).x, y: home(id).y - 10 - (PANEL_H * PANEL_SCALE) / 2 });

interface Shot {
  at: number;
  x: number;
  y: number;
  z: number;
}
const WIDE = { x: 320, y: 200, z: 1 };
const CLOSE = 3;
const SHOTS: Shot[] = [
  { at: 0, ...WIDE },
  { at: 4.0, ...WIDE },
  { at: 4.8, ...panelCenter("web"), z: CLOSE },
  { at: 6.0, ...panelCenter("web"), z: CLOSE },
  { at: AT_API, ...panelCenter("checkout"), z: CLOSE },
  { at: TO_PAGOS, ...panelCenter("checkout"), z: CLOSE },
  { at: AT_PAGOS, ...panelCenter("pagos"), z: CLOSE },
  { at: 11.0, ...panelCenter("pagos"), z: CLOSE },
  { at: 11.9, ...WIDE },
  { at: 13.0, ...WIDE },
  { at: 13.8, x: 500, y: 140, z: 1.6 },
  { at: 16.4, x: 500, y: 140, z: 1.6 },
  { at: 17.0, x: 500, y: 285, z: 1.6 },
  { at: 18.1, x: 500, y: 285, z: 1.6 },
  { at: 18.9, ...panelCenter("pagos"), z: CLOSE },
  { at: 20.4, ...panelCenter("pagos"), z: CLOSE },
  { at: 21.3, ...WIDE },
];

/** Where the camera looks at second `t`: eased travel between shots. Zoom dips a little mid-travel, like a real pan. */
function camera(t: number): { x: number; y: number; z: number } {
  let a = SHOTS[0];
  for (const b of SHOTS.slice(1)) {
    if (t < b.at) {
      const p = easeInOut(seg(t, a.at, b.at));
      const far = Math.hypot(b.x - a.x, b.y - a.y) > 40 && a.z > 1.5 && b.z > 1.5;
      const dip = far ? Math.sin(p * Math.PI) * 0.35 : 0;
      return { x: lerp(a.x, b.x, p), y: lerp(a.y, b.y, p), z: lerp(a.z, b.z, p) - dip };
    }
    a = b;
  }
  return a;
}

/** The four corners of a plate centred at `cy`. */
function plate(cy: number, dy = 0): string {
  const w = UX * 2;
  const h = UY * 2;
  return `${CX - w},${cy + dy} ${CX},${cy - h + dy} ${CX + w},${cy + dy} ${CX},${cy + h + dy}`;
}

export function FilmAnatomy({ t }: { t: number; index: number; start: number }) {
  const failing = t >= TIMEOUT && t < FIXED;
  const fixed = t >= FIXED;
  const errors = t < TIMEOUT ? 0 : t < FIXED ? countUp(t, TIMEOUT, WARN + 1, 0, 312) : 312;
  const rpm = Math.round(1840 + Math.sin(t * 1.7) * 60 + Math.sin(t * 4.3) * 25);
  const errRate = failing ? Math.min(18, Math.round(lerp(0, 18, seg(t, TIMEOUT, TIMEOUT + 1.5)))) : 0;

  // The body opens: the layers start stacked together and separate, then the labels are drawn.
  const open = easeInOut(seg(t, 0.35, 1.7));
  const cy = (i: number) => lerp(203 + (i - 1.5) * 9, LAYER_Y(i), open);
  const pos = (id: string) => ({ x: CX + organ[id].at * UX * 2, y: cy(organ[id].layer) });
  const flow = seg(t, 1.5, 2.2);
  const pagos = pos("pagos");
  const cam = camera(t);
  const world: CSSProperties = {
    transform: `translate(${320 - cam.x * cam.z}px, ${200 - cam.y * cam.z}px) scale(${cam.z})`,
  };
  // The purchase being followed: one bright request from the browser to checkout, then to payments.
  const hero =
    t >= CLICK + 0.2 && t < AT_API
      ? mix(pos("web"), pos("checkout"), easeInOut(seg(t, CLICK + 0.2, AT_API)))
      : t >= TO_PAGOS && t < AT_PAGOS
        ? mix(pos("checkout"), pos("pagos"), easeInOut(seg(t, TO_PAGOS, AT_PAGOS)))
        : null;

  return (
    <div className="fm fa">
      <div className="fa-world" style={world}>
        <svg className="fm-svg" viewBox="0 0 640 400" aria-hidden="true">
          <defs>
            <radialGradient id="fa-glow-bad">
              <stop offset="0%" stopColor="#ff6b5f" stopOpacity="0.55" />
              <stop offset="100%" stopColor="#ff6b5f" stopOpacity="0" />
            </radialGradient>
            <radialGradient id="fa-glow-ok">
              <stop offset="0%" stopColor="#00c26f" stopOpacity="0.45" />
              <stop offset="100%" stopColor="#00c26f" stopOpacity="0" />
            </radialGradient>
            <radialGradient id="fa-glow-hero">
              <stop offset="0%" stopColor="#ffffff" stopOpacity="0.9" />
              <stop offset="35%" stopColor="#5cf2b0" stopOpacity="0.6" />
              <stop offset="100%" stopColor="#5cf2b0" stopOpacity="0" />
            </radialGradient>
          </defs>

          {LAYERS.map((layer, i) => {
            const y = cy(i);
            const bad = i === 2 && failing;
            const drawn = easeOut(seg(t, 1.5 + i * 0.22, 2.0 + i * 0.22));
            return (
              <g key={layer.label}>
                <polygon points={plate(y, 6)} className="fa-plate-side" />
                <polygon points={plate(y)} className={`fa-plate${bad ? " is-bad" : ""}`} />
                {/* Leader line and label, like the callouts of an anatomy plate. */}
                <g style={{ opacity: drawn }}>
                  <line x1={lerp(CX - UX * 2 - 3, 100, drawn)} y1={y} x2={CX - UX * 2 - 3} y2={y} className="fa-leader" />
                  <circle cx={CX - UX * 2 - 3} cy={y} r="2" className="fa-leader-end" />
                  <circle cx="22" cy={y - 4} r="8" className={`fa-num${bad ? " is-bad" : ""}`} />
                  <text x="22" y={y - 0.8} className="fa-num-text" textAnchor="middle">
                    {i + 1}
                  </text>
                  <text x="36" y={y - 2} className={`fa-label${bad ? " is-bad" : ""}`}>
                    {layer.label}
                  </text>
                  <text x="36" y={y + 9} className="fa-sub">
                    {bad ? "aquí está la falla" : layer.sub}
                  </text>
                </g>
              </g>
            );
          })}

          {EDGES.map(([a, b, speed]) => {
            const id = `${a}-${b}`;
            const A = pos(a);
            const B = pos(b);
            const bad = id === FAIL_EDGE && failing;
            const n = 4;
            return (
              <g key={id} style={{ opacity: open }}>
                <line x1={A.x} y1={A.y} x2={B.x} y2={B.y} className={`fm-edge fa-nerve${bad ? " is-bad" : ""}`} />
                {Array.from({ length: n }, (_, i) => {
                  let p = (t * speed + i / n) % 1;
                  let o = flow;
                  if (bad) {
                    // Requests to payments stall on the way and fade out.
                    o *= p > 0.55 ? Math.max(0, 1 - (p - 0.55) / 0.2) : 1;
                    p = Math.min(p, 0.62);
                  }
                  return (
                    <circle
                      key={i}
                      cx={lerp(A.x, B.x, p)}
                      cy={lerp(A.y, B.y, p)}
                      r={bad ? 3.2 : 2.6}
                      className={`fm-dot${bad ? " is-bad" : ""}`}
                      style={{ opacity: o }}
                    />
                  );
                })}
              </g>
            );
          })}

          {failing && <circle cx={pagos.x} cy={pagos.y} r={34 + Math.sin(t * 6) * 5} fill="url(#fa-glow-bad)" />}
          {fixed && t < FIXED + 1.6 && (
            <circle
              cx={pagos.x}
              cy={pagos.y}
              r={24 + seg(t, FIXED, FIXED + 1.6) * 56}
              fill="url(#fa-glow-ok)"
              style={{ opacity: 1 - seg(t, FIXED, FIXED + 1.6) }}
            />
          )}

          {ORGANS.map((o) => {
            const { x, y } = pos(o.id);
            const bad = o.id === "pagos" && failing;
            const healed = o.id === "pagos" && fixed;
            return (
              <g key={o.id}>
                <ellipse cx={x} cy={y} rx="9" ry="5" className={`fa-organ k-${o.kind}${bad ? " is-bad" : ""}${healed ? " is-ok" : ""}`} />
                <text x={x + 13} y={y + 3.5} className={`fa-organ-label${bad ? " is-bad" : ""}`} style={{ opacity: flow }}>
                  {o.label}
                </text>
              </g>
            );
          })}

          {hero && (
            <>
              <circle cx={hero.x} cy={hero.y} r="11" fill="url(#fa-glow-hero)" />
              <circle cx={hero.x} cy={hero.y} r="3.2" fill="#fff" />
            </>
          )}

          {/* The diagnosis: a callout from the failing organ to the issue Warden opened. */}
          {t >= CARD - 0.4 && (
            <polyline
              points={`${pagos.x + 48},${pagos.y} ${lerp(pagos.x + 48, 452, easeOut(seg(t, CARD - 0.4, CARD)))},${pagos.y} ${lerp(pagos.x + 48, 474, easeOut(seg(t, CARD - 0.4, CARD)))},${lerp(pagos.y, 214, easeOut(seg(t, CARD - 0.2, CARD + 0.2)))}`}
              className={`fa-callout${fixed ? " is-ok" : ""}`}
            />
          )}
        </svg>

        <Panel id="web" t={t} from={4.3} to={6.9} title="tienda.example.com/checkout" chrome="browser">
          <BrowserBody t={t} />
        </Panel>
        <Panel id="checkout" t={t} from={6.5} to={9.0} title="checkout · logs en vivo" chrome="terminal">
          <LogBody t={t} />
        </Panel>
        <Panel id="pagos" t={t} from={8.7} to={12.3} title="Llamada a pagos" chrome="plain">
          <CallBody t={t} />
        </Panel>
        <Panel id="pagos" t={t} from={18.3} to={21.4} title="Llamada a pagos" chrome="plain">
          <CallBody t={t} healed />
        </Panel>

        {t >= CARD && (
          <div className={`fm-card${fixed ? " is-ok" : ""}`} style={enter(t, CARD, 0.45, 12)}>
            <p className="fm-card-kicker">{fixed ? "✓ Corregido en tienda@2.4.2" : "Diagnóstico: error nuevo"}</p>
            <p className="fm-card-title">TimeoutError: pagos no respondió en 10 s</p>
            <p className="fm-card-meta">
              <b className="tabular-nums">{errors}</b> eventos · <b className="tabular-nums">{Math.round(errors * 0.31)}</b> personas · capa 3
            </p>
            <div className="fm-card-bars" aria-hidden="true">
              {Array.from({ length: 16 }, (_, i) => {
                const h = seg(t, TIMEOUT + i * 0.12, TIMEOUT + 0.3 + i * 0.12) * (fixed && i > 11 ? 0.15 : 0.35 + ((i * 37) % 10) / 14);
                return <i key={i} style={{ height: `${Math.max(6, h * 100)}%` }} />;
              })}
            </div>
          </div>
        )}

        <div className="fm-alerts">
          {t >= WARN + 0.5 && (
            <div className="fm-alert fa-chat" style={enter(t, WARN + 0.5, 0.4, -10)}>
              <span className="fm-alert-ico">W</span>
              <span>
                <b>
                  Warden <em>APP</em> <i>#equipo-tienda</i>
                </b>
                <small>🔴 Error nuevo: pagos no respondió en 10 s</small>
              </span>
            </div>
          )}
          {t >= WARN + 1.4 && (
            <div className="fm-alert" style={enter(t, WARN + 1.4, 0.4, -10)}>
              <span className="fm-alert-ico">@</span>
              <span>
                <b>Correo a 3 personas</b>
                <small>Con el issue, los usuarios afectados y la versión</small>
              </span>
            </div>
          )}
        </div>

        {t >= FIX && (
          <div className="fm-deploy fa-deploy" style={enter(t, FIX, 0.45, 12)}>
            <span className={`fm-deploy-dot${fixed ? " is-ok" : ""}`} />
            {fixed ? "tienda@2.4.2 publicado" : "Publicando tienda@2.4.2…"}
            <span className="fm-deploy-bar">
              <i style={{ width: `${easeOut(seg(t, FIX + 0.2, FIXED)) * 100}%` }} />
            </span>
          </div>
        )}
      </div>

      {/* Heads-up line: stays put while the camera moves. */}
      <div className="fm-top fa-hud">
        <span className="fm-live">
          <i /> Anatomía de una petición · Tienda
        </span>
        <span className="fm-stat">
          <b className="tabular-nums">{rpm.toLocaleString("es-PE")}</b> peticiones/min
        </span>
        <span className={`fm-stat${errRate ? " is-bad" : ""}`}>
          <b className="tabular-nums">{errRate} %</b> con error
        </span>
      </div>
    </div>
  );
}

function mix(a: { x: number; y: number }, b: { x: number; y: number }, p: number) {
  return { x: lerp(a.x, b.x, p), y: lerp(a.y, b.y, p) };
}

/** A component standing above its organ, visible between `from` and `to`. */
function Panel({
  id,
  t,
  from,
  to,
  title,
  chrome,
  children,
}: {
  id: string;
  t: number;
  from: number;
  to: number;
  title: string;
  chrome: "browser" | "terminal" | "plain";
  children: ReactNode;
}) {
  if (t < from || t > to) return null;
  const { x, y } = home(id);
  const appear = backOut(seg(t, from, from + 0.4));
  const leave = 1 - seg(t, to - 0.3, to);
  const w = PANEL_W * PANEL_SCALE;
  const h = PANEL_H * PANEL_SCALE;
  return (
    <div
      className="fa-panel-slot"
      style={{ left: x - w / 2, top: y - 10 - h, width: w, height: h, opacity: Math.min(1, seg(t, from, from + 0.25)) * leave }}
    >
      <span className="fa-panel-stem" />
      <div
        className={`fa-panel is-${chrome}`}
        style={{ width: PANEL_W, height: PANEL_H, transform: `scale(${PANEL_SCALE * (0.85 + 0.15 * appear)})` }}
      >
        <div className="fa-panel-bar">
          {chrome !== "plain" && (
            <span className="fa-lights">
              <i />
              <i />
              <i />
            </span>
          )}
          <span className="fa-panel-title">{title}</span>
        </div>
        <div className="fa-panel-body">{children}</div>
      </div>
    </div>
  );
}

/** The shop's payment page: the cursor arrives and presses "Pagar". */
function BrowserBody({ t }: { t: number }) {
  const sent = t >= CLICK;
  return (
    <>
      <p className="fa-pay-title">Pago</p>
      <div className="fa-field">
        <small>Número de tarjeta</small>
        <span>•••• •••• •••• 4242</span>
      </div>
      <div className="fa-field-row">
        <div className="fa-field">
          <small>Vence</small>
          <span>••/••</span>
        </div>
        <div className="fa-field">
          <small>CVV</small>
          <span>•••</span>
        </div>
      </div>
      <div className={`fa-pay-btn${sent ? " is-busy" : ""}`} style={{ transform: `scale(${t >= CLICK - 0.06 && t < CLICK + 0.14 ? 0.97 : 1})` }}>
        {sent ? (
          <>
            <span className="fa-spin" style={{ transform: `rotate(${t * 420}deg)` }} /> Procesando pago…
          </>
        ) : (
          "Pagar S/ 249.70"
        )}
      </div>
      <Cursor
        t={t}
        keys={[
          { at: 4.6, x: 214, y: 30 },
          { at: CLICK, x: 150, y: 112, click: true },
        ]}
      />
    </>
  );
}

const LOG_LINES: { at: number; text: string; tone?: "ok" | "warn" }[] = [
  { at: AT_API, text: "POST /api/checkout" },
  { at: AT_API + 0.35, text: "validar_carrito · ok", tone: "ok" },
  { at: AT_API + 0.7, text: "consultar_stock · ok", tone: "ok" },
  { at: AT_API + 1.05, text: "cobrar → pagos.example.com…", tone: "warn" },
];

/** Checkout's log, line by line as the request advances. */
function LogBody({ t }: { t: number }) {
  return (
    <ul className="fa-log">
      {LOG_LINES.filter((l) => t >= l.at).map((l, i) => (
        <li key={l.text} className={l.tone ? `is-${l.tone}` : undefined}>
          <time>12:04:0{i + 1}</time>
          <span>{typed(l.text, t, l.at, l.at + 0.3)}</span>
        </li>
      ))}
    </ul>
  );
}

/** The call to the payments service: waiting, then no answer. After the fix, an answer in milliseconds. */
function CallBody({ t, healed = false }: { t: number; healed?: boolean }) {
  const waited = lerp(0, 10, seg(t, AT_PAGOS, TIMEOUT));
  const dead = !healed && t >= TIMEOUT;
  return (
    <div className="fa-call">
      <p className="fa-call-req">
        <b>POST</b> pagos.example.com/v3/authorize
      </p>
      <div className="fa-call-wait">
        <span className={`fa-call-fill${dead ? " is-bad" : healed ? " is-ok" : ""}`} style={{ width: `${healed ? 4 : waited * 10}%` }} />
      </div>
      {healed ? (
        <p className="fa-call-status is-ok">
          <b>200 OK</b> · respondió en 182 ms
        </p>
      ) : dead ? (
        <p className="fa-call-status is-bad">
          <b>Sin respuesta</b> · se rindió a los 10 s
        </p>
      ) : (
        <p className="fa-call-status">
          <span className="fa-spin" style={{ transform: `rotate(${t * 420}deg)` }} /> Esperando respuesta…{" "}
          <b className="tabular-nums">{waited.toFixed(1)} s</b>
        </p>
      )}
      <p className="fa-call-foot">{healed ? "tienda@2.4.2 · con reintentos y tiempo de espera corto" : "tiempo de espera máximo: 10 s"}</p>
    </div>
  );
}
