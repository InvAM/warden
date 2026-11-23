/**
 * S1: ⌘K / Ctrl+K command palette. Jumps to projects, every page of main's navigation (project groups,
 * organization pages such as Servidores, organization settings tabs), issues by short ID (BACKEND-3) and
 * switches the theme. Built on the Radix dialog behind shadcn's `ui/dialog` (focus trap, Esc, focus return).
 */
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { Dialog as DialogPrimitive } from "radix-ui";
import { api, canSeeAdminPages, isAdmin, type IssueSummary } from "../api";
import { useOrg, useSession } from "../session";
import { orgNavItems, projectNavGroups } from "../layout/nav";
import { useTheme } from "../lib/theme";
import { Icon, type IconName } from "./Icon";
import { LevelBadge, PlatformIcon } from "./ui";
import { Dialog } from "./ui/dialog";
import { MOD_LABEL } from "./forms";

interface Command {
  id: string;
  group: string;
  label: string;
  /** Extra words that should match (not shown). */
  keywords?: string;
  hint?: string;
  icon: ReactNode;
  run: () => void;
}

const norm = (s: string) =>
  s
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase();

/**
 * Whole-label prefix > every query word starts a word of the text > (3+ chars) substring.
 * No subsequence matching: "cfg" should not light up half the list. 0 = no match.
 */
function score(text: string, q: string): number {
  if (!q) return 1;
  const t = norm(text);
  if (t.startsWith(q)) return 4;
  const words = t.split(/[\s/·:()«»,.-]+/).filter(Boolean);
  const parts = q.split(/\s+/).filter(Boolean);
  if (parts.every((p) => words.some((w) => w.startsWith(p)))) return 3;
  if (q.length >= 3 && t.includes(q)) return 2;
  return 0;
}

const SHORT_ID = /^[a-z0-9_]+-[0-9a-z]{1,8}$/i;

const ico = (name: IconName) => <Icon name={name} size={16} />;

/** Extra search words for main's nav entries (matched, never shown). */
const KEYWORDS: Record<string, string> = {
  "": "errores lista issues",
  logs: "registros consola lineas",
  server: "servidor cpu memoria disco",
  servers: "servidores maquinas hosts cpu memoria",
  performance: "rendimiento lento transacciones",
  ai: "ia llm tokens modelos",
  replays: "grabaciones sesiones video",
  profiling: "perfiles cpu funciones",
  alerts: "alertas avisos reglas",
  releases: "versiones despliegues",
  crons: "tareas programadas",
  uptime: "disponibilidad caido",
  privacy: "privacidad datos personales",
  settings: "ajustes dsn claves configuracion instalacion",
};

