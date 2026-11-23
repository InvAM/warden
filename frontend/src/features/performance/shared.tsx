import { MobileFold } from "../../components/MobileFold";
import { GLOSSARY, Term, type GlossaryKey } from "../../components/Term";
import { useMemo, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { Tabs } from "../../components/Tabs";
import { useAsync } from "../../lib/hooks";
import { perfApi, type Period, type PerfFilters, type Stats } from "./api";
import { Disclosure } from "../../components/Disclosure";
import { formatCount } from "../../lib/format";
import { NativeSelect } from "../../components/ui/native-select";
import { Button } from "../../components/ui/button";
import { EmptyState } from "../../components/ui";
import type { IconName } from "../../components/Icon";

export const PERIODS: { id: Period; label: string }[] = [
  { id: "1h", label: "1 h" },
  { id: "24h", label: "24 h" },
  { id: "7d", label: "7 días" },
  { id: "14d", label: "14 días" },
];

export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1) return `${ms.toFixed(2)} ms`;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;
  return `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}

export function formatTokens(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)} k`;
  return `${(n / 1_000_000).toFixed(n < 10_000_000 ? 2 : 1)} M`;
}

export function formatPct(rate: number | null | undefined): string {
  if (rate === null || rate === undefined) return "—";
  const pct = rate * 100;
  return `${pct < 10 && pct > 0 ? pct.toFixed(1) : Math.round(pct)} %`;
}

export function formatRate(tpm: number | null | undefined): string {
  if (tpm === null || tpm === undefined) return "—";
  if (tpm >= 1) return `${tpm.toFixed(tpm < 10 ? 1 : 0)}/min`;
  const perHour = tpm * 60;
  return perHour >= 1 ? `${perHour.toFixed(perHour < 10 ? 1 : 0)}/h` : `${(perHour * 24).toFixed(1)}/día`;
}

/** gen_ai span data that may hold prompts, responses or tool arguments: never rendered (also dropped on ingest). */
const AI_KEEP = new Set([
  "gen_ai.agent.name",
  "gen_ai.operation.name",
  "gen_ai.system",
  "gen_ai.provider.name",
  "gen_ai.request.model",
  "gen_ai.response.model",
  "gen_ai.request.max_tokens",
  "gen_ai.request.temperature",
  "gen_ai.response.finish_reasons",
  "gen_ai.response.streaming",
  "gen_ai.tool.name",
  "ai.model_id",
]);
export function isHiddenDataKey(key: string): boolean {
  if (!key.startsWith("gen_ai.") && !key.startsWith("ai.")) return false;
  return !(AI_KEEP.has(key) || key.startsWith("gen_ai.usage.") || key.endsWith("tokens.used"));
}

/** Filters kept in the URL (`period`, `environment`, `release`, repeated `tag=key:value`). */
export function usePerfFilters(): [PerfFilters, (patch: Partial<PerfFilters>) => void] {
  const [params, setParams] = useSearchParams();
  const raw = params.get("period");
  const period: Period = PERIODS.some((p) => p.id === raw) ? (raw as Period) : "24h";
  const environment = params.get("environment") ?? "";
  const release = params.get("release") ?? "";
  const tagsKey = params.getAll("tag").join("\n");
  const filters = useMemo<PerfFilters>(
    () => ({ period, environment, release, tags: tagsKey ? tagsKey.split("\n") : [] }),
    [period, environment, release, tagsKey],
  );
  const update = (patch: Partial<PerfFilters>) => {
    const next = { ...filters, ...patch };
    const sp = new URLSearchParams(params);
    sp.set("period", next.period);
    for (const k of ["environment", "release"] as const) {
      if (next[k]) sp.set(k, next[k] as string);
      else sp.delete(k);
    }
    sp.delete("tag");
    (next.tags ?? []).forEach((t) => sp.append("tag", t));
    sp.delete("page");
    setParams(sp, { replace: true });
  };
  return [filters, update];
}

export function filterQuery(f: PerfFilters): string {
  const sp = new URLSearchParams({ period: f.period });
  if (f.environment) sp.set("environment", f.environment);
  if (f.release) sp.set("release", f.release);
  (f.tags ?? []).forEach((t) => sp.append("tag", t));
  return sp.toString();
}

/** Environments and releases seen in the retention window. Both empty = the project never sent a transaction. */
export function usePerfOptions(org: string, project: string) {
  return useAsync(() => perfApi.filters(org, project), [org, project]);
}

export type PerfOptions = ReturnType<typeof usePerfOptions>;

