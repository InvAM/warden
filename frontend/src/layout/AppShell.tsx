import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from "react";
import { Link, NavLink, useLocation, useNavigate, useNavigationType, useParams } from "react-router-dom";
import { isAdmin } from "../api";
import { useOrg, useSession } from "../session";
import { useTheme, type ThemeMode } from "../lib/theme";
import { LogoMark, Wordmark } from "../components/Logo";
import { Icon, type IconName } from "../components/Icon";
import { Avatar, PlatformIcon, ROLE_LABEL } from "../components/ui";
import { formatCount, initials } from "../lib/format";
import { useToast } from "../components/feedback";
import { cn } from "../lib/cn";
import { Button } from "../components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "../components/ui/sheet";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "../components/ui/tooltip";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "../components/ui/collapsible";
import { ScrollArea } from "../components/ui/scroll-area";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "../components/ui/breadcrumb";
import { orgNavItems, projectNavGroups, sectionFor, type NavEntry } from "./nav";
import { ReadOnlyIndicator } from "../components/RequireWrite";
import { usePublishedCrumbs, type Crumb } from "./crumbs";
import { CommandPalette } from "../components/CommandPalette";
import { IS_MAC, MOD_LABEL } from "../components/forms";
import { clearJustLoggedIn, justLoggedIn, prefersReducedMotion } from "../lib/motion";

export { PageHeader } from "./PageHeader";

const COLLAPSE_KEY = "warden-sidebar-collapsed";
const CLOSED_GROUPS_KEY = "warden-nav-closed";

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(COLLAPSE_KEY) === "1";
  } catch {
    return false;
  }
}

function storeCollapsed(v: boolean) {
  try {
    if (v) localStorage.setItem(COLLAPSE_KEY, "1");
    else localStorage.removeItem(COLLAPSE_KEY);
  } catch {
    /* storage unavailable */
  }
}

function readClosedGroups(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem(CLOSED_GROUPS_KEY) || "[]");
    return Array.isArray(v) ? v : [];
  } catch {
    return [];
  }
}

/** S2: new pages start at the top; back/forward restores where you were. */
function useScrollMemory() {
  const location = useLocation();
  const navType = useNavigationType();
  const positions = useRef(new Map<string, number>());
  const prevKey = useRef(location.key);
  const prevPath = useRef(location.pathname);

  useEffect(() => {
    if ("scrollRestoration" in history) history.scrollRestoration = "manual";
    // Record positions as the user scrolls. Reading scrollY in the layout effect below would be too late:
    // the next page is already in the DOM and the browser has clamped the offset to it.
    const onScroll = () => positions.current.set(prevKey.current, window.scrollY);
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useLayoutEffect(() => {
    const samePath = prevPath.current === location.pathname;
    prevKey.current = location.key;
    prevPath.current = location.pathname;
    if (navType === "POP") {
      const y = positions.current.get(location.key);
      if (y === undefined) return;
      // Content reloads after a back/forward (the page can shrink to a skeleton and grow again), so hold the
      // position for a moment, re-applying it when it drifts. Any input hands control back immediately.
      let raf = 0;
      const start = performance.now();
      const events = ["wheel", "touchstart", "keydown", "pointerdown"] as const;
      const stop = () => {
        cancelAnimationFrame(raf);
        for (const ev of events) window.removeEventListener(ev, stop);
      };
      const hold = () => {
        if (Math.abs(window.scrollY - y) > 2) window.scrollTo(0, y);
        if (performance.now() - start < 1500) raf = requestAnimationFrame(hold);
        else stop();
      };
      for (const ev of events) window.addEventListener(ev, stop, { passive: true });
      hold();
      return stop;
    } else if (!samePath && !location.hash) {
      window.scrollTo(0, 0);
    }
  }, [location.key, location.pathname, location.hash, navType]);
}

/**
 * S2: a route change fades the content in from 8px below (opacity only with reduced motion). Web Animations
 * API with no fill, so nothing is left behind on <main> (a leftover transform would break fixed popovers).
 */
function usePageEnter(ref: RefObject<HTMLElement | null>) {
  const { pathname } = useLocation();
  const first = useRef(true);
  useLayoutEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    const el = ref.current;
    if (!el || typeof el.animate !== "function") return;
    const reduced = prefersReducedMotion();
    el.animate(
      reduced
        ? [{ opacity: 0.4 }, { opacity: 1 }]
        : [
            { opacity: 0, transform: "translateY(8px)" },
            { opacity: 1, transform: "none" },
          ],
      { duration: reduced ? 120 : 220, easing: "cubic-bezier(0.16, 1, 0.3, 1)" },
    );
  }, [pathname, ref]);
}

