import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, api, errorMessage } from "../api";
import { useSession } from "../session";
import { Icon } from "../components/Icon";
import { ErrorState, Spinner } from "../components/ui";
import { useTheme } from "../lib/theme";
import { useDocumentTitle } from "../lib/hooks";
import { markJustLoggedIn, useReducedMotion, wait } from "../lib/motion";
import { Splash } from "../layout/guards";
import { SsoLogin } from "../features/access/SsoLogin";
import { MagicLinkLogin } from "../features/access/platform";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { cn } from "../lib/cn";
import { METHOD_LABEL, forgetLogin, readLastLogin, rememberLogin, type LastLogin, type LoginMethod } from "../lib/lastLogin";
import { LoginStage } from "./login/LoginStage";

interface GoogleIdApi {
  initialize: (cfg: {
    client_id: string;
    callback: (resp: { credential: string }) => void;
    hd?: string;
    auto_select?: boolean;
    ux_mode?: "popup" | "redirect";
    itp_support?: boolean;
    use_fedcm_for_button?: boolean;
  }) => void;
  renderButton: (el: HTMLElement, opts: Record<string, unknown>) => void;
  disableAutoSelect: () => void;
}

declare global {
  interface Window {
    google?: { accounts: { id: GoogleIdApi } };
  }
}

const GSI_SRC = "https://accounts.google.com/gsi/client";
let gsiPromise: Promise<void> | null = null;

function loadGsi(): Promise<void> {
  if (window.google?.accounts?.id) return Promise.resolve();
  if (gsiPromise) return gsiPromise;
  gsiPromise = new Promise<void>((resolve, reject) => {
    const s = document.createElement("script");
    s.src = GSI_SRC;
    s.async = true;
    s.defer = true;
    s.onload = () => resolve();
    s.onerror = () => {
      gsiPromise = null;
      reject(new Error("No se pudo cargar Google Sign-In. Revisa tu conexión o bloqueadores."));
    };
    document.head.appendChild(s);
  });
  return gsiPromise;
}

/** Only allow same-origin relative redirects. */
function safeNext(next: string | null): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/login")) return "/";
  return next;
}

// ---------------------------------------------------------------- Email helpers

function splitEmail(v: string) {
  const at = v.indexOf("@");
  return at < 0 ? { local: v, domain: null as string | null } : { local: v.slice(0, at), domain: v.slice(at + 1) };
}

/** The completion offered while typing (`famos` → `famos@pattern.pe`), or null. */
function suggestEmail(v: string, domains: string[]): string | null {
  if (!domains.length || !v || /\s/.test(v)) return null;
  const { local, domain } = splitEmail(v);
  if (!local) return null;
  if (domain === null) return `${local}@${domains[0]}`;
  const match = domains.find((d) => d.startsWith(domain.toLowerCase()) && d !== domain.toLowerCase());
  return match ? `${local}@${match}` : null;
}

/** Edit distance, capped: enough to catch "patern.pe" / "pattern.com.pe" typos. */
function distance(a: string, b: string): number {
  const m = a.length;
  const n = b.length;
  const row = Array.from({ length: n + 1 }, (_, j) => j);
  for (let i = 1; i <= m; i++) {
    let prev = row[0];
    row[0] = i;
    for (let j = 1; j <= n; j++) {
      const tmp = row[j];
      row[j] = Math.min(row[j] + 1, row[j - 1] + 1, prev + (a[i - 1] === b[j - 1] ? 0 : 1));
      prev = tmp;
    }
  }
  return row[n];
}

/** P2: the allowed address the user most likely meant (`famos@patern.pe` → `famos@pattern.pe`), or null. */
function correctEmail(v: string, domains: string[]): string | null {
  if (!domains.length) return null;
  const { local, domain } = splitEmail(v.trim());
  if (!local || domain === null) return null;
  const d = domain.toLowerCase();
  if (domains.includes(d)) return null;
  let best = domains[0];
  let bestD = Infinity;
  for (const x of domains) {
    const dd = distance(d, x);
    if (dd < bestD) {
      best = x;
      bestD = dd;
    }
  }
  return `${local}@${best}`;
}

type EmailState = "empty" | "partial" | "ok" | "foreign" | "malformed";

function emailState(v: string, domains: string[]): EmailState {
  const t = v.trim();
  if (!t) return "empty";
  const { local, domain } = splitEmail(t);
  if (domain === null) return "partial";
  if (!local || domain.includes("@")) return "malformed";
  const d = domain.toLowerCase();
  if (!domains.length) return /^[^\s@]+\.[^\s@]{2,}$/.test(d) ? "ok" : "partial";
  if (domains.includes(d)) return "ok";
  if (domains.some((x) => x.startsWith(d))) return "partial";
  return "foreign";
}

