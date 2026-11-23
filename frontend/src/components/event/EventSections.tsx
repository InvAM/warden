import { useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import type { Breadcrumb, JsonObject } from "../../api";
import { Icon, type IconName } from "../Icon";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "../ui/collapsible";
import { KVTable, levelKey } from "../ui";
import { clockTime, toDate } from "../../lib/time";
import { isPlainObject, str, stringify, toPairs } from "../../lib/format";
import { Button } from "../ui/button";
import { Input } from "../ui/input";

/**
 * One block of the event body. Collapsible: secondary blocks (contexts, raw data, grouping) start
 * closed so the page leads with what explains the error.
 */
export function Section({
  id,
  title,
  icon,
  actions,
  children,
  defaultOpen = true,
  summary,
}: {
  id: string;
  title: string;
  icon?: IconName;
  actions?: ReactNode;
  children: ReactNode;
  defaultOpen?: boolean;
  /** Short hint shown next to the title while closed (e.g. "4 contextos"). */
  summary?: ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <Collapsible asChild open={open} onOpenChange={setOpen}>
      <section className="ev-section" aria-labelledby={`sec-${id}`} data-state={open ? "open" : "closed"} data-toc={title}>
        <div className="ev-section-head">
          <h2 id={`sec-${id}`} className="m-0 min-w-0 flex-1">
            <CollapsibleTrigger className="group -mx-1 flex w-full min-w-0 items-center gap-2 rounded-md px-1 py-0.5 text-left font-[inherit] text-[inherit] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/60">
              <Icon
                name="chevronRight"
                size={15}
                className="shrink-0 text-muted-foreground transition-transform duration-200 group-data-[state=open]:rotate-90"
              />
              {icon && <Icon name={icon} size={16} className="shrink-0" />}
              <span className="truncate">{title}</span>
              {!open && summary && <span className="ml-1 truncate text-[13px] font-normal text-muted-foreground">{summary}</span>}
            </CollapsibleTrigger>
          </h2>
          {actions && open && <div className="ev-section-actions">{actions}</div>}
        </div>
        <CollapsibleContent className="min-w-0">{children}</CollapsibleContent>
      </section>
    </Collapsible>
  );
}

// ---------------------------------------------------------------- Breadcrumbs

function crumbIcon(c: Breadcrumb): IconName {
  const t = `${c.type ?? ""} ${c.category ?? ""}`.toLowerCase();
  if (t.includes("navigation")) return "navigation";
  if (t.includes("http") || t.includes("fetch") || t.includes("xhr")) return "globe";
  if (t.includes("ui.") || t.includes("click") || t.includes("user")) return "mousePointer";
  if (t.includes("console") || t.includes("log")) return "terminal";
  if (t.includes("query") || t.includes("db") || t.includes("sql")) return "database";
  if (t.includes("error") || t.includes("exception")) return "alert";
  return "message";
}

function crumbSummary(c: Breadcrumb): { text: string; data: [string, string][] } {
  const data = c.data ?? {};
  let text = c.message ?? "";
  if (!text && (c.type === "http" || c.category === "fetch" || c.category === "xhr")) {
    const method = str(data, "method") ?? "";
    const url = str(data, "url") ?? "";
    const code = str(data, "status_code");
    text = `${method} ${url}${code ? ` [${code}]` : ""}`.trim();
  } else if (!text && c.category === "navigation") {
    text = `${str(data, "from") ?? "?"} → ${str(data, "to") ?? "?"}`;
  }
  const shown = toPairs(data).filter(([k]) => !(text && ["method", "url", "status_code", "from", "to"].includes(k)));
  return { text, data: shown };
}

export function Breadcrumbs({ crumbs }: { crumbs: Breadcrumb[] }) {
  const [showAll, setShowAll] = useState(false);
  const [filter, setFilter] = useState("");
  const newestFirst = useMemo(() => [...crumbs].reverse(), [crumbs]);
  const filtered = useMemo(() => {
    const q = filter.trim().toLowerCase();
    if (!q) return newestFirst;
    return newestFirst.filter((c) => JSON.stringify(c).toLowerCase().includes(q));
  }, [newestFirst, filter]);
  const visible = showAll || filter ? filtered : filtered.slice(0, 12);
  const first = toDate(crumbs[0]?.timestamp ?? null);

  return (
    <Section
      id="breadcrumbs"
      title="Breadcrumbs"
      icon="navigation"
      actions={
        <div className="search-box search-box-sm">
          <Icon name="search" size={14} />
          <label className="sr-only" htmlFor="crumb-filter">
            Filtrar breadcrumbs
          </label>
          <Input id="crumb-filter" className="h-7 text-[13px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0" placeholder="Filtrar" value={filter} onChange={(e) => setFilter(e.target.value)} />
        </div>
      }
    >
      <p className="muted small section-note">Lo que pasó antes del error, del más reciente al más antiguo.</p>
      {visible.length === 0 ? (
        <p className="muted small">Ningún breadcrumb coincide.</p>
      ) : (
        <div className="table-scroll">
          <table className="crumbs-table">
            <thead>
              <tr>
                <th scope="col">Tipo</th>
                <th scope="col">Descripción</th>
                <th scope="col">Nivel</th>
                <th scope="col" className="align-end">
                  Hora
                </th>
              </tr>
            </thead>
            <tbody>
              {visible.map((c, i) => {
                const { text, data } = crumbSummary(c);
                const d = toDate(c.timestamp ?? null);
                const offset = d && first ? (d.getTime() - first.getTime()) / 1000 : null;
                const lk = levelKey(c.level === "log" ? "info" : c.level);
                return (
                  <tr key={i} className={`crumb crumb-${lk}`}>
                    <td className="crumb-type">
                      <span className="crumb-type-inner">
                        <span className="crumb-dot" aria-hidden="true">
                          <Icon name={crumbIcon(c)} size={13} />
                        </span>
                        <span>{c.category || c.type || "default"}</span>
                      </span>
                    </td>
                    <td className="crumb-desc">
                      {text && <div className="crumb-msg">{text}</div>}
                      {data.length > 0 && (
                        <dl className="crumb-data">
                          {data.map(([k, v]) => (
                            <div key={k}>
                              <dt>{k}</dt>
                              <dd>{v}</dd>
                            </div>
                          ))}
                        </dl>
                      )}
                    </td>
                    <td>
                      <span className={`level-text level-${lk}`}>{c.level || "info"}</span>
                    </td>
                    <td className="crumb-time align-end" title={d ? d.toISOString() : undefined}>
                      {clockTime(c.timestamp ?? null)}
                      {offset !== null && offset > 0 && <span className="muted"> +{offset.toFixed(1)} s</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {!filter && filtered.length > 12 && (
        <Button type="button" variant="ghost" size="sm" onClick={() => setShowAll((v) => !v)}>
          {showAll ? "Mostrar menos" : `Mostrar los ${filtered.length} breadcrumbs`}
        </Button>
      )}
    </Section>
  );
}

// ---------------------------------------------------------------- Request

export function RequestSection({ request }: { request: JsonObject }) {
  const method = str(request, "method")?.toUpperCase();
  const url = str(request, "url");
  const blocks: { title: string; value: unknown }[] = [
    { title: "Parámetros de consulta", value: request.query_string ?? request.queryString },
    { title: "Cuerpo", value: request.data },
    { title: "Headers", value: request.headers },
    { title: "Cookies", value: request.cookies },
    { title: "Entorno", value: request.env },
  ];
  return (
    <Section id="request" title="Request" icon="globe">
      {(method || url) && (
        <div className="request-line">
          {method && <span className="method">{method}</span>}
          {url && <code className="request-url">{url}</code>}
        </div>
      )}
      {blocks.map(({ title, value }) => {
        if (value === null || value === undefined || value === "" || (isPlainObject(value) && !Object.keys(value).length)) return null;
        const isBody = title === "Cuerpo";
        return (
          <div key={title} className="sub-block">
            <h3 className="sub-title">{title}</h3>
            {isBody && (isPlainObject(value) || Array.isArray(value)) && !looksLikePairs(value) ? (
              <pre className="json-pre">{stringify(value)}</pre>
            ) : typeof value === "string" && isBody ? (
              <pre className="json-pre">{value}</pre>
            ) : (
              <KVTable rows={toPairs(value)} />
            )}
          </div>
        );
      })}
    </Section>
  );
}

function looksLikePairs(v: unknown): boolean {
  return Array.isArray(v) && v.every((x) => Array.isArray(x) && x.length === 2);
}

// ---------------------------------------------------------------- User

export function UserSection({ user }: { user: JsonObject }) {
  const label = str(user, "email") ?? str(user, "username") ?? str(user, "id") ?? str(user, "ip_address") ?? "Usuario";
  const known: [string, string][] = [
    ["id", "ID"],
    ["email", "Correo"],
    ["username", "Usuario"],
    ["name", "Nombre"],
    ["ip_address", "IP"],
  ];
  const rows: [string, ReactNode][] = [];
  for (const [k, l] of known) {
    const v = str(user, k);
    // The headline already shows this value; do not repeat it as the only row.
    if (v && v !== label) rows.push([l, v]);
  }
  for (const [k, v] of Object.entries(user)) {
    if (known.some(([kk]) => kk === k) || v === null || v === undefined) continue;
    rows.push([k, stringify(v)]);
  }
  return (
    <Section id="user" title="Usuario" icon="user" summary={label}>
      <div className="user-card">
        <span className="user-card-avatar" aria-hidden="true">
          <Icon name="user" size={18} />
        </span>
        <strong>{label}</strong>
      </div>
      {rows.length > 0 && <KVTable rows={rows} />}
    </Section>
  );
}

// ---------------------------------------------------------------- Contexts

const CONTEXT_TITLES: Record<string, { title: string; icon: IconName }> = {
  browser: { title: "Navegador", icon: "globe" },
  os: { title: "Sistema operativo", icon: "monitor" },
  client_os: { title: "Sistema del cliente", icon: "monitor" },
  runtime: { title: "Runtime", icon: "cpu" },
  device: { title: "Dispositivo", icon: "smartphone" },
  app: { title: "Aplicación", icon: "box" },
  gpu: { title: "GPU", icon: "cpu" },
  culture: { title: "Idioma y región", icon: "globe" },
  trace: { title: "Traza", icon: "link" },
  response: { title: "Respuesta", icon: "globe" },
  cloud_resource: { title: "Nube", icon: "layers" },
  state: { title: "Estado", icon: "database" },
};

export function ContextsSection({ contexts, defaultOpen }: { contexts: Record<string, JsonObject>; defaultOpen?: boolean }) {
  const entries = Object.entries(contexts).filter(([, v]) => isPlainObject(v) && Object.keys(v).length);
  if (!entries.length) return null;
  return (
    <Section
      id="contexts"
      title="Contextos"
      icon="layers"
      defaultOpen={defaultOpen}
      summary={entries.map(([key, ctx]) => (CONTEXT_TITLES[key] ?? CONTEXT_TITLES[str(ctx, "type") ?? key])?.title ?? key).join(" · ")}
    >
      <div className="context-cards">
        {entries.map(([key, ctx]) => {
          const type = str(ctx, "type") ?? key;
          const meta = CONTEXT_TITLES[key] ?? CONTEXT_TITLES[type] ?? { title: key, icon: "box" as IconName };
          const name = str(ctx, "name") ?? str(ctx, "model") ?? str(ctx, "app_name");
          const version = str(ctx, "version") ?? str(ctx, "app_version");
          const rows = Object.entries(ctx)
            .filter(([k, v]) => !["type", "name", "version"].includes(k) && v !== null && v !== undefined && v !== "")
            .map(([k, v]): [string, string] => [k, stringify(v)]);
          return (
            <article key={key} className="context-card">
              <header>
                <span className="context-card-icon">
                  <Icon name={meta.icon} size={16} />
                </span>
                <div>
                  <h3>{meta.title}</h3>
                  {(name || version) && (
                    <p className="context-card-name">
                      {name} {version && <span className="muted">{version}</span>}
                    </p>
                  )}
                </div>
              </header>
              {rows.length > 0 && <KVTable rows={rows} />}
            </article>
          );
        })}
      </div>
    </Section>
  );
}

// ---------------------------------------------------------------- Tags

export function TagsSection({ tags, issuesHref, defaultOpen }: { tags: [string, string][]; issuesHref: string; defaultOpen?: boolean }) {
  if (!tags.length) return null;
  const filterable = new Set(["environment", "release", "level"]);
  return (
    <Section id="tags" title="Etiquetas" icon="tag" defaultOpen={defaultOpen} summary={`${tags.length} etiquetas`}>
      <ul className="tag-list">
        {tags.map(([k, v], i) => (
          <li key={`${k}-${i}`} className="tag-chip">
            <span className="tag-chip-key">{k}</span>
            {filterable.has(k) ? (
              <Link className="tag-chip-value" to={`${issuesHref}?status=all&${k}=${encodeURIComponent(v)}`} title={`Ver issues con ${k} = ${v}`}>
                {v}
              </Link>
            ) : (
              <span className="tag-chip-value">{v}</span>
            )}
          </li>
        ))}
      </ul>
    </Section>
  );
}
