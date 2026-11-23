import { MobileFold } from "../../components/MobileFold";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { canSeeAdminPages } from "../../api";
import { useOrg } from "../../session";
import { isTypingOrModal } from "../../components/feedback";
import { PageHeader } from "../../layout/AppShell";
import { Avatar, EmptyState, ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { Icon, type IconName } from "../../components/Icon";
import { LoadSwap, staggerStyle } from "../../components/motion";
import { AdminOnlyState } from "./shared";
import { useAsync, useDebounced, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { absoluteTime } from "../../lib/time";
import { accessApi, type AuditEntry } from "./api";
import { OrgSettingsNav } from "./OrgSettingsNav";
import { PatternTag, PlatformNote } from "./platform";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { FilterSelect } from "../../components/FilterSelect";
import { DataCard, DataCardList } from "../../components/DataCard";

const TARGET_LABEL: Record<string, string> = {
  user: "Persona",
  invitation: "Invitación",
  organization: "Organización",
  project: "Proyecto",
  key: "Clave",
  team: "Equipo",
  sso: "",
  scim: "",
};

const AUDIT_GROUPS: Record<string, string> = {
  member: "Miembros",
  team: "Equipos",
  project: "Proyectos",
  key: "Claves",
  sso: "SSO",
  scim: "SCIM",
};

const ROLE_WORD: Record<string, string> = { owner: "propietario", admin: "administrador", member: "developer", viewer: "solo lectura" };

function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "boolean") return value ? "sí" : "no";
  if (typeof value === "string") return ROLE_WORD[value] ?? value;
  if (Array.isArray(value)) return value.map(formatValue).join(", ");
  return JSON.stringify(value);
}

const DATA_LABEL: Record<string, string> = {
  role: "rol",
  via: "vía",
  email: "correo",
  project: "proyecto",
  platform: "plataforma",
  changed: "campos",
  openMembership: "acceso abierto",
  enabled: "activo",
  requireSso: "exigir SSO",
  defaultRole: "rol por defecto",
  publicKeyPrefix: "clave",
  hint: "token",
  invitation: "invitación",
  self: "por sí mismo",
  rotated: "rotado",
  isExternal: "externo",
  provider: "empresa",
  expiresAt: "vence",
  platformManaged: "puesto de Pattern",
  managedByPattern: "aviso de Pattern",
  allowedDomains: "dominios",
  domainDefaultRole: "rol por dominio",
  domain: "dominio",
  method: "método",
  path: "ruta",
  status: "estado",
  shortId: "issue",
  fromRole: "rol anterior",
};
const HIDDEN_KEYS = new Set(["via", "userId", "projectId", "certificates", "idpSsoUrl", "metadataUrl", "slug"]);

function Details({ entry }: { entry: AuditEntry }) {
  const data = entry.data ?? {};
  const parts: string[] = [];
  if ("from" in data || "to" in data) parts.push(`${formatValue(data.from)} → ${formatValue(data.to)}`);
  for (const [k, v] of Object.entries(data)) {
    if (k === "from" || k === "to" || HIDDEN_KEYS.has(k)) continue;
    parts.push(`${DATA_LABEL[k] ?? k}: ${formatValue(v)}`);
  }
  if (!parts.length) return null;
  return <p className="access-details">{parts.join(" · ")}</p>;
}

function Actor({ entry }: { entry: AuditEntry }) {
  if (entry.actor) {
    return (
      <span className="access-actor">
        <Avatar name={entry.actor.name} email={entry.actor.email} picture={entry.actor.picture} size={22} />
        <span className="truncate" title={entry.actor.email}>
          {entry.actor.name}
        </span>
        {entry.actorPlatform && <PatternTag role={entry.actorPlatform} />}
      </span>
    );
  }
  if (entry.actorLabel) return <span className="truncate">{entry.actorLabel}</span>;
  const via = (entry.data?.via as string | undefined) ?? "";
  return (
    <span className="access-actor muted">
      <Icon name={via === "scim" ? "refresh" : "shield"} size={15} />
      {via === "scim" ? "Proveedor de identidad (SCIM)" : via === "sso" ? "Proveedor de identidad (SSO)" : "Sistema"}
    </span>
  );
}

// ---------------------------------------------------------------- A8: timeline

const GROUPS: Record<string, { icon: IconName; tone: string }> = {
  member: { icon: "users", tone: "people" },
  invitation: { icon: "mail", tone: "people" },
  team: { icon: "users", tone: "people" },
  project: { icon: "folder", tone: "project" },
  key: { icon: "key", tone: "key" },
  api_token: { icon: "key", tone: "key" },
  auth_token: { icon: "key", tone: "key" },
  org: { icon: "building", tone: "org" },
  platform: { icon: "shieldCheck", tone: "security" },
  sso: { icon: "shield", tone: "security" },
  scim: { icon: "refresh", tone: "security" },
  privacy: { icon: "eyeOff", tone: "security" },
  alert_rule: { icon: "bell", tone: "org" },
  metric_alert: { icon: "bell", tone: "org" },
  alerts: { icon: "bell", tone: "org" },
  server: { icon: "server", tone: "project" },
};
const DESTRUCTIVE = /\.(delete|remove|cancel|disable|leave|revoke|token_revoke|purge|expired|role_revoke)$/;

