// Typed client for the privacy feature (docs/features/privacy.md).
import { request } from "../../api";

export interface CustomRule {
  id: string;
  name: string;
  pattern: string;
  replacement: string;
  enabled: boolean;
}

export interface DataKind {
  id: string;
  label: string;
  supportsEnvironment: boolean;
  supportsUser: boolean;
}

export interface PrivacyToggles {
  scrubEmails: boolean;
  scrubCards: boolean;
  scrubPhones: boolean;
  scrubRuc: boolean;
  scrubDni: boolean;
  scrubIpAddresses: boolean;
  scrubUserFields: boolean;
  scrubDenylist: boolean;
}

export type ToggleKey = keyof PrivacyToggles;

export interface PrivacySettings extends PrivacyToggles {
  denylist: string[];
  customRules: CustomRule[];
  /** null = global maximum. */
  retentionDays: number | null;
  effectiveRetentionDays: number;
  maxRetentionDays: number;
  defaultDenylist: string[];
  limits: { maxCustomRules: number; maxPatternLength: number; maxDenylist: number; maxTestText: number };
  dataKinds: DataKind[];
  updatedAt: string | null;
  canEdit: boolean;
}

export type PrivacyInput = Partial<PrivacyToggles> & {
  denylist?: string[];
  customRules?: Partial<CustomRule>[];
  retentionDays?: number | null;
};

export interface TestResult {
  result: string;
  total: number;
  matches: { rule: string; label: string; count: number }[];
}

export interface PrivacyStats {
  days: number;
  total: number;
  byRule: Record<string, number>;
  series: { date: string; count: number }[];
  rules: { id: string; label: string }[];
}

export type PurgeStatus = "pending" | "running" | "done" | "failed";

export interface PurgeJob {
  id: number;
  status: PurgeStatus;
  from: string;
  to: string;
  environment: string | null;
  kinds: string[];
  eraseUser: boolean;
  userId: string | null;
  counts: Record<string, number>;
  total: number;
  error: string | null;
  requestedBy: { id: number; email: string; name: string } | null;
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
}

export interface PurgeInput {
  from: string;
  to: string;
  environment?: string;
  kinds?: string[];
  userId?: string;
  confirm: string;
}

const e = encodeURIComponent;
const base = (org: string, project: string) => `/api/orgs/${e(org)}/projects/${e(project)}/privacy`;

export const privacyApi = {
  settings: (org: string, project: string) => request<PrivacySettings>("GET", base(org, project)),
  save: (org: string, project: string, body: PrivacyInput) => request<PrivacySettings>("PATCH", base(org, project), { body }),
  test: (org: string, project: string, text: string, settings?: PrivacyInput) =>
    request<TestResult>("POST", `${base(org, project)}/test`, { body: settings ? { text, settings } : { text } }),
  stats: (org: string, project: string, days = 30) => request<PrivacyStats>("GET", `${base(org, project)}/stats?days=${days}`),
  purges: (org: string, project: string) => request<{ results: PurgeJob[] }>("GET", `${base(org, project)}/purges`),
  createPurge: (org: string, project: string, body: PurgeInput) => request<PurgeJob>("POST", `${base(org, project)}/purges`, { body }),
};
