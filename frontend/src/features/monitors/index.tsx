import type { Feature } from "../../features";
import { CronListPage } from "./CronList";
import { CronDetailPage } from "./CronDetail";
import { CronNewPage } from "./CronEditor";
import { UptimeListPage } from "./UptimeList";
import { UptimeDetailPage } from "./UptimeDetail";
import { UptimeNewPage } from "./UptimeEditor";

/** Cron monitors (Sentry check-ins) and uptime monitors, under each project. */
export const monitorsFeature: Feature = {
  name: "monitors",
  projectRoutes: [
    { path: "crons", element: <CronListPage /> },
    { path: "crons/new", element: <CronNewPage /> },
    { path: "crons/:slug", element: <CronDetailPage /> },
    { path: "uptime", element: <UptimeListPage /> },
    { path: "uptime/new", element: <UptimeNewPage /> },
    { path: "uptime/:id", element: <UptimeDetailPage /> },
  ],
  projectNav: [
    { path: "crons", label: "Crons", order: 310, group: "infra", icon: "calendarClock", description: "Tareas programadas: avisa si una no corrió a tiempo o falló." },
    { path: "uptime", label: "Uptime", order: 300, group: "infra", icon: "pulse", description: "Revisa cada minuto que tus sitios respondan." },
  ],
};
