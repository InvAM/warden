import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { errorMessage, isAdmin } from "../../api";
import { PageHeader } from "../../layout/AppShell";
import { useOrg, useProject } from "../../session";
import { EmptyState, ErrorState, LevelBadge, LoadingBlock, RelTime, Spinner, StatusPill } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { Tabs } from "../../components/Tabs";
import { useToast } from "../../components/feedback";
import { LoadSwap, staggerStyle } from "../../components/motion";
import { useAsync, useDocumentTitle } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { absoluteTime } from "../../lib/time";
import { alertingApi, type AlertRule, type MetricAlert } from "./api";
import { MetricStatusBadge } from "./MetricAlertPage";
import { REASON_SHORT, actionSummary, conditionSummary, filterSummary, formatValue, metricSummary } from "./labels";
import "./alerting.css";
import { Button, buttonVariants } from "../../components/ui/button";
import { Switch } from "../../components/ui/switch";

type Tab = "reglas" | "metricas" | "historial";

export function AlertsPage() {
  const { org, role } = useOrg();
  const { project } = useProject();
  const admin = isAdmin(role);
  const [params, setParams] = useSearchParams();
  const tab: Tab = (["reglas", "metricas", "historial"] as const).find((t) => t === params.get("tab")) ?? "reglas";
  useDocumentTitle(`Alertas · ${project.name}`);
  const base = `/${org.slug}/${project.slug}/alerts`;

  const setTab = (t: Tab) => setParams(t === "reglas" ? {} : { tab: t }, { replace: true });

  return (
    <div className="page alerting">
      <PageHeader
        title="Alertas"
        crumbs={[
          { label: org.name, to: `/${org.slug}` },
          { label: project.name, to: `/${org.slug}/${project.slug}` },
          { label: "Alertas" },
        ]}
        actions={
          admin && tab !== "historial" ? (
            tab === "reglas" ? (
              <Link to={`${base}/rules/new`} className={buttonVariants({ variant: "default" })}>
                <Icon name="plus" size={16} /> Nueva regla
              </Link>
            ) : (
              <Link to={`${base}/metrics/new`} className={buttonVariants({ variant: "default" })}>
                <Icon name="plus" size={16} /> Nueva alerta de métrica
              </Link>
            )
          ) : null
        }
      >
        <p className="page-sub">
          Las <strong>reglas de issues</strong> avisan cuando un evento cumple condiciones sobre su issue; las <strong>alertas de métricas</strong> vigilan
          el volumen de errores del proyecto cada minuto.
        </p>
      </PageHeader>
      <Tabs<Tab>
        idPrefix="alerting"
        label="Secciones de alertas"
        value={tab}
        onChange={setTab}
        tabs={[
          { id: "reglas", label: "Reglas de issues" },
          { id: "metricas", label: "Alertas de métricas" },
          { id: "historial", label: "Historial" },
        ]}
      />
      <div id="alerting-panel" role="tabpanel" aria-labelledby={`alerting-tab-${tab}`} className="al-tabpanel">
        {tab === "reglas" && <RulesList />}
        {tab === "metricas" && <MetricList />}
        {tab === "historial" && <HistoryList ruleFilter={Number(params.get("rule")) || undefined} />}
      </div>
    </div>
  );
}

/** Sends a test notification through a rule's / alert's actions, right from the list (A1). */
function useTestSender() {
  const { org } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const [testing, setTesting] = useState<string | null>(null);
  const send = async (key: string, run: () => Promise<unknown>) => {
    setTesting(key);
    try {
      await run();
      toast.success("Prueba en cola. Debería llegar en unos segundos.");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setTesting(null);
    }
  };
  return { testing, send, org: org.slug, project: project.slug };
}

