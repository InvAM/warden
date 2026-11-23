import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useOrg, useProject } from "../../session";
import { PageHeader } from "../../layout/AppShell";
import { ErrorState, LoadingBlock, RelTime } from "../../components/ui";
import { BarChart } from "../../components/Charts";
import { Tabs } from "../../components/Tabs";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { Term } from "../../components/Term";
import { perfApi } from "./api";
import { bucketFormatter } from "./charts";
import { FilterBar, PerfHeadline, PerfTechMetrics, PeriodEmpty, StatusText, filterQuery, formatMs, formatPct, usePerfFilters } from "./shared";
import { LoadSwap } from "../../components/motion";
import "./performance.css";

export function SummaryPage() {
  const { org } = useOrg();
  const { project } = useProject();
  const [params] = useSearchParams();
  const name = params.get("transaction") ?? "";
  useDocumentTitle(`${name} · Rendimiento`);
  const [filters, setFilters] = usePerfFilters();
  const [sort, setSort] = useState<"-duration" | "-timestamp">("-duration");
  const summary = useAsync(() => perfApi.summary(org.slug, project.slug, filters, name), [org.slug, project.slug, filters, name]);
  const series = useAsync(() => perfApi.series(org.slug, project.slug, filters, name), [org.slug, project.slug, filters, name]);
  const samples = useAsync(
    () => perfApi.samples(org.slug, project.slug, filters, name, sort),
    [org.slug, project.slug, filters, name, sort],
  );
  const s = summary.data;
  const list = `/${org.slug}/${project.slug}/performance?${filterQuery(filters)}`;

  return (
    <div className="page page-wide perf-page">
      <PageHeader
        title={<span className="perf-title-mono">{name || "Transacción"}</span>}
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Rendimiento", to: list },
          { label: "Resumen" },
        ]}
      >
        {s?.op && <p className="page-sub">Operación <code>{s.op}</code></p>}
      </PageHeader>
      <FilterBar org={org.slug} project={project.slug} filters={filters} onChange={setFilters} />
      {summary.error && <ErrorState message={summary.error} onRetry={summary.reload} />}
      <LoadSwap loading={!summary.error && !s} skeleton={<LoadingBlock rows={6} />}>
      {s && s.stats.count === 0 && (
        <PeriodEmpty title="Esta operación no tiene datos en este periodo" filters={filters} onChange={setFilters}>
          Amplía el rango o quita filtros. También puedes <Link to={list}>volver a la lista de operaciones</Link>.
        </PeriodEmpty>
      )}
      {s && s.stats.count > 0 && (
        <>
          <PerfHeadline stats={s.stats} />
          <PerfTechMetrics stats={s.stats} apdexThreshold={s.apdexThreshold} />
          <div className="perf-grid-2">
            {series.data && (
              <section className="panel perf-panel" aria-labelledby="sum-series">
                <h2 id="sum-series" className="panel-title">
                  Transacciones por intervalo
                </h2>
                <BarChart
                  data={series.data.points.map((p) => p.count)}
                  buckets={series.data.points.map((p) => new Date(p.t))}
                  formatBucket={bucketFormatter(series.data.bucketSeconds)}
                  formatTick={bucketFormatter(series.data.bucketSeconds)}
                  unit="transacciones"
                  label="Transacciones por intervalo"
                />
              </section>
            )}
            <section className="panel perf-panel" aria-labelledby="sum-hist">
              <h2 id="sum-hist" className="panel-title">
                Distribución de duración
              </h2>
              <BarChart
                data={s.histogram.buckets.map((b) => b.count)}
                buckets={s.histogram.buckets.map((b) => new Date(b.start))}
                formatBucket={(d) => `${formatMs(d.getTime())} – ${formatMs(d.getTime() + s.histogram.bucketMs)}`}
                formatTick={(d) => formatMs(d.getTime())}
                unit="transacciones"
                label="Distribución de duración"
              />
            </section>
          </div>
          <div className="perf-grid-2">
            <section className="panel perf-panel" aria-labelledby="sum-breakdown">
              <h2 id="sum-breakdown" className="panel-title">
                Tiempo por operación
              </h2>
              {s.breakdown.length === 0 ? (
                <p className="muted small">Sin pasos registrados en las transacciones muestreadas.</p>
              ) : (
                <ul className="perf-breakdown">
                  {s.breakdown.map((b) => (
                    <li key={b.op}>
                      <span className="perf-breakdown-op">{b.op}</span>
                      <span className="perf-breakdown-bar" aria-hidden="true">
                        <span style={{ width: `${Math.min(100, (b.share ?? 0) * 100)}%` }} />
                      </span>
                      <span className="perf-breakdown-val">
                        {formatMs(b.avgMs)} <span className="muted">({formatPct(b.share)})</span>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
            <section className="panel perf-panel" aria-labelledby="sum-tags">
              <h2 id="sum-tags" className="panel-title">
                Etiquetas
              </h2>
              <ul className="perf-tags">
                {s.tags.map((t) => (
                  <li key={t.key}>
                    <span className="perf-tag-key">{t.key}</span>
                    <span className="small">
                      {t.topValues.map((v) => `${v.value} (${formatPct(v.count / t.total)})`).join(" · ")}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          </div>
          {s.spanGroups.length > 0 && (
            <section className="panel perf-panel" aria-labelledby="sum-spans">
              <h2 id="sum-spans" className="panel-title">
                <Term k="paso">Pasos</Term> que más tiempo consumen
              </h2>
              <div className="table-scroll">
                <table className="data-table perf-table">
                  <thead>
                    <tr>
                      <th>Paso</th>
                      <th className="perf-num">Por transacción</th>
                      <th className="perf-num">Promedio</th>
                      <th className="perf-num">Tiempo por transacción</th>
                    </tr>
                  </thead>
                  <tbody>
                    {s.spanGroups.map((g) => (
                      <tr key={g.groupHash}>
                        <td>
                          <span className="perf-op">{g.op}</span> <code className="perf-desc">{g.description}</code>
                        </td>
                        <td className="perf-num">{g.perTransaction ?? "—"}</td>
                        <td className="perf-num">{formatMs(g.avgMs)}</td>
                        <td className="perf-num">{formatMs(g.avgPerTransactionMs)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
          <section className="panel perf-panel" aria-labelledby="sum-samples">
            <div className="perf-panel-head">
              <h2 id="sum-samples" className="panel-title">
                Ejemplos
              </h2>
              <Tabs
                idPrefix="sum-sort"
                label="Orden"
                variant="segmented"
                value={sort}
                onChange={setSort}
                tabs={[
                  { id: "-duration", label: "Más lentas" },
                  { id: "-timestamp", label: "Recientes" },
                ]}
              />
            </div>
            {samples.data && (
              <div className="table-scroll">
                <table className="data-table perf-table">
                  <thead>
                    <tr>
                      <th>Traza</th>
                      <th className="perf-num">Duración</th>
                      <th>Estado</th>
                      <th className="perf-num">Pasos</th>
                      <th>Entorno</th>
                      <th>Cuándo</th>
                    </tr>
                  </thead>
                  <tbody>
                    {samples.data.results.map((x) => (
                      <tr key={x.eventId}>
                        <td>
                          <Link className="mono small" to={`/${org.slug}/traces/${x.traceId}`}>
                            {x.traceId.slice(0, 12)}…
                          </Link>
                        </td>
                        <td className="perf-num">{formatMs(x.durationMs)}</td>
                        <td>
                          <StatusText status={x.status} failure={x.isFailure} />
                        </td>
                        <td className="perf-num">{x.spanCount}</td>
                        <td className="small">{x.environment}</td>
                        <td className="small">
                          <RelTime value={x.timestamp} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
      </LoadSwap>
    </div>
  );
}