/** True once we know the project has no transactions at all in the retention window. */
export const neverSentTransactions = (o: PerfOptions) => !!o.data && o.data.environments.length === 0 && o.data.releases.length === 0;

/** Whether any filter other than the period narrows the view. */
export const hasNarrowingFilters = (f: PerfFilters) => !!(f.environment || f.release || f.tags?.length);

/** Period, environment, release and one tag filter (e.g. `store_id`), in one row above the content. */
export function FilterBar({
  org,
  project,
  filters,
  onChange,
  options: shared,
}: {
  org: string;
  project: string;
  filters: PerfFilters;
  onChange: (p: Partial<PerfFilters>) => void;
  /** The page's `usePerfOptions` result, to avoid a second request. */
  options?: PerfOptions;
}) {
  const own = useAsync(() => (shared ? Promise.resolve(null) : perfApi.filters(org, project)), [org, project, !!shared]);
  const options = { data: shared ? shared.data : own.data };
  const keys = useAsync(() => perfApi.tagKeys(org, project, filters.period), [org, project, filters.period]);
  const [tagKey, tagValue] = useMemo(() => {
    const first = filters.tags?.[0] ?? "";
    const i = first.indexOf(":");
    return i > 0 ? [first.slice(0, i), first.slice(i + 1)] : ["", ""];
  }, [filters.tags]);
  const [pickedKey, setPickedKey] = useState("");
  const keyNames = keys.data?.keys.map((k) => k.key) ?? [];
  const defaultKey = tagKey || pickedKey || (keyNames.includes("store_id") ? "store_id" : keyNames[0] ?? "");
  const values = useAsync(
    () => (defaultKey ? perfApi.tagValues(org, project, filters.period, defaultKey) : Promise.resolve({ key: "", values: [] })),
    [org, project, filters.period, defaultKey],
  );
  const envs = options.data?.environments ?? [];
  const releases = options.data?.releases ?? [];
  return (
    <div className="perf-toolbar" role="group" aria-label="Filtros">
      <Tabs idPrefix="perf-period" label="Periodo" variant="segmented" value={filters.period} onChange={(period) => onChange({ period })} tabs={PERIODS} />
      <MobileFold count={[filters.environment, filters.release, tagValue].filter(Boolean).length} className="flex-wrap items-center gap-2">
      <NativeSelect size="sm" aria-label="Entorno" value={filters.environment ?? ""} onChange={(e) => onChange({ environment: e.target.value })}>
        <option value="">Todos los entornos</option>
        {envs.map((v) => (
          <option key={v} value={v}>
            {v}
          </option>
        ))}
      </NativeSelect>
      <NativeSelect size="sm" aria-label="Release" value={filters.release ?? ""} onChange={(e) => onChange({ release: e.target.value })}>
        <option value="">Todos los releases</option>
        {releases.map((v) => (
          <option key={v} value={v}>
            {v}
          </option>
        ))}
      </NativeSelect>
      {keyNames.length > 0 && (
        <span className="perf-tagfilter">
          <NativeSelect
            size="sm"
            aria-label="Etiqueta"
            value={defaultKey}
            onChange={(e) => {
              setPickedKey(e.target.value);
              onChange({ tags: [] });
            }}
          >
            {keyNames.map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </NativeSelect>
          <NativeSelect
            size="sm"
            aria-label={`Valor de ${defaultKey}`}
            value={tagValue}
            onChange={(e) => onChange({ tags: e.target.value ? [`${defaultKey}:${e.target.value}`] : [] })}
          >
            <option value="">Todos</option>
            {(values.data?.values ?? []).map((v) => (
              <option key={v.value} value={v.value}>
                {v.value} ({v.count})
              </option>
            ))}
            {tagValue && !(values.data?.values ?? []).some((v) => v.value === tagValue) && <option value={tagValue}>{tagValue}</option>}
          </NativeSelect>
        </span>
      )}
      </MobileFold>
    </div>
  );
}

/** A5: data exists, just not in this range or with these filters: the filters stay on screen and we offer the ways out. */
export function PeriodEmpty({
  icon = "clock",
  title,
  filters,
  onChange,
  children,
}: {
  icon?: IconName;
  title: string;
  filters: PerfFilters;
  onChange: (p: Partial<PerfFilters>) => void;
  children?: ReactNode;
}) {
  const narrowed = hasNarrowingFilters(filters);
  const canWiden = filters.period !== "14d";
  return (
    <EmptyState
      icon={icon}
      title={title}
      action={
        narrowed || canWiden ? (
          <div className="perf-empty-actions">
            {canWiden && (
              <Button type="button" variant="outline" size="sm" onClick={() => onChange({ period: "14d" })}>
                Ver últimos 14 días
              </Button>
            )}
            {narrowed && (
              <Button type="button" variant="ghost" size="sm" onClick={() => onChange({ environment: "", release: "", tags: [] })}>
                Limpiar filtros
              </Button>
            )}
          </div>
        ) : undefined
      }
    >
      {children}
    </EmptyState>
  );
}

export function StatTile({ label, value, hint, hot = false }: { label: string; value: string; hint?: string; hot?: boolean }) {
  return (
    <div className={`perf-tile${hot ? " is-hot" : ""}`}>
      <span className="perf-tile-label">
        {label.toLowerCase() in GLOSSARY ? <Term k={label.toLowerCase() as GlossaryKey}>{label}</Term> : label}
      </span>
      <span className="perf-tile-value">{value}</span>
      {hint && <span className="perf-tile-hint">{hint}</span>}
    </div>
  );
}

function rateWords(tpm: number | null | undefined): string | undefined {
  if (tpm === null || tpm === undefined) return undefined;
  const r = formatRate(tpm);
  return r.replace("/min", " por minuto").replace("/h", " por hora").replace("/día", " por día");
}

/** The three numbers anyone can read at a glance: volume, typical speed, failures. */
export function PerfHeadline({ stats }: { stats: Stats }) {
  const failed = stats.failureRate === null ? null : Math.round(stats.failureRate * stats.count);
  return (
    <div className="perf-tiles">
      <StatTile label="Transacciones" value={formatCount(stats.count)} hint={rateWords(stats.tpm)} />
      <StatTile label="Tiempo típico" value={formatMs(stats.p50)} hint="la mitad responde más rápido que esto" />
      <StatTile
        label="Con fallos"
        value={formatPct(stats.failureRate)}
        hint={failed === null ? undefined : `${formatCount(failed)} de ${formatCount(stats.count)} terminaron con error`}
        hot={(stats.failureRate ?? 0) > 0.05}
      />
    </div>
  );
}

/**
 * The specialist numbers (percentiles, Apdex, rate) folded under one line: still one click away, explained in plain
 * Spanish, but out of the headline.
 */
export function PerfTechMetrics({ stats, apdexThreshold }: { stats: Stats; apdexThreshold?: number }) {
  const items: { label: ReactNode; value: string; hint: string }[] = [
    { label: <Term k="p95">p95</Term>, value: formatMs(stats.p95), hint: "1 de cada 20 respuestas tarda más que esto: los casos lentos." },
    { label: <Term k="p75">p75</Term>, value: formatMs(stats.p75), hint: "1 de cada 4 respuestas tarda más que esto." },
    { label: <Term k="p50">p50 (mediana)</Term>, value: formatMs(stats.p50), hint: "Es el «tiempo típico» de arriba." },
    { label: <Term k="tpm">Ritmo</Term>, value: formatRate(stats.tpm), hint: "Cuántas transacciones llegan por unidad de tiempo." },
  ];
  if (stats.apdex !== null && stats.apdex !== undefined) {
    items.push({
      label: <Term k="apdex">Apdex</Term>,
      value: stats.apdex.toFixed(2),
      hint: `${apdexWords(stats.apdex)}${apdexThreshold ? ` Rápida = menos de ${formatMs(apdexThreshold)}.` : ""}`,
    });
  }
  return (
    <Disclosure
      className="perf-tech-block"
      icon="gauge"
      title="Métricas técnicas"
      hint={`p95 ${formatMs(stats.p95)} · p75 ${formatMs(stats.p75)}${stats.apdex !== null && stats.apdex !== undefined ? ` · Apdex ${stats.apdex.toFixed(2)}` : ""} — para el equipo técnico`}
    >
      <dl className="perf-tech">
        {items.map((it, i) => (
          <div key={i}>
            <dt>{it.label}</dt>
            <dd className="perf-tech-value">{it.value}</dd>
            <dd className="perf-tech-hint">{it.hint}</dd>
          </div>
        ))}
      </dl>
    </Disclosure>
  );
}

function apdexWords(apdex: number): string {
  if (apdex >= 0.94) return "Excelente: casi todas las respuestas fueron rápidas.";
  if (apdex >= 0.85) return "Buena: la mayoría fue rápida.";
  if (apdex >= 0.7) return "Regular: bastantes usuarios esperan de más.";
  return "Mala: muchos usuarios esperan de más.";
}

export function StatusText({ status, failure }: { status: string | null; failure: boolean }) {
  return <span className={failure ? "perf-bad" : "perf-ok"}>{status || "ok"}</span>;
}
