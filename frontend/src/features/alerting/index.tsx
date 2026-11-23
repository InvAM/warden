import type { Feature } from "../../features";
import { AlertsPage } from "./AlertsPage";
import { MetricAlertPage } from "./MetricAlertPage";
import { RuleEditorPage } from "./RuleEditor";

export { InboundFiltersSection } from "./InboundFilters";

export const alertingFeature: Feature = {
  name: "alerting",
  projectRoutes: [
    { path: "alerts", element: <AlertsPage /> },
    { path: "alerts/rules/new", element: <RuleEditorPage /> },
    { path: "alerts/rules/:ruleId", element: <RuleEditorPage /> },
    { path: "alerts/metrics/new", element: <MetricAlertPage /> },
    { path: "alerts/metrics/:alertId", element: <MetricAlertPage /> },
  ],
  projectNav: [{ path: "alerts", label: "Alertas", order: 100, group: "delivery", icon: "bell", description: "Reglas que avisan por correo, Slack o webhook cuando algo falla." }],
};
