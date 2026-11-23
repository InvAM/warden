import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { ApiError, api, errorMessage, type AuthConfig, type Me, type OrgSummary, type Project, type ProjectSummary, type Role } from "./api";
import type { AsyncState } from "./lib/hooks";

// ---------------------------------------------------------------- Session

interface SessionCtx {
  status: "loading" | "ready" | "error";
  error: string | null;
  config: AuthConfig | null;
  me: Me | null;
  /** Re-fetches /api/me; returns the fresh value (null when logged out). */
  refresh: () => Promise<Me | null>;
  retry: () => void;
  logout: () => Promise<void>;
}

const Ctx = createContext<SessionCtx | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<SessionCtx["status"]>("loading");
  const [error, setError] = useState<string | null>(null);
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [attempt, setAttempt] = useState(0);

  const refresh = useCallback(async () => {
    try {
      const m = await api.me(true);
      setMe(m);
      return m;
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setMe(null);
        return null;
      }
      throw err;
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    setStatus("loading");
    (async () => {
      try {
        // Also sets the csrftoken cookie needed for every unsafe request.
        const cfg = await api.config();
        if (cancelled) return;
        setConfig(cfg);
        await refresh();
        if (!cancelled) setStatus("ready");
      } catch (err) {
        if (cancelled) return;
        setError(errorMessage(err));
        setStatus("error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [attempt, refresh]);

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      setMe(null);
    }
  }, []);

  const retry = useCallback(() => setAttempt((a) => a + 1), []);

  return <Ctx.Provider value={{ status, error, config, me, refresh, retry, logout }}>{children}</Ctx.Provider>;
}

export function useSession(): SessionCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useSession outside SessionProvider");
  return ctx;
}

/** Same as useSession but asserts a logged-in user (inside RequireAuth). */
export function useMe(): Me {
  const { me } = useSession();
  if (!me) throw new Error("useMe without a session");
  return me;
}

// ---------------------------------------------------------------- Organization

export interface OrgCtxValue {
  org: OrgSummary;
  role: Role;
  projects: AsyncState<ProjectSummary[]>;
}

export const OrgContext = createContext<OrgCtxValue | null>(null);

export function useOrg(): OrgCtxValue {
  const ctx = useContext(OrgContext);
  if (!ctx) throw new Error("useOrg outside OrgLayout");
  return ctx;
}

/**
 * Whether the signed-in user may change anything in this organization. False for read-only roles: viewers and
 * Pattern supervisors (both reach the app as role "viewer"); the API refuses their writes anyway. Use it (or
 * `<RequireWrite>`) to hide every write control.
 */
export function useCanWrite(): boolean {
  const ctx = useContext(OrgContext);
  return !!ctx && ctx.role !== "viewer";
}

// ---------------------------------------------------------------- Project

export interface ProjectCtxValue {
  project: Project;
  setProject: (p: Project) => void;
  reload: () => void;
}

export const ProjectContext = createContext<ProjectCtxValue | null>(null);

export function useProject(): ProjectCtxValue {
  const ctx = useContext(ProjectContext);
  if (!ctx) throw new Error("useProject outside ProjectLayout");
  return ctx;
}

/** Project context when inside ProjectLayout, otherwise null (never throws). */
export function useOptionalProject(): ProjectCtxValue | null {
  return useContext(ProjectContext);
}

/**
 * P3: the current project's DSN (first active key), or null when there is no project in context or it has
 * no active key. Use `dsnOrPlaceholder` to drop it into snippets.
 */
export function useProjectDsn(): string | null {
  return useContext(ProjectContext)?.project.dsn ?? null;
}

export const DSN_PLACEHOLDER = "<DSN del proyecto>";
export const dsnOrPlaceholder = (dsn: string | null | undefined) => dsn || DSN_PLACEHOLDER;

/** P3: link to Ajustes del proyecto → Instalación of the current project (null outside a project). */
export function useInstallGuideHref(): string | null {
  const org = useContext(OrgContext)?.org.slug;
  const project = useContext(ProjectContext)?.project.slug;
  return org && project ? `/${org}/${project}/settings#instalacion` : null;
}

const LAST_ORG = "warden-last-org";
export function rememberOrg(slug: string) {
  try {
    localStorage.setItem(LAST_ORG, slug);
  } catch {
    /* ignore */
  }
}
export function lastOrg(): string | null {
  try {
    return localStorage.getItem(LAST_ORG);
  } catch {
    return null;
  }
}
