/**
 * Navigation model: the sidebar, the fallback breadcrumbs and the default page descriptions all read
 * from here, so a feature's nav entry (features.tsx) is the single place that names and explains a section.
 */
import { orgNav, projectNav, type FeatureNavItem, type NavGroup } from "../features";

export interface NavEntry extends FeatureNavItem {
  /** Exact match only (used for index routes). */
  end?: boolean;
  /** Sub-paths (relative, like `path`) that also light this entry up, e.g. issue detail pages for Issues. */
  alsoActive?: string[];
}

export const GROUP_LABEL: Record<NavGroup, string> = {
  monitor: "Monitoreo",
  infra: "Infraestructura",
  delivery: "Versiones y avisos",
  settings: "Configuración",
};

const GROUP_ORDER: NavGroup[] = ["monitor", "infra", "delivery", "settings"];

const ISSUES: NavEntry = {
  path: "",
  label: "Issues",
  order: 0,
  group: "monitor",
  icon: "bug",
  end: true,
  alsoActive: ["issues"],
  description: "Errores agrupados por causa. Los más recientes y frecuentes van primero.",
};

const PROJECT_SETTINGS: NavEntry = {
  path: "settings",
  label: "Ajustes del proyecto",
  order: 1000,
  group: "settings",
  icon: "settings",
  end: true,
  description: "Nombre, claves (DSN), instalación del SDK, filtros y acceso.",
};

export function projectNavGroups(): { group: NavGroup; label: string; items: NavEntry[] }[] {
  const all: NavEntry[] = [ISSUES, ...projectNav(), PROJECT_SETTINGS];
  return GROUP_ORDER.map((group) => ({
    group,
    label: GROUP_LABEL[group],
    items: all.filter((i) => (i.group ?? "monitor") === group).sort((a, b) => (a.order ?? 500) - (b.order ?? 500)),
  })).filter((g) => g.items.length > 0);
}

export const ORG_HOME: NavEntry = {
  path: "",
  label: "Proyectos",
  icon: "grid",
  end: true,
  description: "Todos los proyectos de la organización y su estado de hoy.",
};

const ORG_SETTINGS: NavEntry = {
  path: "settings",
  label: "Organización",
  icon: "building",
  order: 1000,
  end: true,
  alsoActive: ["teams", "security", "audit", "tokens"],
  description: "Miembros, equipos, seguridad, tokens y registro de auditoría.",
};

export function orgNavItems(): NavEntry[] {
  return [ORG_HOME, ...orgNav(), ORG_SETTINGS];
}

/**
 * The nav entry whose page is exactly `pathname` (e.g. `/acme/web/logs`), or null.
 * `org`/`project` are the current route params.
 */
export function navEntryFor(pathname: string, org: string, project?: string): NavEntry | null {
  const clean = pathname.replace(/\/+$/, "");
  if (project) {
    const base = `/${org}/${project}`;
    for (const g of projectNavGroups()) {
      for (const item of g.items) {
        if (clean === (item.path ? `${base}/${item.path}` : base)) return item;
      }
    }
  }
  for (const item of orgNavItems()) {
    if (clean === (item.path ? `/${org}/${item.path}` : `/${org}`)) return item;
  }
  return null;
}

/** The section (nav entry) that contains `pathname`, matching the longest prefix. */
export function sectionFor(pathname: string, org: string, project?: string): NavEntry | null {
  let best: NavEntry | null = null;
  let bestLen = -1;
  const consider = (item: NavEntry, full: string) => {
    if ((pathname === full || pathname.startsWith(`${full}/`)) && full.length > bestLen) {
      best = item;
      bestLen = full.length;
    }
  };
  if (project) {
    const base = `/${org}/${project}`;
    for (const g of projectNavGroups()) for (const item of g.items) if (item.path) consider(item, `${base}/${item.path}`);
  } else {
    for (const item of orgNavItems()) if (item.path) consider(item, `/${org}/${item.path}`);
  }
  return best;
}