function RulesList() {
  const { org, role } = useOrg();
  const { project } = useProject();
  const admin = isAdmin(role);
  const toast = useToast();
  const state = useAsync(() => alertingApi.rules(org.slug, project.slug), [org.slug, project.slug]);
  const [busy, setBusy] = useState<number | null>(null);
  const tester = useTestSender();
  const base = `/${org.slug}/${project.slug}/alerts`;

  const toggle = async (rule: AlertRule, isUndo = false) => {
    setBusy(rule.id);
    try {
      const updated = await alertingApi.patchRule(org.slug, project.slug, rule.id, { enabled: !rule.enabled });
      state.setData((prev) => (prev ?? []).map((r) => (r.id === rule.id ? updated : r)));
      const msg = updated.enabled ? `«${rule.name}» activada` : `«${rule.name}» desactivada`;
      // Reversible: offer Deshacer instead of asking first.
      if (isUndo) toast.info(msg);
      else toast.success(msg, { action: { label: "Deshacer", onClick: () => void toggle(updated, true) } });
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  if (state.error && !state.data) return <ErrorState message={state.error} onRetry={state.reload} />;
  return (
    <LoadSwap loading={!state.data} skeleton={<LoadingBlock rows={5} label="Cargando reglas…" />}>
      {state.data && !state.data.length ? (
        <EmptyState
          icon="bell"
          beam
          title="Nadie se enterará de los errores todavía"
          steps={[
            <>
              <strong>Cuando:</strong> elige qué la dispara, por ejemplo un issue nuevo, una regresión o un pico de eventos.
            </>,
            <>
              <strong>Si:</strong> filtra por entorno, nivel o tag para avisar sólo de lo importante.
            </>,
            <>
              <strong>Entonces:</strong> decide a quién avisar, por correo, Slack, Teams, Discord o un webhook.
            </>,
          ]}
          action={
            admin ? (
              <Link to={`${base}/rules/new`} className={buttonVariants({ variant: "default" })}>
                <Icon name="plus" size={15} /> Crear la primera regla
              </Link>
            ) : (
              <span className="muted small">Pide a un administrador del proyecto que cree una regla.</span>
            )
          }
        >
          Una regla de alerta avisa a tu equipo en cuanto algo se rompe, sin que nadie tenga que mirar esta pantalla.
        </EmptyState>
      ) : (
        <ul className="al-list">
          {(state.data ?? []).map((rule, i) => (
            <li key={rule.id} className={`al-list-row stagger-item${rule.enabled ? "" : " is-disabled"}`} style={staggerStyle(i)}>
              <div className="flex items-center gap-2">
                <Switch
                  checked={rule.enabled}
                  disabled={!admin || busy === rule.id}
                  onCheckedChange={() => toggle(rule)}
                  aria-label={`${rule.enabled ? "Desactivar" : "Activar"} ${rule.name}`}
                />
              </div>
              <div className="al-list-main">
                <Link to={`${base}/rules/${rule.id}`} className="al-list-title">
                  {rule.name}
                </Link>
                <div className="al-chips">
                  {rule.conditions.map((c, j) => (
                    <span key={`c${j}`} className="al-chip is-when">
                      {conditionSummary(c)}
                    </span>
                  ))}
                  {rule.filters.map((f, j) => (
                    <span key={`f${j}`} className="al-chip is-if">
                      {filterSummary(f)}
                    </span>
                  ))}
                </div>
                <span className="muted small">
                  {rule.match === "all" && rule.conditions.length > 1 ? "Todas las condiciones · " : ""}
                  {rule.actions.map(actionSummary).join(" · ") || "Sin acciones"}
                  {rule.frequency > 0 &&
                    ` · máx. 1 aviso por issue cada ${rule.frequency >= 60 ? `${Math.round(rule.frequency / 60)} h` : `${rule.frequency} min`}`}
                </span>
              </div>
              <div className="al-list-side">
                <span className="muted small">
                  {busy === rule.id && <Spinner size={12} />}{" "}
                  {rule.lastFired ? (
                    <>
                      Último aviso <RelTime value={rule.lastFired} />
                    </>
                  ) : (
                    "Nunca disparada"
                  )}
                </span>
                <div className="al-row-actions">
                  {admin && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="text-muted-foreground hover:text-foreground"
                      onClick={() => tester.send(`r${rule.id}`, () => alertingApi.testRule(tester.org, tester.project, rule.id))}
                      disabled={tester.testing !== null || !rule.actions.length}
                      title={rule.actions.length ? "Envía una notificación de prueba a las acciones de la regla" : "La regla no tiene acciones"}
                      aria-label={`Enviar prueba de ${rule.name}`}
                    >
                      {tester.testing === `r${rule.id}` ? <Spinner size={13} /> : <Icon name="send" size={13} />} Probar
                    </Button>
                  )}
                  <Link
                    to={`${base}?tab=historial&rule=${rule.id}`}
                    className={buttonVariants({ variant: "ghost", size: "sm", className: "text-muted-foreground hover:text-foreground" })}
                    aria-label={`Historial de ${rule.name}`}
                  >
                    <Icon name="history" size={13} /> Historial
                  </Link>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </LoadSwap>
  );
}

function MetricList() {
  const { org, role } = useOrg();
  const { project } = useProject();
  const admin = isAdmin(role);
  const state = useAsync(() => alertingApi.metricAlerts(org.slug, project.slug), [org.slug, project.slug]);
  const tester = useTestSender();
  const base = `/${org.slug}/${project.slug}/alerts`;

  if (state.error && !state.data) return <ErrorState message={state.error} onRetry={state.reload} />;
  return (
    <LoadSwap loading={!state.data} skeleton={<LoadingBlock rows={4} label="Cargando alertas…" />}>
      {state.data && !state.data.length ? (
        <EmptyState
          icon="activity"
          title="Sin alertas de métricas"
          steps={[
            <>
              Elige qué medir: <strong>cantidad de eventos</strong> o <strong>usuarios afectados</strong>, en un entorno o nivel concreto.
            </>,
            <>
              Define los umbrales, por ejemplo <strong>crítico con más de 100 errores en 5 minutos</strong>.
            </>,
            <>Elige a quién avisar: te llegará un aviso al abrirse el incidente, al empeorar y al resolverse.</>,
          ]}
          action={
            admin ? (
              <Link to={`${base}/metrics/new`} className={buttonVariants({ variant: "default" })}>
                <Icon name="plus" size={15} /> Crear alerta de métrica
              </Link>
            ) : (
              <span className="muted small">Pide a un administrador del proyecto que cree una alerta.</span>
            )
          }
        >
          Vigilan el volumen de errores del proyecto cada minuto, aunque estén repartidos en muchos issues distintos.
        </EmptyState>
      ) : (
        <ul className="al-list">
          {(state.data ?? []).map((a: MetricAlert, i) => (
            <li key={a.id} className={`al-list-row stagger-item${a.enabled ? "" : " is-disabled"}`} style={staggerStyle(i)}>
              <MetricStatusBadge status={a.status} enabled={a.enabled} />
              <div className="al-list-main">
                <Link to={`${base}/metrics/${a.id}`} className="al-list-title">
                  {a.name}
                </Link>
                <span className="muted small">
                  {metricSummary(a)}
                  {a.query.environment && ` · ${a.query.environment}`}
                  {a.query.level && ` · nivel ${a.query.level}`}
                  {a.query.unresolvedOnly && " · pendientes"}
                </span>
              </div>
              <div className="al-list-side">
                <span className="al-value">{formatValue(a.lastValue)}</span>
                <span className="muted small">
                  {a.openIncident ? (
                    <>
                      Incidente desde <RelTime value={a.openIncident.startedAt} />
                    </>
                  ) : a.lastEvaluatedAt ? (
                    <>
                      Evaluada <RelTime value={a.lastEvaluatedAt} />
                    </>
                  ) : (
                    "Pendiente de evaluar"
                  )}
                </span>
                <div className="al-row-actions">
                  {admin && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="text-muted-foreground hover:text-foreground"
                      onClick={() => tester.send(`m${a.id}`, () => alertingApi.testMetricAlert(tester.org, tester.project, a.id))}
                      disabled={tester.testing !== null || !a.actions.length}
                      title={a.actions.length ? "Envía una notificación de prueba" : "La alerta no tiene acciones"}
                      aria-label={`Enviar prueba de ${a.name}`}
                    >
                      {tester.testing === `m${a.id}` ? <Spinner size={13} /> : <Icon name="send" size={13} />} Probar
                    </Button>
                  )}
                  <Link to={`${base}/metrics/${a.id}`} className={buttonVariants({ variant: "ghost", size: "sm", className: "text-muted-foreground hover:text-foreground" })} aria-label={`Incidentes de ${a.name}`}>
                    <Icon name="history" size={13} /> Incidentes
                  </Link>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </LoadSwap>
  );
}

function HistoryList({ ruleFilter }: { ruleFilter?: number }) {
  const { org } = useOrg();
  const { project } = useProject();
  const [page, setPage] = useState(1);
  const [, setParams] = useSearchParams();
  const state = useAsync(() => alertingApi.history(org.slug, project.slug, page, ruleFilter), [org.slug, project.slug, page, ruleFilter]);
  const issueBase = `/${org.slug}/${project.slug}/issues`;

  if (state.error && !state.data) return <ErrorState message={state.error} onRetry={state.reload} />;
  if (!state.data) return <LoadingBlock rows={6} />;
  const d = state.data;
  return (
    <section className="issues-panel reveal-in">
      {ruleFilter && (
        <div className="al-history-filter">
          <Icon name="filter" size={14} /> Mostrando sólo una regla
          {d.results[0] && <strong>{d.results[0].rule.name}</strong>}
          <button type="button" className="link-btn" onClick={() => setParams({ tab: "historial" }, { replace: true })}>
            Ver todas
          </button>
        </div>
      )}
      {d.results.length === 0 ? (
        <EmptyState icon="history" title={ruleFilter ? "Esta regla aún no se ha disparado" : "Sin avisos todavía"}>
          Aquí aparecerá cada vez que una regla se dispare, con el issue que la provocó y si el aviso llegó. Usa «Probar» en una regla para comprobar
          que las notificaciones llegan.
        </EmptyState>
      ) : (
        <div className="table-scroll">
          <table className="data-table al-history">
            <thead>
              <tr>
                <th scope="col">Cuándo</th>
                <th scope="col">Regla</th>
                <th scope="col">Issue</th>
                <th scope="col">Motivo</th>
                <th scope="col">Envío</th>
              </tr>
            </thead>
            <tbody key={`${page}-${ruleFilter ?? "all"}`}>
              {d.results.map((f, i) => (
                <tr key={f.id} className="stagger-item" style={staggerStyle(i)}>
                  <td title={absoluteTime(f.firedAt)}>
                    <RelTime value={f.firedAt} />
                  </td>
                  <td>
                    <Link to={`/${org.slug}/${project.slug}/alerts/rules/${f.rule.id}`} className="link">
                      {f.rule.name}
                    </Link>
                  </td>
                  <td className="al-history-issue">
                    {f.issue ? (
                      <Link to={`${issueBase}/${f.issue.id}`} className="al-issue-link">
                        <span className="al-issue-meta">
                          <LevelBadge level={f.issue.level} />
                          <span className="issue-shortid">{f.issue.shortId}</span>
                          {f.issue.status !== "unresolved" && <StatusPill status={f.issue.status} />}
                        </span>
                        <span className="truncate">{f.issue.title}</span>
                      </Link>
                    ) : (
                      <span className="muted">Issue eliminado</span>
                    )}
                  </td>
                  <td>{f.reasons.map((r) => REASON_SHORT[r] ?? r).join(", ")}</td>
                  <td>
                    {f.notification ? (
                      <span className={`al-delivery is-${f.notification.status}`} title={f.notification.lastError || undefined}>
                        {f.notification.status === "sent" ? "Enviado" : f.notification.status === "failed" ? "Falló" : "En cola"}
                      </span>
                    ) : (
                      <span className="muted small">Sin acciones</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {d.pages > 1 && (
        <nav className="pager" aria-label="Paginación">
          <span className="muted small">
            {formatCount(d.total)} avisos · página {d.page} de {d.pages}
          </span>
          <div className="pager-btns">
            <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
              <Icon name="chevronLeft" size={14} /> Anterior
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={page >= d.pages} onClick={() => setPage(page + 1)}>
              Siguiente <Icon name="chevronRight" size={14} />
            </Button>
          </div>
        </nav>
      )}
    </section>
  );
}
