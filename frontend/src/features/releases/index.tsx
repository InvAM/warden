import type { Feature } from "../../features";
import { DebugFilesPage } from "./DebugFilesPage";
import { ResolveNextReleaseAction, SuspectCommitsPanel, SymbolicationSection } from "./IssueExtensions";
import { ReleaseDetailPage } from "./ReleaseDetailPage";
import { ReleasesPage } from "./ReleasesPage";
import { TokensPage } from "./TokensPage";

export { RELEASE_SECTIONS } from "./ReleaseDetailPage";

/** Releases, artifacts (source maps / debug files), API tokens and the issue/event extensions. */
export const releasesFeature: Feature = {
  name: "releases",
  orgRoutes: [{ path: "settings/tokens", element: <TokensPage /> }],
  projectRoutes: [
    { path: "releases", element: <ReleasesPage /> },
    { path: "releases/:version", element: <ReleaseDetailPage /> },
    { path: "debug-files", element: <DebugFilesPage /> },
  ],
  projectNav: [{ path: "releases", label: "Releases", order: 100, group: "delivery", icon: "rocket", description: "Cada versión publicada: qué errores trajo y cuáles corrigió." }],
  issueMoreActions: [(props) => <ResolveNextReleaseAction {...props} />],
  issuePanels: [(props) => <SuspectCommitsPanel {...props} />],
  eventSections: [(props) => <SymbolicationSection {...props} />],
};
