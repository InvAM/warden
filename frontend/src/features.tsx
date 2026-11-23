/**
 * Feature registry: each feature module (src/features/<name>/) contributes routes, sidebar entries and
 * issue-detail panels here, so features never need to edit App.tsx, AppShell.tsx or IssueDetail.tsx.
 * Add one import + one spread per feature below.
 */
import type { ReactNode } from "react";
import type { EventDetail, Frame, IssueDetail, OrgSummary, Project } from "./api";
import type { IconName } from "./components/Icon";
import { feedbackFeature } from "./features/feedback";
import { integrationsFeature } from "./features/integrations";
import { alertingFeature } from "./features/alerting";
import { issuesWorkflowFeature } from "./features/issues-workflow";
import { accessFeature } from "./features/access";
import { monitorsFeature } from "./features/monitors";
import { privacyFeature } from "./features/privacy";
import { releasesFeature } from "./features/releases";
import { replaysFeature } from "./features/replays";
import { profilingFeature } from "./features/profiling";
import { performanceFeature } from "./features/performance";
import { traceFeature } from "./features/trace";
import { logsFeature } from "./features/logs";
import { serversFeature } from "./features/servers";

export interface FeatureRoute {
  /** Relative to the parent: `/:org/<path>` for org routes, `/:org/:project/<path>` for project routes. */
  path: string;
  element: ReactNode;
}

/** Sidebar sections for project navigation (see layout/nav.ts). */
export type NavGroup = "monitor" | "infra" | "delivery" | "settings";

export interface FeatureNavItem {
  /** Relative path appended to `/:org` or `/:org/:project` ("" = index). */
  path: string;
  label: string;
  /** Lower first. Issues = 0, project settings = 1000. */
  order?: number;
  /** Project nav only: sidebar section. Defaults to "monitor". */
  group?: NavGroup;
  icon?: IconName;
  /** One plain-Spanish line shown under the page title when the page does not give its own. */
  description?: string;
  /** Org nav only: shown only to people with a platform role (Pattern). */
  platformOnly?: boolean;
}

export interface IssuePanelProps {
  org: OrgSummary;
  project: Project;
  issue: IssueDetail;
  /** Reload the issue (after changing it). */
  reload: () => void;
}

export interface EventSectionProps {
  org: OrgSummary;
  project: Project;
  event: EventDetail;
}

export interface FrameLinkProps {
  org: OrgSummary;
  project: Project;
  frame: Frame;
}

export interface Feature {
  name: string;
  orgRoutes?: FeatureRoute[];
  projectRoutes?: FeatureRoute[];
  orgNav?: FeatureNavItem[];
  projectNav?: FeatureNavItem[];
  /** Header actions next to Resolver / Ignorar. */
  issueActions?: Array<(props: IssuePanelProps) => ReactNode>;
  /** Less frequent issue actions, shown inside the header's "Más acciones" popover. */
  issueMoreActions?: Array<(props: IssuePanelProps) => ReactNode>;
  /** Cards in the issue sidebar, under the charts and tags. */
  issuePanels?: Array<(props: IssuePanelProps) => ReactNode>;
  /** Sections at the end of the event body (before "Agrupación"). */
  eventSections?: Array<(props: EventSectionProps) => ReactNode>;
  /** Small links rendered next to each stack frame (e.g. "Abrir en GitHub"). Return null when not applicable. */
  frameLinks?: Array<(props: FrameLinkProps) => ReactNode>;
}

// One feature per line keeps merges of parallel feature branches conflict-free.
export const FEATURES: Feature[] = [
  issuesWorkflowFeature,
  feedbackFeature,
  integrationsFeature,
  alertingFeature,
  accessFeature,
  monitorsFeature,
  privacyFeature,
  releasesFeature,
  replaysFeature,
  profilingFeature,
  performanceFeature,
  traceFeature,
  logsFeature,
  serversFeature,
];

export const orgRoutes = (): FeatureRoute[] => FEATURES.flatMap((f) => f.orgRoutes ?? []);
export const projectRoutes = (): FeatureRoute[] => FEATURES.flatMap((f) => f.projectRoutes ?? []);
const byOrder = (a: FeatureNavItem, b: FeatureNavItem) => (a.order ?? 500) - (b.order ?? 500);
export const orgNav = (): FeatureNavItem[] => FEATURES.flatMap((f) => f.orgNav ?? []).sort(byOrder);
export const projectNav = (): FeatureNavItem[] => FEATURES.flatMap((f) => f.projectNav ?? []).sort(byOrder);
export const issueActions = () => FEATURES.flatMap((f) => f.issueActions ?? []);
export const issueMoreActions = () => FEATURES.flatMap((f) => f.issueMoreActions ?? []);
export const issuePanels = () => FEATURES.flatMap((f) => f.issuePanels ?? []);
export const eventSections = () => FEATURES.flatMap((f) => f.eventSections ?? []);
export const frameLinks = () => FEATURES.flatMap((f) => f.frameLinks ?? []);
