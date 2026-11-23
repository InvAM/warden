// Spanish labels and human summaries for alert rules, metric alerts and inbound filters.
import type {
  Action,
  ActionType,
  Aggregate,
  Condition,
  ConditionType,
  FilterType,
  Interval,
  MetricAlert,
  MetricStatus,
  RuleFilter,
  TagMatch,
} from "./api";

export const INTERVALS: { id: Interval; label: string }[] = [
  { id: "1m", label: "1 minuto" },
  { id: "5m", label: "5 minutos" },
  { id: "15m", label: "15 minutos" },
  { id: "1h", label: "1 hora" },
  { id: "1d", label: "1 día" },
];
export const intervalLabel = (i: Interval) => INTERVALS.find((x) => x.id === i)?.label ?? i;

export const CONDITIONS: { id: ConditionType; label: string; hint: string }[] = [
  { id: "first_seen", label: "Se crea un issue nuevo", hint: "La primera vez que aparece un error." },
  { id: "regression", label: "Un issue corregido vuelve a ocurrir", hint: "Regresión: pasa de corregido a pendiente." },
  { id: "reappeared", label: "Un issue ignorado recibe eventos", hint: "Útil para vigilar lo que se silenció." },
  { id: "event_frequency", label: "El issue tiene muchos eventos", hint: "Más de N eventos dentro de un intervalo." },
  { id: "event_unique_users", label: "El issue afecta a muchos usuarios", hint: "Más de N usuarios distintos en un intervalo." },
];

export const REASON_SHORT: Record<ConditionType, string> = {
  first_seen: "Nuevo issue",
  regression: "Regresión",
  reappeared: "Reapareció",
  event_frequency: "Frecuencia",
  event_unique_users: "Usuarios",
};

export function conditionSummary(c: Condition): string {
  switch (c.type) {
    case "event_frequency":
      return `Más de ${c.value} eventos en ${intervalLabel(c.interval)}`;
    case "event_unique_users":
      return `Más de ${c.value} usuarios en ${intervalLabel(c.interval)}`;
    default:
      return REASON_SHORT[c.type];
  }
}

export function defaultCondition(type: ConditionType): Condition {
  if (type === "event_frequency" || type === "event_unique_users") return { type, value: 100, interval: "1h" };
  return { type };
}

export const FILTERS: { id: FilterType; label: string }[] = [
  { id: "environment", label: "Entorno" },
  { id: "level", label: "Nivel" },
  { id: "tag", label: "Tag" },
  { id: "release", label: "Release" },
  { id: "issue_age", label: "Antigüedad del issue" },
  { id: "issue_category", label: "Categoría del issue" },
];

export const LEVELS = [
  { id: "fatal", label: "Fatal" },
  { id: "error", label: "Error" },
  { id: "warning", label: "Advertencia" },
  { id: "info", label: "Info" },
  { id: "debug", label: "Debug" },
];
export const levelLabel = (l: string) => LEVELS.find((x) => x.id === l)?.label ?? l;

export const TAG_MATCHES: { id: TagMatch; label: string }[] = [
  { id: "eq", label: "es igual a" },
  { id: "ne", label: "no es igual a" },
  { id: "contains", label: "contiene" },
  { id: "starts_with", label: "empieza con" },
  { id: "is_set", label: "está presente" },
  { id: "not_set", label: "no está presente" },
];

export const AGE_UNITS = [
  { id: "minute", label: "minutos" },
  { id: "hour", label: "horas" },
  { id: "day", label: "días" },
  { id: "week", label: "semanas" },
] as const;

export function defaultFilter(type: FilterType): RuleFilter {
  switch (type) {
    case "environment":
      return { type, value: "production" };
    case "level":
      return { type, match: "gte", value: "error" };
    case "tag":
      return { type, key: "", match: "eq", value: "" };
    case "release":
      return { type, value: "" };
    case "issue_age":
      return { type, comparison: "newer", value: 1, unit: "day" };
    case "issue_category":
      return { type, value: "error" };
  }
}

export function filterSummary(f: RuleFilter): string {
  switch (f.type) {
    case "environment":
      return `Entorno = ${f.value}`;
    case "level":
      return `Nivel ${f.match === "gte" ? "≥" : f.match === "lte" ? "≤" : "="} ${levelLabel(f.value)}`;
    case "tag": {
      const op = TAG_MATCHES.find((m) => m.id === f.match)?.label ?? f.match;
      return f.match === "is_set" || f.match === "not_set" ? `Tag ${f.key} ${op}` : `Tag ${f.key} ${op} ${f.value}`;
    }
    case "release":
      return `Release contiene ${f.value}`;
    case "issue_age":
      return `Issue ${f.comparison === "older" ? "con más de" : "con menos de"} ${f.value} ${AGE_UNITS.find((u) => u.id === f.unit)?.label ?? f.unit}`;
    case "issue_category":
      return f.value === "error" ? "Sólo errores (con excepción)" : "Sólo mensajes";
  }
}

