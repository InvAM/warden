import type { Feature } from "../../features";
import { EventReplaySection } from "./EventReplaySection";
import { ReplayDetail } from "./ReplayDetail";
import { ReplayList } from "./ReplayList";
import { HeatmapPage } from "./HeatmapPage";
import { ReplaySettingsPage } from "./ReplaySettingsPage";

/** Session replays: list, rrweb player with timeline, opt-in settings (docs/features/replays.md). */
export const replaysFeature: Feature = {
  name: "replays",
  projectRoutes: [
    { path: "replays", element: <ReplayList /> },
    { path: "replays/settings", element: <ReplaySettingsPage /> },
    { path: "heatmaps", element: <HeatmapPage /> },
    { path: "replays/:replayId", element: <ReplayDetail /> },
  ],
  projectNav: [{ path: "replays", label: "Grabaciones", order: 230, group: "monitor", icon: "video", description: "Reproduce lo que el usuario vio en pantalla antes de un error." },
    { path: "heatmaps", label: "Mapas de calor", order: 231, group: "monitor", icon: "flame", description: "Dónde hace clic la gente y hasta dónde baja en cada página." },
  ],
  eventSections: [(props) => <EventReplaySection {...props} />],
};
