// How this browser signed in last time, so the login page can offer it first ("Última vez: …").
// Per-viewer convenience only: it lives in this browser, may be missing (private window, blocked storage) and
// the page works the same without it. Holds no secret: a method, and the address or organization typed.

export type LoginMethod = "google" | "dev" | "sso" | "magic";

export interface LastLogin {
  method: LoginMethod;
  email?: string;
  /** Organization slug, for SSO. */
  org?: string;
  at: number;
}

const KEY = "warden:last-login";
const MAX_AGE_MS = 180 * 24 * 3600 * 1000;

export function readLastLogin(): LastLogin | null {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return null;
    const value = JSON.parse(raw) as LastLogin;
    if (!value || !["google", "dev", "sso", "magic"].includes(value.method)) return null;
    if (typeof value.at !== "number" || Date.now() - value.at > MAX_AGE_MS) return null;
    return value;
  } catch {
    return null;
  }
}

export function rememberLogin(value: Omit<LastLogin, "at">) {
  try {
    window.localStorage.setItem(KEY, JSON.stringify({ ...value, at: Date.now() }));
  } catch {
    /* storage blocked: nothing to remember */
  }
}

export function forgetLogin() {
  try {
    window.localStorage.removeItem(KEY);
  } catch {
    /* ignore */
  }
}

export const METHOD_LABEL: Record<LoginMethod, string> = {
  google: "Google",
  dev: "tu correo (desarrollo)",
  sso: "SSO",
  magic: "enlace al correo",
};
