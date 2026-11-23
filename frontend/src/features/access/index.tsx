import type { Feature } from "../../features";
import { TeamsPage } from "./TeamsPage";
import { TeamDetailPage } from "./TeamDetailPage";
import { SecurityPage } from "./SecurityPage";
import { AuditLogPage } from "./AuditLogPage";
import { ToAdminPanel } from "./AdminPanel";
import "./access.css";
import "./platform.css";
import "./console.css";

export { OrgSettingsNav } from "./OrgSettingsNav";
export { ProjectTeamsSection } from "./ProjectTeamsSection";
export { SsoLogin } from "./SsoLogin";
export { TransferProjectDialog } from "./TransferProjectDialog";
export { AdminPanelPage } from "./AdminPanel";

export const accessFeature: Feature = {
  name: "access",
  orgRoutes: [
    { path: "settings/teams", element: <TeamsPage /> },
    { path: "settings/teams/:team", element: <TeamDetailPage /> },
    { path: "settings/security", element: <SecurityPage /> },
    { path: "settings/audit", element: <AuditLogPage /> },
    { path: "plataforma", element: <ToAdminPanel /> },
  ],
  orgNav: [
    {
      path: "plataforma",
      label: "Administración",
      icon: "shieldCheck",
      order: 900,
      platformOnly: true,
      description: "Panel de administración de Pattern: organizaciones de clientes, personas, proyectos y transferencias.",
    },
  ],
};