/**
 * App frame: a dark sidebar (collapsible to an icon rail on desktop, a sheet on phones) and a sticky
 * top bar that carries the breadcrumbs. Pages render below with their own PageHeader.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [palette, setPalette] = useState(false);
  const [entering, setEntering] = useState(justLoggedIn);
  const location = useLocation();
  const mainRef = useRef<HTMLElement>(null);
  useScrollMemory();
  usePageEnter(mainRef);

  // Arriving from the login sweep: the shell rises out of the light once.
  useEffect(() => {
    clearJustLoggedIn();
    if (!entering) return;
    const t = window.setTimeout(() => setEntering(false), 900);
    return () => window.clearTimeout(t);
  }, [entering]);

  // S1: Ctrl/⌘+K anywhere, except inside text fields (editors use it). Inside the palette it closes it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== "k") return;
      const t = e.target instanceof Element ? e.target : null;
      const inText = !!t?.closest("input, textarea, select, [contenteditable=''], [contenteditable='true']");
      if (inText && !t?.closest(".cmdk")) return;
      e.preventDefault();
      setMobileOpen(false);
      setPalette((v) => !v);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const openPalette = () => {
    setMobileOpen(false);
    setPalette(true);
  };

  useEffect(() => setMobileOpen(false), [location.pathname]);

  const toggle = () =>
    setCollapsed((c) => {
      storeCollapsed(!c);
      return !c;
    });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== "b") return;
      const t = e.target as HTMLElement | null;
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      e.preventDefault();
      setCollapsed((c) => {
        storeCollapsed(!c);
        return !c;
      });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <TooltipProvider>
      <div
        className={cn("shell-root min-h-dvh bg-background lg:flex", entering && "is-entering")}
        style={{ "--shell-side": collapsed ? "68px" : "264px" } as CSSProperties}
      >
        <a className="skip-link" href="#main">
          Saltar al contenido
        </a>
        <aside
          aria-label="Navegación principal"
          className={cn(
            "sticky top-0 hidden h-dvh shrink-0 border-r border-sidebar-border bg-sidebar text-sidebar-foreground transition-[width] duration-200 ease-out lg:block",
            collapsed ? "w-[68px]" : "w-[264px]",
          )}
        >
          <SidebarBody collapsed={collapsed} onSearch={openPalette} />
        </aside>

        <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
          <SheetContent side="left" className="bg-sidebar text-sidebar-foreground" closeLabel="Cerrar navegación">
            <SheetTitle className="sr-only">Navegación</SheetTitle>
            <SheetDescription className="sr-only">Proyectos y secciones de Warden</SheetDescription>
            <SidebarBody collapsed={false} onSearch={openPalette} />
          </SheetContent>
        </Sheet>

        <div className="flex min-w-0 flex-1 flex-col">
          <TopBar collapsed={collapsed} onToggle={toggle} onOpenMobile={() => setMobileOpen(true)} onSearch={openPalette} />
          <main id="main" className="shell-main min-w-0 flex-1" tabIndex={-1} ref={mainRef}>
            {children}
          </main>
        </div>
      </div>
      <CommandPalette open={palette} onClose={() => setPalette(false)} />
    </TooltipProvider>
  );
}

// ---------------------------------------------------------------- Top bar

function TopBar({
  collapsed,
  onToggle,
  onOpenMobile,
  onSearch,
}: {
  collapsed: boolean;
  onToggle: () => void;
  onOpenMobile: () => void;
  onSearch: () => void;
}) {
  return (
    <header
      data-topbar
      className="sticky top-0 z-30 flex h-14 shrink-0 items-center gap-2 border-b border-border bg-background/90 px-3 backdrop-blur-md sm:px-5">
      <Button variant="ghost" size="icon-sm" className="lg:hidden" aria-label="Abrir navegación" onClick={onOpenMobile}>
        <Icon name="menu" size={18} />
      </Button>
      <Link to="/" className="mr-1 flex shrink-0 items-center lg:hidden" aria-label="Warden, inicio">
        <LogoMark size={24} />
      </Link>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            variant="ghost"
            size="icon-sm"
            className="hidden lg:inline-flex"
            aria-label={collapsed ? "Expandir menú lateral" : "Contraer menú lateral"}
            aria-pressed={collapsed}
            onClick={onToggle}
          >
            <Icon name="panel" size={18} />
          </Button>
        </TooltipTrigger>
        <TooltipContent side="bottom">
          {collapsed ? "Expandir menú" : "Contraer menú"} <kbd className="ml-1 opacity-70">Ctrl B</kbd>
        </TooltipContent>
      </Tooltip>
      <span className="mx-1 hidden h-5 w-px bg-border lg:block" aria-hidden="true" />
      <TopCrumbs />
      <ReadOnlyIndicator />
      <Button variant="ghost" size="icon-sm" className="ml-auto shrink-0 lg:hidden" aria-label="Ir a… (buscar)" onClick={onSearch}>
        <Icon name="search" size={18} />
      </Button>
    </header>
  );
}

function TopCrumbs() {
  const published = usePublishedCrumbs();
  const fallback = useFallbackCrumbs();
  const crumbs = published ?? fallback;
  if (crumbs.length === 0) return null;
  return (
    <Breadcrumb className="min-w-0 flex-1">
      <BreadcrumbList className="flex-nowrap">
        {crumbs.map((c, i) => (
          <CrumbStep key={i} crumb={c} first={i === 0} last={i === crumbs.length - 1} hideOnMobile={i < crumbs.length - 2} />
        ))}
      </BreadcrumbList>
    </Breadcrumb>
  );
}

/** On phones only the last two steps fit; earlier ones stay reachable from the sidebar. */
function CrumbStep({ crumb, first, last, hideOnMobile }: { crumb: Crumb; first: boolean; last: boolean; hideOnMobile: boolean }) {
  return (
    <>
      {!first && <BreadcrumbSeparator className={cn(hideOnMobile && "hidden sm:inline-flex", !hideOnMobile && "inline-flex")} />}
      <BreadcrumbItem className={cn(hideOnMobile && "hidden sm:inline-flex", last ? "min-w-0" : "max-w-[12rem] shrink-0")}>
        {last || !crumb.to ? (
          <BreadcrumbPage>{crumb.label}</BreadcrumbPage>
        ) : (
          <BreadcrumbLink asChild>
            <Link to={crumb.to}>{crumb.label}</Link>
          </BreadcrumbLink>
        )}
      </BreadcrumbItem>
    </>
  );
}