export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { org, role, projects } = useOrg();
  const { me } = useSession();
  const params = useParams();
  const navigate = useNavigate();
  const { setMode, resolved } = useTheme();
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const [found, setFound] = useState<{ q: string; items: (IssueSummary & { projectSlug: string })[]; loading: boolean }>({
    q: "",
    items: [],
    loading: false,
  });
  const uid = useId();
  const base = `/${org.slug}`;
  const list = projects.data ?? [];
  const current = list.find((p) => p.slug === params.project);

  // No Radix trigger (Ctrl+K or the sidebar button opens it): remember where focus was, to hand it back on Esc.
  // Captured while rendering the opening frame, before Radix moves focus into the dialog.
  const restoreFocus = useRef<HTMLElement | null>(null);
  const navigated = useRef(false);
  const wasOpen = useRef(false);
  if (open && !wasOpen.current) {
    navigated.current = false;
    restoreFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  }
  wasOpen.current = open;
  useEffect(() => {
    if (open) {
      setQ("");
      setActive(0);
    }
  }, [open]);

  // Short IDs (BACKEND-3) are looked up across the org's projects.
  const trimmed = q.trim();
  const looksLikeId = SHORT_ID.test(trimmed);
  useEffect(() => {
    if (!open || !looksLikeId || !list.length) return;
    let cancelled = false;
    setFound({ q: trimmed, items: [], loading: true });
    const t = window.setTimeout(async () => {
      const results = await Promise.all(
        list.map((p) =>
          api
            .issues(org.slug, p.slug, { query: trimmed, status: "all", limit: 1 })
            .then((r) =>
              r.results.filter((i) => i.shortId.toLowerCase() === trimmed.toLowerCase()).map((i) => ({ ...i, projectSlug: p.slug })),
            )
            .catch(() => []),
        ),
      );
      if (!cancelled) setFound({ q: trimmed, items: results.flat(), loading: false });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, trimmed, looksLikeId, org.slug, list.length]);

  const go = (to: string) => () => navigate(to);

  const commands = useMemo<Command[]>(() => {
    const out: Command[] = [];
    if (current) {
      const pb = `${base}/${current.slug}`;
      for (const g of projectNavGroups()) {
        for (const item of g.items) {
          out.push({
            id: `p:${item.path}`,
            group: current.name,
            label: item.label,
            keywords: `${g.label} ${KEYWORDS[item.path] ?? ""}`,
            hint: g.label,
            icon: ico(item.icon ?? "layers"),
            run: go(item.path ? `${pb}/${item.path}` : pb),
          });
        }
      }
    }
    for (const p of list) {
      out.push({
        id: `proj:${p.slug}`,
        group: "Proyectos",
        label: p.name,
        keywords: p.slug,
        hint: p.unresolvedCount ? `${p.unresolvedCount} pendientes` : undefined,
        icon: <PlatformIcon platform={p.platform} size={18} />,
        run: go(`${base}/${p.slug}`),
      });
    }
    for (const item of orgNavItems().filter((i) => !i.platformOnly || !!me?.user.platformRole)) {
      out.push({
        id: `o:${item.path}`,
        group: "Organización",
        label: item.path === "" ? "Todos los proyectos" : item.path === "settings" ? "Configuración de la organización" : item.label,
        keywords: `${item.label} ${KEYWORDS[item.path] ?? ""} ${item.path === "settings" ? "miembros invitar roles" : ""}`,
        icon: ico(item.icon ?? "layers"),
        run: go(item.path ? `${base}/${item.path}` : base),
      });
    }
    // Every tab of the organization settings is reachable by name (mirrors OrgSettingsNav).
    const sb = `${base}/settings`;
    const tabs: { to: string; label: string; icon: IconName; keywords: string; admin?: boolean }[] = [
      { to: `${sb}#miembros`, label: "Miembros e invitaciones", icon: "users", keywords: "invitar personas roles" },
      { to: `${sb}/teams`, label: "Equipos", icon: "building", keywords: "teams grupos" },
      { to: `${sb}/security`, label: "Seguridad", icon: "shield", keywords: "saml sso", admin: true },
      { to: `${sb}/audit`, label: "Auditoría", icon: "history", keywords: "registro log historial", admin: true },
      { to: `${sb}/tokens`, label: "Tokens de API", icon: "key", keywords: "api token sentry-cli" },
    ];
    const admin = canSeeAdminPages(role, org.platform);
    for (const t of tabs) {
      if (t.admin && !admin) continue;
      out.push({ id: `o:${t.to}`, group: "Organización", label: t.label, keywords: t.keywords, icon: ico(t.icon), run: go(t.to) });
    }
    if (isAdmin(role)) {
      out.push({ id: "o:new", group: "Organización", label: "Nuevo proyecto", keywords: "crear", icon: ico("plus"), run: go(`${base}/projects/new`) });
    }
    if (me && me.organizations.length > 1) {
      for (const o of me.organizations) {
        if (o.slug === org.slug) continue;
        out.push({ id: `org:${o.slug}`, group: "Cambiar de organización", label: o.name, keywords: o.slug, icon: ico("building"), run: go(`/${o.slug}`) });
      }
    }
    out.push({
      id: "t:toggle",
      group: "Preferencias",
      label: resolved === "dark" ? "Cambiar a tema claro" : "Cambiar a tema oscuro",
      keywords: "tema modo oscuro claro dark light",
      icon: ico(resolved === "dark" ? "sun" : "moon"),
      run: () => setMode(resolved === "dark" ? "light" : "dark"),
    });
    out.push({ id: "t:system", group: "Preferencias", label: "Usar el tema del sistema", keywords: "tema automatico", icon: ico("monitor"), run: () => setMode("system") });
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [current?.slug, list, base, role, resolved, me]);

  const nq = norm(trimmed);
  const visible = useMemo(() => {
    const issueCmds: Command[] =
      looksLikeId && found.q === trimmed
        ? found.items.map((i) => ({
            id: `i:${i.projectSlug}:${i.id}`,
            group: "Issue",
            label: `${i.shortId} · ${i.metadata?.type ?? i.title}`,
            hint: i.metadata?.value ?? undefined,
            icon: <LevelBadge level={i.level} />,
            run: go(`${base}/${i.projectSlug}/issues/${i.id}`),
          }))
        : [];
    const scored = commands
      .map((c) => ({ c, s: Math.max(score(c.label, nq), c.keywords ? score(c.keywords, nq) * 0.9 : 0) }))
      .filter((x) => x.s > 0);
    if (nq) scored.sort((a, b) => b.s - a.s);
    const rest = scored.map((x) => x.c);
    const searchCmd: Command[] =
      trimmed && current && !looksLikeId
        ? [
            {
              id: "search",
              group: "Buscar",
              label: `Buscar «${trimmed}» en los issues de ${current.name}`,
              icon: ico("search"),
              run: go(`${base}/${current.slug}?query=${encodeURIComponent(trimmed)}`),
            },
          ]
        : [];
    return [...issueCmds, ...rest, ...searchCmd];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [commands, nq, trimmed, looksLikeId, found, current?.slug]);

  useEffect(() => setActive(0), [nq, found.items.length]);

  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-idx="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const runAt = (i: number) => {
    const c = visible[i];
    if (!c) return;
    navigated.current = true;
    onClose();
    c.run();
  };

  const onKey = (e: KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => (visible.length ? (a + 1) % visible.length : 0));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => (visible.length ? (a - 1 + visible.length) % visible.length : 0));
    } else if (e.key === "Home" && !q) {
      e.preventDefault();
      setActive(0);
    } else if (e.key === "End" && !q) {
      e.preventDefault();
      setActive(Math.max(0, visible.length - 1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      runAt(active);
    }
  };

  let lastGroup = "";
  const optId = (i: number) => `${uid}-opt-${i}`;

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="cmdk-overlay fixed inset-0 z-50" />
        <DialogPrimitive.Content
          className="cmdk fixed left-1/2 top-[12vh] z-50 w-[min(620px,calc(100vw-32px))] -translate-x-1/2 outline-none"
          aria-describedby={undefined}
          onOpenAutoFocus={(e) => {
            e.preventDefault();
            inputRef.current?.focus();
          }}
          onCloseAutoFocus={(e) => {
            e.preventDefault();
            // After a jump the new page owns focus (skip link / main); after Esc, go back to where you were.
            const back = restoreFocus.current;
            if (!navigated.current && back?.isConnected) back.focus({ preventScroll: true });
          }}
        >
          <DialogPrimitive.Title className="sr-only">Ir a…</DialogPrimitive.Title>
          <div className="cmdk-panel">
            <div className="cmdk-search">
              <Icon name="search" size={18} />
              <input
                ref={inputRef}
                className="cmdk-input"
                role="combobox"
                aria-expanded="true"
                aria-controls={`${uid}-list`}
                aria-activedescendant={visible[active] ? optId(active) : undefined}
                aria-autocomplete="list"
                aria-label="Busca un proyecto, una página o un issue (p. ej. BACKEND-3)"
                placeholder="Proyecto, página o ID de issue (BACKEND-3)…"
                autoComplete="off"
                spellCheck={false}
                value={q}
                onChange={(e) => setQ(e.target.value)}
                onKeyDown={onKey}
              />
              <kbd>Esc</kbd>
            </div>
            <div className="cmdk-list" role="listbox" id={`${uid}-list`} ref={listRef} aria-label="Resultados">
              {looksLikeId && found.loading && <div className="cmdk-status">Buscando {trimmed}…</div>}
              {looksLikeId && !found.loading && found.q === trimmed && !found.items.length && (
                <div className="cmdk-status">
                  No encontramos el issue {trimmed.toUpperCase()} en {org.name}.
                </div>
              )}
              {visible.length === 0 && !looksLikeId && <div className="cmdk-status">Nada coincide con «{trimmed}».</div>}
              {visible.map((c, i) => {
                const header = c.group !== lastGroup ? c.group : null;
                lastGroup = c.group;
                return (
                  <div key={c.id} role="presentation">
                    {header && (
                      <div className="cmdk-group" role="presentation">
                        {header}
                      </div>
                    )}
                    <div
                      id={optId(i)}
                      data-idx={i}
                      role="option"
                      aria-selected={i === active}
                      className={`cmdk-item${i === active ? " is-active" : ""}`}
                      onMouseMove={() => i !== active && setActive(i)}
                      onClick={() => runAt(i)}
                    >
                      <span className="cmdk-icon">{c.icon}</span>
                      <span className="cmdk-label">{c.label}</span>
                      {c.hint && <span className="cmdk-hint">{c.hint}</span>}
                      {i === active && <Icon name="cornerDownLeft" size={14} className="cmdk-enter" />}
                    </div>
                  </div>
                );
              })}
            </div>
            <div className="cmdk-foot" aria-hidden="true">
              <span>
                <kbd>↑</kbd>
                <kbd>↓</kbd> moverse
              </span>
              <span>
                <kbd>Enter</kbd> abrir
              </span>
              <span>
                <kbd>{MOD_LABEL}</kbd>
                <kbd>K</kbd> abrir o cerrar
              </span>
            </div>
          </div>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </Dialog>
  );
}