function groupOf(action: string) {
  const g = GROUPS[action.split(".")[0]] ?? { icon: "activity" as IconName, tone: "org" };
  return { ...g, danger: DESTRUCTIVE.test(action) };
}

function dayKey(d: Date): string {
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
}

const dayFmt = new Intl.DateTimeFormat("es", { weekday: "long", day: "numeric", month: "long" });
const dayFmtYear = new Intl.DateTimeFormat("es", { day: "numeric", month: "long", year: "numeric" });
const timeFmt = new Intl.DateTimeFormat("es", { hour: "2-digit", minute: "2-digit" });

function dayLabel(iso: string): string {
  const d = new Date(iso);
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (dayKey(d) === dayKey(today)) return "Hoy";
  if (dayKey(d) === dayKey(yesterday)) return "Ayer";
  const label = d.getFullYear() === today.getFullYear() ? dayFmt.format(d) : dayFmtYear.format(d);
  return label.charAt(0).toUpperCase() + label.slice(1);
}

function groupByDay(entries: AuditEntry[]): { key: string; label: string; entries: AuditEntry[] }[] {
  const out: { key: string; label: string; entries: AuditEntry[] }[] = [];
  for (const e of entries) {
    const key = dayKey(new Date(e.createdAt));
    const last = out[out.length - 1];
    if (last && last.key === key) last.entries.push(e);
    else out.push({ key, label: dayLabel(e.createdAt), entries: [e] });
  }
  return out;
}

/** Desktop and tablet: entries grouped by day on a rail, each one a sentence ("Ana cambió el rol de Luis"). */
function AuditTimeline({ entries }: { entries: AuditEntry[] }) {
  let i = 0;
  return (
    <div className="audit-timeline hidden sm:grid">
      {groupByDay(entries).map((day) => (
        <section key={day.key} className="audit-day" aria-label={day.label}>
          <h3 className="audit-day-label">
            <span>{day.label}</span>
            <span className="muted small">
              {day.entries.length} {day.entries.length === 1 ? "cambio" : "cambios"}
            </span>
          </h3>
          <ol className="audit-list">
            {day.entries.map((entry) => {
              const g = groupOf(entry.action);
              return (
                <li
                  key={entry.id}
                  className={`audit-item stagger-item tone-${g.tone}${g.danger ? " is-danger" : ""}`}
                  style={staggerStyle(i++)}
                >
                  <span className="audit-node" aria-hidden="true">
                    <Icon name={g.icon} size={14} />
                  </span>
                  <div className="audit-card">
                    <p className="audit-line">
                      <Actor entry={entry} />
                      <span className="audit-verb">{entry.actionLabel}</span>
                      {entry.targetLabel && (
                        <span className="audit-target">
                          {TARGET_LABEL[entry.targetType ?? ""] && <span className="muted">{TARGET_LABEL[entry.targetType ?? ""]} </span>}
                          <strong>{entry.targetLabel}</strong>
                        </span>
                      )}
                    </p>
                    <Details entry={entry} />
                    <p className="audit-meta">
                      <time dateTime={entry.createdAt} title={absoluteTime(entry.createdAt)}>
                        {timeFmt.format(new Date(entry.createdAt))}
                      </time>
                      <span aria-hidden="true">·</span>
                      <RelTime value={entry.createdAt} />
                      {entry.ip && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span className="mono" title={entry.userAgent ?? undefined}>
                            IP {entry.ip}
                          </span>
                        </>
                      )}
                      <span className="mono audit-code">{entry.action}</span>
                    </p>
                  </div>
                </li>
              );
            })}
          </ol>
        </section>
      ))}
    </div>
  );
}