/** Org › Project › Section, for pages that publish no trail of their own. */
function useFallbackCrumbs(): Crumb[] {
  const { org, projects } = useOrg();
  const params = useParams();
  const location = useLocation();
  const base = `/${org.slug}`;
  const out: Crumb[] = [{ label: org.name, to: base }];
  if (params.project) {
    const project = projects.data?.find((p) => p.slug === params.project);
    out.push({ label: project?.name ?? params.project, to: `${base}/${params.project}` });
  }
  const section = sectionFor(location.pathname, org.slug, params.project);
  if (section) out.push({ label: section.label });
  return out;
}

// ---------------------------------------------------------------- Sidebar

function SidebarBody({ collapsed, onSearch }: { collapsed: boolean; onSearch: () => void }) {
  const { org } = useOrg();
  const { me } = useSession();
  const params = useParams();
  const navRef = useRef<HTMLElement>(null);
  const lamp = useNavLamp(navRef, collapsed);
  const search = (
    <button
      type="button"
      className={cn(
        "side-search flex h-9 w-full items-center gap-2.5 rounded-md border border-sidebar-border text-[13px] text-sidebar-muted transition-colors hover:bg-sidebar-accent hover:text-sidebar-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60",
        collapsed ? "justify-center px-0" : "px-2.5",
      )}
      onClick={onSearch}
      aria-label={collapsed ? "Ir a… (buscar)" : undefined}
      aria-keyshortcuts={IS_MAC ? "Meta+K" : "Control+K"}
    >
      <Icon name="search" size={15} className="shrink-0" />
      {!collapsed && (
        <>
          <span className="min-w-0 flex-1 truncate text-left">Ir a…</span>
          <span className="side-search-keys hidden items-center gap-0.5 lg:inline-flex" aria-hidden="true">
            <kbd>{MOD_LABEL}</kbd>
            <kbd>K</kbd>
          </span>
        </>
      )}
    </button>
  );
  return (
    <div className="flex h-full flex-col">
      <div className={cn("flex h-14 shrink-0 items-center border-b border-sidebar-border", collapsed ? "justify-center px-2" : "px-4")}>
        <Link
          to={`/${org.slug}`}
          className="rounded-md text-sidebar-foreground no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
          aria-label={`Warden, proyectos de ${org.name}`}
        >
          {collapsed ? <LogoMark size={28} /> : <Wordmark />}
        </Link>
      </div>

      <div className={cn("flex shrink-0 flex-col gap-2 pt-3", collapsed ? "px-2" : "px-3")}>
        <OrgSwitcher collapsed={collapsed} />
        <ProjectSwitcher collapsed={collapsed} />
        {collapsed ? (
          <Tooltip>
            <TooltipTrigger asChild>{search}</TooltipTrigger>
            <TooltipContent side="right">
              Ir a… <kbd className="ml-1 opacity-70">{MOD_LABEL} K</kbd>
            </TooltipContent>
          </Tooltip>
        ) : (
          search
        )}
      </div>

      <ScrollArea className="min-h-0 flex-1">
        <nav ref={navRef} aria-label="Secciones" className={cn("relative flex flex-col gap-1 pb-4 pt-3", collapsed ? "px-2" : "px-3")}>
          {lamp && (
            <span
              className={cn("side-lamp", lamp.instant && "is-instant")}
              style={{ transform: `translateY(${lamp.y}px)`, height: lamp.h }}
              aria-hidden="true"
            />
          )}
          {params.project ? <ProjectNav collapsed={collapsed} project={params.project} /> : <ProjectList collapsed={collapsed} />}
          <NavGroupBlock id="org" label="Organización" collapsed={collapsed}>
            {orgNavItems()
              .filter((item) => !item.platformOnly || !!me?.user.platformRole)
              .map((item) => (
              <SideLink
                key={item.path || "index"}
                item={item}
                to={item.path ? `/${org.slug}/${item.path}` : `/${org.slug}`}
                collapsed={collapsed}
              />
            ))}
          </NavGroupBlock>
        </nav>
      </ScrollArea>

      <div className={cn("shrink-0 border-t border-sidebar-border py-2", collapsed ? "px-2" : "px-3")}>
        <UserMenu collapsed={collapsed} />
      </div>
    </div>
  );
}