function humanLoginError(err: unknown, domain: string | undefined): string {
  if (err instanceof ApiError) {
    const msg = err.message.toLowerCase();
    if (err.status === 0) return "No pudimos contactar a Warden. Revisa tu conexión e inténtalo otra vez.";
    if (err.status === 403 && msg.includes("dominio"))
      return domain ? `Ese correo no es de Pattern. Entra con tu cuenta @${domain}.` : err.message;
    if (err.status === 403 && msg.includes("desactivada"))
      return "Tu cuenta está desactivada. Pide a un administrador de tu organización que la reactive.";
    if (err.status === 400) return `Ese correo no parece válido. Revisa que esté completo, p. ej. nombre@${domain ?? "pattern.pe"}.`;
    if (err.status === 404) return "El acceso de desarrollo está apagado en este servidor. Entra con Google o SSO.";
    if (err.status === 503) return "Google no respondió a tiempo. Inténtalo de nuevo en unos segundos.";
    if (err.status >= 500) return "Warden tuvo un problema al abrir tu sesión. Inténtalo de nuevo en unos segundos.";
  }
  return errorMessage(err);
}

// ---------------------------------------------------------------- Page

type Phase = "idle" | "busy" | "success" | "leaving";

export function LoginPage() {
  useDocumentTitle("Iniciar sesión");
  const { status, config, me, refresh, error: sessionError, retry } = useSession();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { resolved } = useTheme();
  const reduced = useReducedMotion();
  const next = safeNext(params.get("next"));
  const buttonRef = useRef<HTMLDivElement>(null);
  const emailRef = useRef<HTMLInputElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const [gsiState, setGsiState] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [gsiError, setGsiError] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  // `fix`: a corrected address the user can accept with one click (P2).
  const [error, setError] = useState<{ source: "google" | "dev"; message: string; fix?: string } | null>(null);
  const [shake, setShake] = useState(false);
  // How this browser signed in last time (per-viewer convenience; see lib/lastLogin).
  const [last, setLast] = useState<LastLogin | null>(readLastLogin);
  const [devEmail, setDevEmail] = useState(() => (last?.method === "dev" && last.email) || "");
  const [devName, setDevName] = useState("");
  const [showName, setShowName] = useState(false);
  const [devOpen, setDevOpen] = useState(false);
  const uid = useId();

  const domains = (config?.allowedDomains ?? []).map((d) => d.toLowerCase());
  const clientId = config?.googleClientId ?? "";
  const hasGoogle = !!clientId;
  const hasDev = !!config?.devLogin;
  const hasMagic = !!config?.magicLink;
  // Dev form is the primary method only when Google isn't configured.
  const devPrimary = hasDev && !hasGoogle;
  const devVisible = hasDev && (devPrimary || devOpen);
  const busy = phase !== "idle";


  /** Success: check on the button, then the page fades into the app. */
  const finishLogin = async (method: LoginMethod) => {
    const fresh = await refresh();
    if (!fresh) throw new Error("No pudimos abrir tu sesión. Inténtalo de nuevo.");
    rememberLogin({ method, email: fresh.user.email });
    setPhase("success");
    await wait(reduced ? 120 : 240);
    setPhase("leaving");
    await wait(reduced ? 160 : 380);
    markJustLoggedIn();
    navigate(next, { replace: true });
  };

  const fail = (source: "google" | "dev", err: unknown) => {
    setPhase("idle");
    setError({ source, message: humanLoginError(err, domains[0]) });
    setShake(true);
  };

  // Keep the latest callback without re-initializing GIS.
  const onCredential = useRef<(c: string) => void>(() => undefined);
  onCredential.current = async (credential: string) => {
    setPhase("busy");
    setError(null);
    try {
      await api.loginGoogle(credential);
      await finishLogin("google");
    } catch (err) {
      fail("google", err);
    }
  };

  useEffect(() => {
    if (!clientId || me) return;
    let cancelled = false;
    setGsiState("loading");
    loadGsi().then(
      () => {
        if (cancelled || !window.google || !buttonRef.current) return;
        const gid = window.google.accounts.id;
        gid.initialize({
          client_id: clientId,
          callback: (resp) => onCredential.current(resp.credential),
          hd: domains.length === 1 ? domains[0] : undefined,
          itp_support: true,
        });
        buttonRef.current.replaceChildren();
        gid.renderButton(buttonRef.current, {
          type: "standard",
          theme: resolved === "dark" ? "filled_black" : "outline",
          size: "large",
          text: "continue_with",
          shape: "pill",
          logo_alignment: "left",
          locale: "es-419",
          width: Math.min(340, buttonRef.current.clientWidth || 340),
        });
        setGsiState("ready");
      },
      (err: unknown) => {
        if (cancelled) return;
        setGsiState("error");
        setGsiError(errorMessage(err));
      },
    );
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clientId, resolved, me]);

  useEffect(() => {
    if (showName) nameRef.current?.focus();
  }, [showName]);

  if (status === "loading") return <Splash />;
  // Already signed in (and not in the middle of our own exit animation).
  if (me && phase === "idle") return <Navigate to={next} replace />;

  const suggestion = suggestEmail(devEmail, domains);
  const ghost = suggestion && suggestion.toLowerCase().startsWith(devEmail.toLowerCase()) ? suggestion.slice(devEmail.length) : "";
  const eState = emailState(devEmail, domains);
  const devError = error?.source === "dev" ? error.message : null;
  const devFix = error?.source === "dev" ? error.fix : undefined;
  // While typing an address from another domain, offer the likely fix right away.
  const liveFix = !devError && eState === "foreign" ? correctEmail(devEmail, domains) : null;
  const applyFix = (fix: string) => {
    setDevEmail(fix);
    setError(null);
    requestAnimationFrame(() => {
      const el = emailRef.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(fix.length, fix.length);
    });
  };

  const acceptSuggestion = () => {
    if (!suggestion) return false;
    setDevEmail(suggestion);
    setError(null);
    return true;
  };

  const onEmailKey = (e: KeyboardEvent<HTMLInputElement>) => {
    const el = e.currentTarget;
    const atEnd = el.selectionStart === el.value.length && el.selectionEnd === el.value.length;
    if (ghost && atEnd && (e.key === "Tab" || e.key === "ArrowRight") && !e.shiftKey) {
      if (acceptSuggestion()) e.preventDefault();
    }
  };

  const onDevLogin = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    // `famos` is enough: complete the only allowed domain.
    let email = devEmail.trim();
    if (email && !email.includes("@") && domains.length) email = `${email}@${domains[0]}`;
    // `famos@pat` → accept the completion the field was already offering.
    const offered = suggestEmail(email, domains);
    if (offered && emailState(email, domains) === "partial") email = offered;
    const st = emailState(email, domains);
    if (st === "empty") {
      setError({ source: "dev", message: domains[0] ? `Escribe tu correo @${domains[0]}.` : "Escribe tu correo." });
      setShake(true);
      emailRef.current?.focus();
      return;
    }
    if (st === "malformed" || st === "partial") {
      setError({ source: "dev", message: `Ese correo está incompleto. Escríbelo así: nombre@${domains[0] ?? "empresa.com"}.` });
      setShake(true);
      emailRef.current?.focus();
      return;
    }
    if (st === "foreign") {
      setError({ source: "dev", message: `Solo cuentas @${domains.join(", @")}.`, fix: correctEmail(email, domains) ?? undefined });
      setShake(true);
      emailRef.current?.focus();
      return;
    }
    if (email !== devEmail) setDevEmail(email);
    setPhase("busy");
    setError(null);
    try {
      await api.devLogin(email, devName.trim() || undefined);
      await finishLogin("dev");
    } catch (err) {
      fail("dev", err);
      emailRef.current?.focus();
    }
  };

  const hint = (() => {
    const d = domains[0];
    switch (eState) {
      case "ok":
        return { tone: "ok", text: d ? "Correo de Pattern. Todo listo." : "Correo válido." };
      case "partial":
        return ghost
          ? { tone: "neutral", text: `Pulsa Tab para completar ${suggestion}` }
          : { tone: "neutral", text: d ? `Usa tu correo @${d}.` : "Escribe tu correo completo." };
      case "foreign":
        return { tone: "warn", text: `Solo se aceptan cuentas @${domains.join(", @")}.` };
      case "malformed":
        return { tone: "warn", text: "Al correo le falta algo antes de la @." };
      default:
        return { tone: "neutral", text: d ? `Usa tu correo @${d}. No pedimos contraseña.` : "No pedimos contraseña." };
    }
  })();

  const lead = hasGoogle
    ? `Entra con tu cuenta de Google${domains[0] ? ` @${domains[0]}` : " del trabajo"} para ver los errores de tus proyectos.`
    : hasDev
      ? "Estás en un servidor de desarrollo: entra solo con tu correo, sin contraseña ni Google."
      : hasMagic
        ? "Entra con el SSO de tu organización o pide un enlace a tu correo. Sin contraseñas."
        : "Entra con el SSO de tu organización.";

  const domainHint =
    domains.length === 0
      ? null
      : domains.length === 1
        ? `Solo cuentas @${domains[0]}.`
        : `Solo cuentas de ${domains.map((d) => `@${d}`).join(", ")}.`;

  const hintId = `${uid}-email-hint`;
  const errId = `${uid}-email-error`;

  const devForm = devVisible && (
    <form className={`dev-login${devPrimary ? " is-primary" : ""}`} onSubmit={onDevLogin} noValidate>
      {!devPrimary && (
        <div className="dev-login-title">
          <Icon name="terminal" size={15} />
          <span>Acceso de desarrollo</span>
        </div>
      )}
      <div className={`field login-field${shake && devError ? " is-shaking" : ""}`} onAnimationEnd={() => setShake(false)}>
        <label className="field-label" htmlFor="dev-email">
          Correo
        </label>
        <div className={`email-wrap is-${eState}${devError ? " has-error" : ""}`}>
          <Input
            ref={emailRef}
            id="dev-email"
            className={cn(
              "h-11 pr-10 text-[15px] focus-visible:border-[var(--accent)] focus-visible:ring-[3px] focus-visible:ring-[color-mix(in_srgb,var(--accent)_22%,transparent)] focus-visible:shadow-[0_0_24px_-6px_rgba(92,242,176,0.55)]",
              devError && "border-destructive ring-[3px] ring-destructive/20 focus-visible:border-destructive focus-visible:ring-destructive/20 focus-visible:shadow-none",
            )}
            type="text"
            inputMode="email"
            autoComplete="email"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            autoFocus={devPrimary}
            placeholder={domains[0] ? `nombre@${domains[0]}` : "nombre@empresa.com"}
            value={devEmail}
            aria-invalid={devError ? true : undefined}
            aria-describedby={devError ? `${errId} ${hintId}` : hintId}
            onChange={(e) => {
              setDevEmail(e.target.value);
              if (error) setError(null);
            }}
            onKeyDown={onEmailKey}
            readOnly={busy}
          />
          {ghost && (
            <span className="email-ghost" aria-hidden="true">
              <span className="email-ghost-typed">{devEmail}</span>
              <span className="email-ghost-rest">{ghost}</span>
            </span>
          )}
          <span className="email-state" aria-hidden="true">
            {eState === "ok" && <Icon name="check" size={16} />}
          </span>
        </div>
        {/* P2: one reserved slot for hint / error, so the card never jumps when a message appears. */}
        <div className="login-msg">
          {devError ? (
            <p id={errId} className="field-error" role="alert">
              <Icon name="alert" size={14} />
              <span>
                {devError}{" "}
                {devFix && (
                  <button type="button" className="email-fix" onClick={() => applyFix(devFix)}>
                    ¿Quisiste decir <strong>{devFix}</strong>?
                  </button>
                )}
              </span>
            </p>
          ) : null}
          <p id={hintId} className={`field-hint email-hint is-${hint.tone}`} aria-live="polite" hidden={!!devError}>
            {hint.text}
            {ghost && (
              <button type="button" className="email-accept" onClick={() => acceptSuggestion() && emailRef.current?.focus()} tabIndex={-1}>
                <kbd>Tab</kbd>
              </button>
            )}
            {liveFix && (
              <button type="button" className="email-fix" onClick={() => applyFix(liveFix)}>
                Usar <strong>{liveFix}</strong>
              </button>
            )}
          </p>
        </div>
      </div>

      <div className={`reveal${showName ? " is-open" : ""}`}>
        <div className="reveal-inner">
          <div className="field">
            <label className="field-label" htmlFor="dev-name">
              Tu nombre
            </label>
            <Input
              ref={nameRef}
              id="dev-name"
              autoComplete="name"
              value={devName}
              onChange={(e) => setDevName(e.target.value)}
              readOnly={busy}
              tabIndex={showName ? undefined : -1}
            />
            <p className="field-hint">Así te verá tu equipo al asignarte issues.</p>
          </div>
        </div>
      </div>
      {!showName && (
        <button type="button" className="link-btn login-name-toggle" onClick={() => setShowName(true)} disabled={busy}>
          ¿Primera vez? Añade tu nombre
        </button>
      )}

      <Button
        type="submit"
        size="lg"
        className={cn(
          "login-submit h-11 w-full text-[15px]",
          `is-${phase}`,
          (phase === "success" || phase === "leaving") &&
            "bg-[var(--beam-light)] text-[#07090d] shadow-[0_0_0_4px_rgba(92,242,176,0.25),0_0_32px_-4px_rgba(92,242,176,0.8)] hover:bg-[var(--beam-light)]",
        )}
        aria-disabled={busy || undefined}
      >
        <span className="login-submit-label" key={phase}>
          {phase === "idle" && (
            <>
              Entrar <Icon name="arrowRight" size={16} />
            </>
          )}
          {phase === "busy" && (
            <>
              <Spinner size={15} /> Entrando…
            </>
          )}
          {(phase === "success" || phase === "leaving") && (
            <>
              <Icon name="check" size={17} className="draw-check" /> Listo
            </>
          )}
        </span>
      </Button>
    </form>
  );

  return (
    <div
      ref={rootRef}
      className={`login${phase === "leaving" ? " is-leaving" : ""}`}
    >
      <LoginStage />
      <section className="login-panel" aria-label="Inicio de sesión">
        <div className="login-card">
          <header className="login-head">
            {devPrimary && (
              <span className="login-eyebrow">
                <Icon name="terminal" size={13} /> Modo desarrollo
              </span>
            )}
            <h2 className="login-heading">Inicia sesión</h2>
            <p className="login-lead">{lead}</p>
            {last?.email && (
              <p className="login-last">
                <Icon name="history" size={14} />
                <span>
                  La última vez entraste con {METHOD_LABEL[last.method]} como <strong>{last.email}</strong>.
                </span>
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    forgetLogin();
                    setLast(null);
                    setDevEmail("");
                  }}
                >
                  ¿No eres tú?
                </button>
              </p>
            )}
          </header>

          {status === "error" && (
            <ErrorState title="No pudimos conectar con el servidor" message={sessionError ?? ""} onRetry={retry} />
          )}

          {hasGoogle ? (
            <div className="google-slot">
              <div ref={buttonRef} className="google-btn" />
              {gsiState === "loading" && (
                <div className="google-loading">
                  <Spinner size={16} /> Cargando Google…
                </div>
              )}
              {gsiState === "error" && <p className="form-error">{gsiError}</p>}
              {error?.source === "google" && (
                <p className={`field-error${shake ? " is-shaking" : ""}`} role="alert" onAnimationEnd={() => setShake(false)}>
                  <Icon name="alert" size={14} /> {error.message}
                </p>
              )}
              {phase !== "idle" && !devVisible && (
                <p className="login-busy" role="status">
                  {phase === "busy" ? <Spinner size={14} /> : <Icon name="check" size={14} className="draw-check" />}
                  {phase === "busy" ? "Verificando tu cuenta…" : "Listo. Abriendo Warden…"}
                </p>
              )}
              {domainHint && (
                <p className="login-domain">
                  <Icon name="shield" size={14} /> {domainHint}
                </p>
              )}
            </div>
          ) : (
            status === "ready" &&
            !hasDev &&
            !hasMagic && (
              <div className="callout">
                El inicio de sesión con Google no está configurado. Define <code>GOOGLE_CLIENT_ID</code> en el servidor.
              </div>
            )
          )}

          {hasDev && !devPrimary && !devOpen && (
            <Button type="button" variant="ghost" size="sm" className="login-dev-toggle" onClick={() => setDevOpen(true)}>
              <Icon name="terminal" size={14} /> Entrar sin Google (desarrollo)
            </Button>
          )}
          {devForm}

          <SsoLogin next={next} lastOrg={last?.method === "sso" ? last.org : undefined} />
          <MagicLinkLogin lastEmail={last?.method === "magic" ? last.email : undefined} />

          <p className="sr-only" role="status" aria-live="polite">
            {phase === "busy" ? "Verificando tu cuenta" : phase === "success" || phase === "leaving" ? "Sesión iniciada. Abriendo Warden." : ""}
          </p>
        </div>
        <p className="login-foot muted small">
          Warden es una herramienta interna de{" "}
          <a className="link" href="https://pattern.pe" target="_blank" rel="noreferrer">
            Pattern
          </a>
          .
        </p>
      </section>
      {phase === "leaving" && <div className="login-sweep" aria-hidden="true" />}
    </div>
  );
}