export function AuditLogPage() {
  const { org, role } = useOrg();
  useDocumentTitle(`Auditoría · ${org.name}`);
  const [params, setParams] = useSearchParams();
  const action = params.get("action") ?? "";
  const page = Math.max(1, Number(params.get("page")) || 1);
  const [actorInput, setActorInput] = useState(params.get("actor") ?? "");
  const actor = useDebounced(actorInput.trim(), 400);
  const admin = canSeeAdminPages(role, org.platform);
  const log = useAsync(
    () => (admin ? accessApi.auditLog(org.slug, { action, actor, page }) : Promise.resolve(null)),
    [org.slug, action, actor, page, admin],
  );

  const update = (next: Record<string, string>) => {
    const sp = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) {
      if (v) sp.set(k, v);
      else sp.delete(k);
    }
    setParams(sp, { replace: true });
  };
  const clearFilters = () => {
    setActorInput("");
    update({ action: "", actor: "", page: "" });
  };

  const data = log.data;
  const filtered = !!(action || actor || actorInput.trim());
  // R4: an org with no history at all gets only the empty state; filters and "0 registros" would be noise.
  const showFilters = data ? filtered || data.total > 0 : filtered;
  const searchRef = useRef<HTMLInputElement>(null);
  // `/` jumps to the person filter, like the other lists.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || isTypingOrModal(e.target)) return;
      if (!searchRef.current || searchRef.current.offsetParent === null) return;
      e.preventDefault();
      searchRef.current.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="page">
      <PageHeader
        title="Auditoría"
        crumbs={[{ label: org.name, to: `/${org.slug}` }, { label: "Organización", to: `/${org.slug}/settings` }, { label: "Auditoría" }]}
        description="Quién hizo qué y cuándo: invitaciones, cambios de rol, claves, reglas de privacidad y purgas de datos."
      />
      <OrgSettingsNav />
      <PlatformNote />
      {!admin ? (
        <AdminOnlyState what="el registro de auditoría" />
      ) : (
        <section className="panel access-audit" aria-label="Registro de auditoría">
          {showFilters && (
            <MobileFold className="filters access-filters" count={(action ? 1 : 0) + (actor ? 1 : 0)}>
              <FilterSelect
                id="audit-action"
                label="Acción"
                value={action}
                onChange={(v) => update({ action: v, page: "" })}
                options={[{ id: "", label: "Todas las acciones" }]}
                groups={[
                  {
                    label: "Grupos",
                    options: Object.entries(AUDIT_GROUPS).map(([id, name]) => ({ id, label: `${name} (todo)` })),
                  },
                  { label: "Acciones", options: (data?.actions ?? []).map((a) => ({ id: a.action, label: a.label })) },
                ]}
              />
              <div className="search-box search-box-sm access-actor-filter">
                <Icon name="search" size={15} />
                <label htmlFor="audit-actor" className="sr-only">
                  Filtrar por persona
                </label>
                <Input
                  ref={searchRef}
                  id="audit-actor"
                  className="h-7 text-[13px] border-0 bg-transparent px-0 shadow-none focus-visible:ring-0"
                  placeholder="Persona (correo o nombre)"
                  aria-keyshortcuts="/"
                  value={actorInput}
                  onChange={(e) => {
                    setActorInput(e.target.value);
                    update({ actor: e.target.value.trim(), page: "" });
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Escape" && actorInput) {
                      e.stopPropagation();
                      setActorInput("");
                      update({ actor: "", page: "" });
                    }
                  }}
                />
              </div>
              {filtered && (
                <Button type="button" variant="ghost" size="sm" onClick={clearFilters}>
                  <Icon name="x" size={14} /> Limpiar filtros
                </Button>
              )}
              {data && (
                <span className="muted small access-total" role="status">
                  {formatCount(data.total)} {data.total === 1 ? "registro" : "registros"}
                </span>
              )}
            </MobileFold>
          )}

          {log.error && !data && <ErrorState message={log.error} onRetry={log.reload} />}
          <LoadSwap loading={!data && !log.error} skeleton={<LoadingBlock rows={8} />}>
            {data && data.results.length === 0 && (
              <EmptyState
                icon="history"
                title={filtered ? "Ningún registro coincide" : "Todavía no hay cambios registrados"}
                action={
                  filtered ? (
                    <Button type="button" variant="outline" size="sm" onClick={clearFilters}>
                      Limpiar filtros
                    </Button>
                  ) : undefined
                }
              >
                {filtered
                  ? "Prueba con otra acción o persona."
                  : "Cada invitación, cambio de rol, proyecto o clave queda anotado aquí con quién lo hizo y cuándo."}
              </EmptyState>
            )}
            {data && data.results.length > 0 && (
              <>
                <DataCardList label="Registro de auditoría">
                  {data.results.map((entry) => (
                    <DataCard
                      key={entry.id}
                      title={entry.actionLabel}
                      subtitle={<Actor entry={entry} />}
                      aside={<RelTime value={entry.createdAt} />}
                      fields={[
                        [
                          TARGET_LABEL[entry.targetType ?? ""] || "Sobre",
                          entry.targetLabel ? <span className="access-target">{entry.targetLabel}</span> : "—",
                        ],
                        ["IP", <span className="mono">{entry.ip ?? "—"}</span>],
                      ]}
                    />
                  ))}
                </DataCardList>
                <AuditTimeline entries={data.results} />
              </>
            )}
          </LoadSwap>
          {data && data.pages > 1 && (
            <nav className="pager" aria-label="Paginación">
              <span className="muted small">
                Página {data.page} de {data.pages}
              </span>
              <div className="pager-btns">
                <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => update({ page: String(page - 1) })}>
                  <Icon name="chevronLeft" size={14} /> Anterior
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={page >= data.pages}
                  onClick={() => update({ page: String(page + 1) })}
                >
                  Siguiente <Icon name="chevronRight" size={14} />
                </Button>
              </div>
            </nav>
          )}
        </section>
      )}
    </div>
  );
}
