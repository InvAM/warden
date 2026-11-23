import type { Feature } from "../../features";
import { PrivacyPage } from "./PrivacyPage";

/** Server-side PII scrubbing, per-project retention and purges (docs/features/privacy.md). */
export const privacyFeature: Feature = {
  name: "privacy",
  projectRoutes: [{ path: "privacy", element: <PrivacyPage /> }],
  projectNav: [{ path: "privacy", label: "Privacidad", order: 910, group: "settings", icon: "shieldCheck", description: "Qué datos personales se ocultan o se borran antes de guardarse." }],
};
