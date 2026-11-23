import type { Feature } from "../../features";
import { AlertsPage } from "./AlertsPage";
import { HostPage } from "./HostPage";
import { ProjectServerPage } from "./ProjectServerPage";
import { ServersPage } from "./ServersPage";

/** Server metrics sent by warden-agent (docs/features/servers.md): the organization's servers and each project's
 * share of them. */
export const serversFeature: Feature = {
  name: "servers",
  orgRoutes: [
    { path: "servers", element: <ServersPage /> },
    { path: "servers/alerts", element: <AlertsPage /> },
    { path: "servers/:hostId", element: <HostPage /> },
  ],
  orgNav: [{ path: "servers", label: "Servidores", order: 100, icon: "server", description: "Salud de cada servidor: CPU, memoria, disco y consumo por proyecto." }],
  projectRoutes: [{ path: "server", element: <ProjectServerPage /> }],
  projectNav: [{ path: "server", label: "Servidor", order: 290, group: "infra", icon: "server", description: "Cuántos recursos consume este proyecto en sus servidores." }],
};
