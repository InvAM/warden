import type { Feature } from "../../features";
import { SourceFrameLink } from "./components";
import { IntegrationsPage } from "./IntegrationsPage";
import { ExternalIssueAction, ExternalIssuesPanel } from "./IssueIntegrations";
import { RepositoriesPage } from "./RepositoriesPage";

export const integrationsFeature: Feature = {
  name: "integrations",
  orgRoutes: [{ path: "settings/integrations", element: <IntegrationsPage /> }],
  orgNav: [{ path: "settings/integrations", label: "Integraciones", order: 900, icon: "link", description: "Conecta GitHub, Jira, Slack y otras herramientas con Warden." }],
  projectRoutes: [{ path: "settings/repositories", element: <RepositoriesPage /> }],
  projectNav: [{ path: "settings/repositories", label: "Repositorios", order: 900, group: "settings", icon: "folderGit", description: "Repositorios de código vinculados para enlazar errores con commits." }],
  issueMoreActions: [(props) => <ExternalIssueAction {...props} />],
  issuePanels: [(props) => <ExternalIssuesPanel {...props} />],
  frameLinks: [(props) => <SourceFrameLink {...props} />],
};
