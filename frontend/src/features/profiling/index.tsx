import type { Feature } from "../../features";
import { ProfilingPage } from "./ProfilingPage";
import { AggregatedFlamegraphPage, ProfileDetailPage } from "./ProfileDetail";

/** Profiling (Sentry `profile` / `profile_chunk` items): slow functions, flame graphs, profiles by transaction or trace. */
export const profilingFeature: Feature = {
  name: "profiling",
  projectRoutes: [
    { path: "profiling", element: <ProfilingPage /> },
    { path: "profiling/flamegraph", element: <AggregatedFlamegraphPage /> },
    { path: "profiling/profiles/:profileId", element: <ProfileDetailPage /> },
  ],
  projectNav: [{ path: "profiling", label: "Profiling", order: 240, group: "monitor", icon: "flame", description: "En qué funciones pasa más tiempo tu código." }],
};
