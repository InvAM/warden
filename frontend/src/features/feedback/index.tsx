import type { Feature } from "../../features";
import { FeedbackPage } from "./FeedbackPage";
import { IssueFeedbackPanel } from "./IssueFeedbackPanel";

export const feedbackFeature: Feature = {
  name: "feedback",
  projectRoutes: [{ path: "feedback", element: <FeedbackPage /> }],
  projectNav: [{ path: "feedback", label: "Feedback", order: 260, group: "monitor", icon: "messageText", description: "Lo que los usuarios escribieron desde la app al ver un error." }],
  issuePanels: [(props) => <IssueFeedbackPanel {...props} />],
};
