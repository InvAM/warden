import { Term } from "./Term";
import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { CodeBlock, PlatformIcon } from "./ui";
import { Icon } from "./Icon";
import { BeamSearch } from "./motion";
import { curlTest, setupGuide } from "../lib/snippets";
import { PLATFORMS, platformInfo } from "../lib/platforms";
import { api, type IssueSummary, type Platform } from "../api";
import { NativeSelect } from "./ui/native-select";
import { Button, buttonVariants } from "./ui/button";
import { cn } from "../lib/cn";

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    ta.remove();
    return ok;
  }
}

/**
 * A10: the copy action for a DSN. Solid (primary) by default because copying the DSN is why people open the
 * page; on success the icon pops into a check, a ring pulses out once and the label reads "Copiado".
 * Screen readers hear the new label (aria-live).
 */
export function DsnCopyButton({
  text,
  label = "Copiar DSN",
  variant = "default",
  className,
}: {
  text: string;
  label?: string;
  variant?: "default" | "outline" | "ghost" | "secondary";
  className?: string;
}) {
  const [state, setState] = useState<"idle" | "ok" | "fail">("idle");
  const [burst, setBurst] = useState(0);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const onClick = async () => {
    const ok = await copyText(text);
    setState(ok ? "ok" : "fail");
    if (ok) setBurst((b) => b + 1);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setState("idle"), 1800);
  };
  const shown = state === "ok" ? "Copiado" : state === "fail" ? "No se pudo copiar" : label;
  return (
    <Button
      type="button"
      variant={variant}
      size="sm"
      className={cn("copy-btn dsn-copy", state === "ok" && "is-copied", state === "fail" && "is-failed", className)}
      onClick={onClick}
    >
      <span key={`i${burst}`} className="copy-btn-icon" aria-hidden="true">
        <Icon name={state === "ok" ? "check" : "copy"} size={14} />
      </span>
      <span className="copy-btn-label" aria-live="polite">
        {shown}
      </span>
      {state === "ok" && <span key={`r${burst}`} className="copy-btn-ring" aria-hidden="true" />}
    </Button>
  );
}

export function DsnBox({ dsn }: { dsn: string | null }) {
  if (!dsn) {
    return (
      <div className="dsn-box is-missing">
        <Icon name="key" size={16} />
        <span>Este proyecto no tiene claves activas. Crea o activa una en la configuración del proyecto.</span>
      </div>
    );
  }
  return (
    <div className="dsn-box">
      <span className="dsn-label"><Term k="dsn">DSN</Term></span>
      <code className="dsn-value">{dsn}</code>
      <DsnCopyButton text={dsn} />
    </div>
  );
}

interface SetupGuideProps {
  platform: Platform | string;
  dsn: string | null;
  /** Let the user switch the snippet's platform without changing the project. */
  switchable?: boolean;
}

export function SetupGuideView({ platform, dsn, switchable = false }: SetupGuideProps) {
  const [shown, setShown] = useState<string>(platform);
  useEffect(() => setShown(platform), [platform]);
  const selectId = useId();
  const guide = setupGuide(shown, dsn);
  const info = platformInfo(shown);
  return (
    <div className="setup">
      <div className="setup-head">
        <div className="setup-sdk">
          <PlatformIcon platform={shown} size={32} />
          <div>
            <div className="setup-sdk-name">{info.label}</div>
            <div className="muted small">
              SDK: <code>{guide.sdk}</code>
            </div>
          </div>
        </div>
        {switchable && (
          <div className="setup-switch">
            <label htmlFor={selectId} className="sr-only">
              Ver instrucciones para
            </label>
            <NativeSelect id={selectId} size="sm" value={shown} onChange={(e) => setShown(e.target.value)}>
              {PLATFORMS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </NativeSelect>
          </div>
        )}
      </div>
      <DsnBox dsn={dsn} />
      <ol className="setup-steps">
        {guide.steps.map((s, i) => (
          <li key={i} className="setup-step">
            <div className="setup-step-title">{s.title}</div>
            {s.description && <p className="muted small">{s.description}</p>}
            <CodeBlock code={s.code} lang={s.lang} />
          </li>
        ))}
      </ol>
      {dsn && shown !== "other" && (
        <details className="setup-curl">
          <summary>Probar la conexión sin instalar nada</summary>
          <p className="muted small">Envía un evento de prueba directamente con curl. Debería aparecer en la lista en unos segundos.</p>
          <CodeBlock code={curlTest(dsn)} lang="bash" />
        </details>
      )}
      <p className="setup-foot muted small">
        Warden habla el protocolo de Sentry: cualquier SDK oficial funciona cambiando sólo el DSN.{" "}
        <a href={guide.docs} target="_blank" rel="noreferrer" className="link">
          Documentación del SDK <Icon name="external" size={12} />
        </a>
      </p>
    </div>
  );
}

/**
 * A9: "Esperando tu primer evento…" with the lamp's beam searching. Polls the issues list lightly (every
 * `interval` ms, paused while the tab is hidden, stopped on unmount) and celebrates once the first event lands.
 * It never blocks: the setup guide below stays usable and the page can be left at any time.
 */
export function FirstEventWatcher({
  org,
  project,
  interval = 5000,
  onArrive,
}: {
  org: string;
  project: string;
  interval?: number;
  onArrive?: (issue: IssueSummary) => void;
}) {
  const [first, setFirst] = useState<IssueSummary | null>(null);
  const onArriveRef = useRef(onArrive);
  onArriveRef.current = onArrive;

  useEffect(() => {
    if (first) return;
    let alive = true;
    let timer = 0;
    const ctrl = new AbortController();
    const tick = async () => {
      if (!document.hidden) {
        try {
          const res = await api.issues(org, project, { status: "all", limit: 1, sort: "firstSeen" }, ctrl.signal);
          if (!alive) return;
          if (res.total > 0 && res.results[0]) {
            setFirst(res.results[0]);
            onArriveRef.current?.(res.results[0]);
            return;
          }
        } catch {
          /* keep waiting quietly */
        }
      }
      if (alive) timer = window.setTimeout(tick, interval);
    };
    timer = window.setTimeout(tick, 1200);
    return () => {
      alive = false;
      ctrl.abort();
      window.clearTimeout(timer);
    };
  }, [org, project, interval, first]);

  return (
    <div className={`first-event${first ? " is-arrived" : " is-waiting"}`} role="status" aria-live="polite">
      {first ? (
        <>
          <span className="first-event-burst" aria-hidden="true">
            <Icon name="check" size={22} />
          </span>
          <div className="first-event-text">
            <h2>¡Llegó tu primer evento!</h2>
            <p className="muted">
              <strong>{first.metadata?.type ?? first.title}</strong>
              {first.metadata?.value ? `: ${first.metadata.value}` : ""}. Warden ya está vigilando este proyecto.
            </p>
          </div>
          <Link className={buttonVariants({ variant: "default" })} to={`/${org}/${project}/issues/${first.id}`}>
            Ver el issue <Icon name="arrowRight" size={16} />
          </Link>
        </>
      ) : (
        <>
          <BeamSearch size={52}>
            <Icon name="activity" size={18} />
          </BeamSearch>
          <div className="first-event-text">
            <h2>Esperando tu primer evento…</h2>
            <p className="muted">
              Instala el SDK con los pasos de abajo y provoca un error. Lo verás aquí en cuanto llegue; no hace falta recargar.
            </p>
          </div>
        </>
      )}
    </div>
  );
}
