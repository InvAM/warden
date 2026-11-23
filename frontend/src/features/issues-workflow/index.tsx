/**
 * Issue workflow: assignment, favorites, subscriptions, activity / comments, merge / unmerge, advanced search
 * and saved searches. The header actions are registered through the feature registry; the issues list and the
 * issue page import the remaining pieces directly (see docs/features/issues-workflow.md).
 */
import type { Feature } from "../../features";
import { WorkflowHeaderActions } from "./HeaderActions";
import "./issues-workflow.css";

export { IssueActivity } from "./Activity";
export { IssueFingerprints } from "./Fingerprints";
export { WorkflowBulkActions } from "./BulkActions";
export { IssueQuickViews, IssueSearchBar } from "./SearchBar";
export { IssueRowAssignee, IssueRowBadges } from "./RowBadges";
export type { WorkflowIssueDetail } from "./api";

export const issuesWorkflowFeature: Feature = {
  name: "issues-workflow",
  issueActions: [WorkflowHeaderActions],
};