/**
 * S3: one lamp for the whole sidebar. It slides to the active page instead of jumping, follows groups that
 * open or close (ResizeObserver) and hides when the active page sits inside a closed group.
 */
function useNavLamp(navRef: RefObject<HTMLElement | null>, collapsed: boolean) {
  const { pathname } = useLocation();
  const [lamp, setLamp] = useState<{ y: number; h: number; instant: boolean } | null>(null);
  const seen = useRef(false);
  useLayoutEffect(() => {
    const nav = navRef.current;
    if (!nav) return;
    const measure = () => {
      const mark = nav.querySelector<HTMLElement>("[data-side-active]");
      const link = mark?.parentElement;
      if (!link || link.getClientRects().length === 0 || link.closest("[data-state='closed']")) {
        setLamp(null);
        seen.current = false;
        return;
      }
      const nb = nav.getBoundingClientRect();
      const lb = link.getBoundingClientRect();
      const y = lb.top - nb.top + 8;
      const h = Math.max(0, lb.height - 16);
      setLamp((prev) => (prev && prev.y === y && prev.h === h ? prev : { y, h, instant: !seen.current }));
      seen.current = true;
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(nav);
    return () => ro.disconnect();
  }, [navRef, pathname, collapsed]);
  return lamp;
}

function ProjectNav({ collapsed, project }: { collapsed: boolean; project: string }) {
  const { org } = useOrg();
  const base = `/${org.slug}/${project}`;
  return (
    <>
      {projectNavGroups().map((g) => (
        <NavGroupBlock key={g.group} id={g.group} label={g.label} collapsed={collapsed}>
          {g.items.map((item) => (
            <SideLink key={item.path || "index"} item={item} to={item.path ? `${base}/${item.path}` : base} collapsed={collapsed} />
          ))}
        </NavGroupBlock>
      ))}
    </>
  );
}

/** Org pages: the projects themselves are the most useful shortcuts. */
function ProjectList({ collapsed }: { collapsed: boolean }) {
  const { org, projects } = useOrg();
  const list = projects.data ?? [];
  if (collapsed || (!projects.loading && list.length === 0)) return null;
  return (
    <NavGroupBlock id="projects" label="Proyectos" collapsed={false}>
      {projects.loading && !projects.data && (
        <div className="flex flex-col gap-2 px-2 py-1" aria-hidden="true">
          {[0, 1, 2].map((i) => (
            <span key={i} className="h-7 animate-pulse rounded-md bg-sidebar-accent" />
          ))}
        </div>
      )}
      {list.slice(0, 12).map((p) => (
        <NavLink
          key={p.id}
          to={`/${org.slug}/${p.slug}`}
          className="flex h-9 items-center gap-2.5 rounded-md px-2 text-[13.5px] text-sidebar-muted no-underline transition-colors hover:bg-sidebar-accent hover:text-sidebar-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
        >
          <PlatformIcon platform={p.platform} size={18} />
          <span className="min-w-0 flex-1 truncate">{p.name}</span>
          {p.unresolvedCount > 0 && (
            <span
              className="rounded-full bg-sidebar-active px-1.5 text-[11px] font-medium tabular-nums text-sidebar-foreground"
              aria-label={`${p.unresolvedCount} pendientes`}
            >
              {formatCount(p.unresolvedCount)}
            </span>
          )}
        </NavLink>
      ))}
    </NavGroupBlock>
  );
}

function NavGroupBlock({ id, label, collapsed, children }: { id: string; label: string; collapsed: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(() => !readClosedGroups().includes(id));
  const onOpenChange = (v: boolean) => {
    setOpen(v);
    try {
      const closed = new Set(readClosedGroups());
      if (v) closed.delete(id);
      else closed.add(id);
      localStorage.setItem(CLOSED_GROUPS_KEY, JSON.stringify([...closed]));
    } catch {
      /* storage unavailable */
    }
  };
  if (collapsed) {
    return (
      <div
        className="flex flex-col gap-0.5 border-t border-sidebar-border pt-2 first:border-t-0 first:pt-0"
        role="group"
        aria-label={label}
      >
        {children}
      </div>
    );
  }
  return (
    <Collapsible open={open} onOpenChange={onOpenChange} className="mt-1 first:mt-0">
      <CollapsibleTrigger className="group flex h-8 w-full items-center gap-1 rounded-md px-2 text-[11px] font-semibold tracking-[0.06em] text-sidebar-muted uppercase transition-colors hover:text-sidebar-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60">
        <span className="min-w-0 flex-1 truncate text-left">{label}</span>
        <Icon name="chevronDown" size={14} className="transition-transform duration-200 group-data-[state=closed]:-rotate-90" />
      </CollapsibleTrigger>
      <CollapsibleContent className="overflow-hidden data-[state=closed]:animate-collapsible-up data-[state=open]:animate-collapsible-down">
        <div className="flex flex-col gap-0.5 pb-1">{children}</div>
      </CollapsibleContent>
    </Collapsible>
  );
}

function SideLink({ item, to, collapsed }: { item: NavEntry; to: string; collapsed: boolean }) {
  const icon: IconName = item.icon ?? "layers";
  const { pathname } = useLocation();
  const extra = (item.alsoActive ?? []).some((p) => pathname === `${to}/${p}` || pathname.startsWith(`${to}/${p}/`));
  const link = (
    <NavLink
      to={to}
      end={item.end ?? item.path === ""}
      aria-label={collapsed ? item.label : undefined}
      className={({ isActive: exact }) =>
        cn(
          "relative flex h-9 items-center gap-2.5 rounded-md text-[13.5px] no-underline transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60",
          collapsed ? "justify-center px-0" : "px-2",
          exact || extra
            ? "bg-sidebar-active font-medium text-sidebar-foreground"
            : "text-sidebar-muted hover:bg-sidebar-accent hover:text-sidebar-foreground",
        )
      }
    >
      {({ isActive: exact }) => {
        const isActive = exact || extra;
        return (
          <>
            {isActive && <span className="side-link-mark" data-side-active aria-hidden="true" />}
            <Icon name={icon} size={17} className={cn("shrink-0", isActive && "text-[var(--green)]")} />
            {!collapsed && <span className="min-w-0 flex-1 truncate">{item.label}</span>}
          </>
        );
      }}
    </NavLink>
  );
  if (!collapsed) return link;
  return (
    <Tooltip>
      <TooltipTrigger asChild>{link}</TooltipTrigger>
      <TooltipContent side="right">{item.label}</TooltipContent>
    </Tooltip>
  );
}

// ---------------------------------------------------------------- Switchers

function OrgTile({ name, className }: { name: string; className?: string }) {
  return (
    <span
      className={cn("grid size-7 shrink-0 place-items-center rounded-md bg-[var(--green)] text-[11px] font-semibold text-black", className)}
      aria-hidden="true"
    >
      {initials(name)}
    </span>
  );
}

const switcherBtn =
  "flex w-full min-w-0 items-center gap-2.5 rounded-lg text-left transition-colors hover:bg-sidebar-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60 data-[state=open]:bg-sidebar-accent";

function OrgSwitcher({ collapsed }: { collapsed: boolean }) {
  const { org, role } = useOrg();
  const { me } = useSession();
  const navigate = useNavigate();
  const base = `/${org.slug}`;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          className={cn(switcherBtn, "p-1.5", collapsed && "justify-center")}
          aria-label={`Organización: ${org.name}. Cambiar`}
        >
          <OrgTile name={org.name} />
          {!collapsed && (
            <>
              <span className="flex min-w-0 flex-1 flex-col leading-tight">
                <span className="truncate text-[13.5px] font-semibold text-sidebar-foreground">{org.name}</span>
                <span className="truncate text-[11.5px] text-sidebar-muted">{ROLE_LABEL[role]}</span>
              </span>
              <Icon name="chevronDown" size={15} className="text-sidebar-muted" />
            </>
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side={collapsed ? "right" : "bottom"} className="w-64">
        <DropdownMenuLabel>Organizaciones</DropdownMenuLabel>
        {(me?.organizations ?? []).map((o) => (
          <DropdownMenuCheckboxItem key={o.slug} checked={o.slug === org.slug} onSelect={() => navigate(`/${o.slug}`)}>
            <OrgTile name={o.name} className="size-6 text-[10px]" />
            <span className="flex min-w-0 flex-col leading-tight">
              <span className="truncate">{o.name}</span>
              <span className="text-xs text-muted-foreground">{ROLE_LABEL[o.role]}</span>
            </span>
          </DropdownMenuCheckboxItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => navigate(`${base}/settings`)}>
          <Icon name="settings" /> Configuración de la organización
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => navigate("/?create=1")}>
          <Icon name="plus" /> Crear organización
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function ProjectSwitcher({ collapsed }: { collapsed: boolean }) {
  const { org, role, projects } = useOrg();
  const params = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const base = `/${org.slug}`;
  const current = params.project ? projects.data?.find((p) => p.slug === params.project) : undefined;
  // Switching keeps the section you are in (Logs of A → Logs of B).
  const section = params.project ? sectionFor(location.pathname, org.slug, params.project) : null;
  const target = (slug: string) => (section?.path ? `${base}/${slug}/${section.path}` : `${base}/${slug}`);
  const label = current?.name ?? params.project ?? "Elegir proyecto";

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          className={cn(switcherBtn, "border border-sidebar-border", collapsed ? "justify-center p-1.5" : "px-2 py-1.5")}
          aria-label={params.project ? `Proyecto: ${label}. Cambiar` : "Elegir proyecto"}
        >
          {current ? (
            <PlatformIcon platform={current.platform} size={22} />
          ) : (
            <span className="grid size-[22px] shrink-0 place-items-center text-sidebar-muted">
              <Icon name="folder" size={16} />
            </span>
          )}
          {!collapsed && (
            <>
              <span className="flex min-w-0 flex-1 flex-col leading-tight">
                <span className="text-[10.5px] font-medium tracking-[0.06em] text-sidebar-muted uppercase">Proyecto</span>
                <span className={cn("truncate text-[13.5px]", current ? "font-medium text-sidebar-foreground" : "text-sidebar-muted")}>
                  {label}
                </span>
              </span>
              <Icon name="sort" size={14} className="text-sidebar-muted" />
            </>
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side={collapsed ? "right" : "bottom"} className="w-72">
        <DropdownMenuLabel>Proyectos de {org.name}</DropdownMenuLabel>
        {projects.loading && !projects.data && <div className="px-2 py-1.5 text-sm text-muted-foreground">Cargando…</div>}
        {projects.error && !projects.data && (
          <DropdownMenuItem onSelect={() => projects.reload()}>
            <Icon name="refresh" /> No se pudieron cargar. Reintentar
          </DropdownMenuItem>
        )}
        {projects.data?.length === 0 && <div className="px-2 py-1.5 text-sm text-muted-foreground">Aún no hay proyectos.</div>}
        {projects.data?.map((p) => (
          <DropdownMenuCheckboxItem key={p.id} checked={p.slug === params.project} onSelect={() => navigate(target(p.slug))}>
            <PlatformIcon platform={p.platform} size={20} />
            <span className="min-w-0 flex-1 truncate">{p.name}</span>
            {p.unresolvedCount > 0 && <span className="text-xs tabular-nums text-muted-foreground">{formatCount(p.unresolvedCount)}</span>}
          </DropdownMenuCheckboxItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => navigate(base)}>
          <Icon name="grid" /> Todos los proyectos
        </DropdownMenuItem>
        {isAdmin(role) && (
          <DropdownMenuItem onSelect={() => navigate(`${base}/projects/new`)}>
            <Icon name="plus" /> Nuevo proyecto
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

// ---------------------------------------------------------------- User menu

const THEMES: { mode: ThemeMode; label: string; icon: IconName }[] = [
  { mode: "system", label: "Tema del sistema", icon: "monitor" },
  { mode: "light", label: "Tema claro", icon: "sun" },
  { mode: "dark", label: "Tema oscuro", icon: "moon" },
];

function UserMenu({ collapsed }: { collapsed: boolean }) {
  const { org } = useOrg();
  const { me, logout } = useSession();
  const { mode, setMode } = useTheme();
  const navigate = useNavigate();
  const toast = useToast();
  if (!me) return null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" className={cn(switcherBtn, "p-1.5", collapsed && "justify-center")} aria-label="Menú de usuario">
          <Avatar name={me.user.name} email={me.user.email} picture={me.user.picture} size={30} />
          {!collapsed && (
            <>
              <span className="flex min-w-0 flex-1 flex-col leading-tight">
                <span className="truncate text-[13px] font-medium text-sidebar-foreground">
                  {me.user.name || me.user.email.split("@")[0]}
                </span>
                <span className="truncate text-[11.5px] text-sidebar-muted">{me.user.email}</span>
              </span>
              <Icon name={mode === "dark" ? "moon" : mode === "light" ? "sun" : "monitor"} size={15} className="text-sidebar-muted" />
            </>
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side={collapsed ? "right" : "top"} className="w-64">
        <DropdownMenuLabel className="flex flex-col gap-0.5">
          <span className="text-sm text-foreground">{me.user.name || me.user.email}</span>
          <span className="font-normal">{me.user.email}</span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {THEMES.map((t) => (
          <DropdownMenuCheckboxItem key={t.mode} checked={mode === t.mode} onSelect={() => setMode(t.mode)}>
            <Icon name={t.icon} /> {t.label}
          </DropdownMenuCheckboxItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => navigate(`/${org.slug}/settings/tokens#personal`)}>
          <Icon name="key" /> Tokens de API
        </DropdownMenuItem>
        {me.user.platformRole && (
          <DropdownMenuItem onSelect={() => navigate("/admin")}>
            <Icon name="shieldCheck" /> Administración de la plataforma
          </DropdownMenuItem>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onSelect={async () => {
            try {
              await logout();
              navigate("/login", { replace: true });
            } catch {
              toast.error("No se pudo cerrar la sesión. Intenta otra vez.");
            }
          }}
        >
          <Icon name="logout" /> Cerrar sesión
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