export const ACTIONS: { id: ActionType; label: string }[] = [
  { id: "email", label: "Correo" },
  { id: "slack", label: "Slack" },
  { id: "teams", label: "Microsoft Teams" },
  { id: "discord", label: "Discord" },
  { id: "webhook", label: "Webhook genérico" },
];
export const actionLabel = (t: ActionType) => ACTIONS.find((a) => a.id === t)?.label ?? t;

export function defaultAction(type: ActionType): Action {
  if (type === "email") return { type, target: "all_members" };
  if (type === "teams") return { type, url: "", format: "adaptive" };
  return { type, url: "" };
}

export function actionSummary(a: Action): string {
  if (a.type === "email") {
    if (a.target === "all_members") return "Correo a todos los miembros";
    if (a.target === "members") return `Correo a ${a.userIds?.length ?? 0} miembro(s)`;
    return `Correo a ${a.emails?.join(", ") ?? ""}`;
  }
  return actionLabel(a.type);
}

export const FREQUENCIES = [
  { id: 0, label: "Siempre (sin espera)" },
  { id: 5, label: "5 minutos" },
  { id: 10, label: "10 minutos" },
  { id: 30, label: "30 minutos" },
  { id: 60, label: "1 hora" },
  { id: 180, label: "3 horas" },
  { id: 720, label: "12 horas" },
  { id: 1440, label: "1 día" },
  { id: 10080, label: "1 semana" },
];

export const TIME_WINDOWS = [
  { id: 1, label: "1 minuto" },
  { id: 5, label: "5 minutos" },
  { id: 15, label: "15 minutos" },
  { id: 60, label: "1 hora" },
  { id: 1440, label: "1 día" },
];
export const windowLabel = (m: number) => TIME_WINDOWS.find((w) => w.id === m)?.label ?? `${m} min`;

export interface AggregateMeta {
  id: Aggregate;
  group: "errores" | "ia";
  label: string;
  unit: string;
  /** Short form in sentences ("count()", "las ejecuciones fallidas"). */
  fn: string;
  /** Subject of the plain-Spanish summary ("los eventos"). */
  what: string;
  /** Suggested thresholds when the metric is picked on a new alert. */
  preset?: { name: string; critical: number; warning?: number; window: number };
}

export const AGGREGATES: AggregateMeta[] = [
  { id: "count", group: "errores", label: "Cantidad de eventos — count()", unit: "eventos", fn: "count()", what: "los eventos" },
  {
    id: "count_unique_users",
    group: "errores",
    label: "Usuarios afectados — count_unique(users)",
    unit: "usuarios",
    fn: "count_unique(users)",
    what: "los usuarios afectados",
  },
  {
    id: "ai_failed_runs",
    group: "ia",
    label: "Ejecuciones fallidas",
    unit: "ejecuciones",
    fn: "el número de ejecuciones fallidas",
    what: "las ejecuciones de IA fallidas",
    preset: { name: "Ejecuciones de IA fallando", critical: 5, warning: 2, window: 15 },
  },
  {
    id: "ai_failure_rate",
    group: "ia",
    label: "% de ejecuciones fallidas",
    unit: "%",
    fn: "el % de fallas",
    what: "el porcentaje de ejecuciones de IA fallidas",
    preset: { name: "Muchas fallas de IA", critical: 20, warning: 10, window: 60 },
  },
  {
    id: "ai_tokens",
    group: "ia",
    label: "Tokens usados",
    unit: "tokens",
    fn: "el total de tokens",
    what: "los tokens de IA",
    preset: { name: "Pico de tokens de IA", critical: 1_000_000, window: 60 },
  },
  {
    id: "ai_p95_duration",
    group: "ia",
    label: "Duración p95 de las ejecuciones",
    unit: "ms",
    fn: "la duración p95",
    what: "la duración p95 de las ejecuciones de IA",
    preset: { name: "Agentes lentos", critical: 30_000, warning: 15_000, window: 60 },
  },
  {
    id: "ai_negative_scores",
    group: "ia",
    label: "Opiniones negativas (👎)",
    unit: "opiniones",
    fn: "el número de opiniones negativas",
    what: "las opiniones negativas de IA",
    preset: { name: "Usuarios descontentos con la IA", critical: 10, warning: 3, window: 1440 },
  },
];
const aggregateMeta = (a: Aggregate) => AGGREGATES.find((x) => x.id === a) ?? AGGREGATES[0];
export const isAiAggregate = (a: Aggregate) => aggregateMeta(a).group === "ia";
export const aggregateUnit = (a: Aggregate) => aggregateMeta(a).unit;
export const aggregateFn = (a: Aggregate) => aggregateMeta(a).fn;
export const aggregateWhat = (a: Aggregate) => aggregateMeta(a).what;
export const aggregatePreset = (a: Aggregate) => aggregateMeta(a).preset;

export const STATUS_LABEL: Record<MetricStatus, string> = { ok: "Normal", warning: "Advertencia", critical: "Crítico" };

export function formatValue(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  return Number.isInteger(v) ? new Intl.NumberFormat("es-PE").format(v) : v.toFixed(2);
}

export function metricSummary(a: Pick<MetricAlert, "aggregate" | "thresholdType" | "criticalThreshold" | "timeWindow">): string {
  const op = a.thresholdType === "above" ? ">" : "<";
  return `${aggregateFn(a.aggregate)} ${op} ${formatValue(a.criticalThreshold)} en ${windowLabel(a.timeWindow)}`;
}

export const REASON_LABELS: Record<string, string> = {
  browser_extensions: "Extensiones del navegador",
  localhost: "Localhost",
  web_crawlers: "Rastreadores web",
  legacy_browsers: "Navegadores antiguos",
  error_messages: "Mensaje de error",
  releases: "Release",
  environments: "Entorno",
  ip_addresses: "Dirección IP",
};

// ---------------------------------------------------------------- G3: natural-language phrases for the live summary

/** Subjunctive phrase that completes "cuando …". */
export function conditionPhrase(c: Condition): string {
  switch (c.type) {
    case "first_seen":
      return "aparezca un issue nuevo";
    case "regression":
      return "un issue corregido vuelva a ocurrir";
    case "reappeared":
      return "un issue ignorado reciba eventos";
    case "event_frequency":
      return `un issue tenga más de ${formatValue(c.value)} eventos en ${intervalLabel(c.interval)}`;
    case "event_unique_users":
      return `un issue afecte a más de ${formatValue(c.value)} usuarios en ${intervalLabel(c.interval)}`;
  }
}

/** Subjunctive phrase that completes "siempre que …". */
export function filterPhrase(f: RuleFilter): string {
  switch (f.type) {
    case "environment":
      return f.value.trim() ? `el entorno sea ${f.value.trim()}` : "el entorno sea …";
    case "level": {
      const op = f.match === "gte" ? "al menos" : f.match === "lte" ? "como máximo" : "exactamente";
      return `el nivel sea ${op} ${levelLabel(f.value).toLowerCase()}`;
    }
    case "tag": {
      const key = f.key.trim() || "…";
      if (f.match === "is_set") return `el tag ${key} esté presente`;
      if (f.match === "not_set") return `el tag ${key} no esté presente`;
      const op = { eq: "sea", ne: "no sea", contains: "contenga", starts_with: "empiece con" }[f.match];
      return `el tag ${key} ${op} ${f.value.trim() || "…"}`;
    }
    case "release":
      return `la release contenga ${f.value.trim() || "…"}`;
    case "issue_age": {
      const unit = AGE_UNITS.find((u) => u.id === f.unit)?.label ?? f.unit;
      return `el issue tenga ${f.comparison === "older" ? "más" : "menos"} de ${f.value} ${unit}`;
    }
    case "issue_category":
      return f.value === "error" ? "sea un error con excepción" : "sea un mensaje";
  }
}

/** Phrase that completes "te avisaremos por …". */
export function actionPhrase(a: Action, members: { userId: number; name?: string | null; email: string }[] = []): string {
  if (a.type === "email") {
    if (a.target === "all_members") return "correo a todos los miembros";
    if (a.target === "members") {
      const ids = a.userIds ?? [];
      if (!ids.length) return "correo a … (elige miembros)";
      if (ids.length <= 2) {
        const names = ids.map((id) => {
          const m = members.find((x) => x.userId === id);
          return m ? m.name || m.email : "un miembro";
        });
        return `correo a ${names.join(" y ")}`;
      }
      return `correo a ${ids.length} miembros`;
    }
    const emails = a.emails ?? [];
    if (!emails.length) return "correo a … (agrega direcciones)";
    return emails.length <= 2 ? `correo a ${emails.join(" y ")}` : `correo a ${emails.length} direcciones`;
  }
  if (a.type === "webhook") return "un webhook";
  return actionLabel(a.type);
}

/** "30 minutos", "1 hora"… for the repeat window. */
export const frequencyLabel = (min: number) => FREQUENCIES.find((f) => f.id === min)?.label ?? `${min} minutos`;
