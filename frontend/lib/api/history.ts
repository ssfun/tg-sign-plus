import { request, pathSegment } from "./http";
import type { SignTaskRunSummary } from "./run-summary";

export interface SignTaskFlowItem {
  ts: string;
  level: "info" | "warning" | "error" | "success" | string;
  stage: "task" | "session" | "preheat" | "action" | "message" | "result" | string;
  event: string;
  text: string;
  meta?: Record<string, string | number | boolean | null>;
  text_visible?: boolean;
}

export interface SignTaskDiagnosticCheck {
  id: string;
  label: string;
  status: "pass" | "warn" | "fail" | "skip" | "unknown" | string;
  detail?: string;
}

export interface SignTaskDiagnostics {
  status: "pass" | "warn" | "fail" | "unknown" | string;
  summary: string;
  checks: SignTaskDiagnosticCheck[];
  milestones: Record<string, string | number | boolean | null>;
}

export interface SignTaskHistoryItem {
  id?: number;
  time: string;
  success: boolean;
  message?: string;
  flow_logs?: string[];
  flow_items?: SignTaskFlowItem[];
  flow_event_counts?: Record<string, number>;
  flow_truncated?: boolean;
  flow_line_count?: number;
  run_summary?: SignTaskRunSummary;
  diagnostics?: SignTaskDiagnostics;
}

export interface EventEngineDiagnosticRun {
  status: "pass" | "warn" | "fail" | "stale" | "missing" | "unknown" | string;
  success: boolean;
  time: string;
  age_hours?: number | null;
  fresh: boolean;
  message?: string;
  event_counts: Record<string, number>;
  run_summary: Partial<SignTaskRunSummary>;
  diagnostics: SignTaskDiagnostics;
}

export interface EventEngineDiagnosticConfigCheck {
  id: string;
  label: string;
  status: "pass" | "warn" | "fail" | "missing" | "unknown" | string;
  detail?: string;
}

export interface EventEngineDiagnosticTask {
  task_name: string;
  account_name: string;
  engine: string;
  status: "pass" | "warn" | "fail" | "stale" | "missing" | "unknown" | string;
  config_status: "pass" | "warn" | "fail" | "missing" | "unknown" | string;
  config_checks: EventEngineDiagnosticConfigCheck[];
  run_status: string;
  latest_time?: string;
  latest_event_counts: Record<string, number>;
  latest_run_summary: Partial<SignTaskRunSummary>;
  latest_summary: string;
  runs: EventEngineDiagnosticRun[];
}

export interface EventEngineDiagnosticTarget {
  id: string;
  label: string;
  status: string;
  summary: string;
  tasks: EventEngineDiagnosticTask[];
}

export interface EventEngineDiagnosticReport {
  status: "pass" | "warn" | "fail" | "missing" | "unknown" | string;
  generated_at: string;
  max_age_hours?: number | null;
  task_count: number;
  targets: EventEngineDiagnosticTarget[];
  source?: Record<string, string | number | boolean | null>;
  hint?: string | null;
}

const buildEventEngineReportQuery = (options?: {
  accountName?: string;
  historyLimit?: number;
  maxAgeHours?: number;
}) => {
  const params = new URLSearchParams();
  if (options?.accountName) params.append("account_name", options.accountName);
  if (options?.historyLimit !== undefined) params.append("history_limit", String(options.historyLimit));
  if (options?.maxAgeHours !== undefined) params.append("max_age_hours", String(options.maxAgeHours));
  const query = params.toString();
  return query ? `?${query}` : "";
};

export const getEventEngineReport = (options?: {
  accountName?: string;
  historyLimit?: number;
  maxAgeHours?: number;
}) =>
  request<EventEngineDiagnosticReport>(
    `/sign-tasks/event-engine/report${buildEventEngineReportQuery(options)}`
  );

export const getCanaryReport = (options?: {
  accountName?: string;
  historyLimit?: number;
  maxAgeHours?: number;
}) =>
  request<EventEngineDiagnosticReport>(
    `/sign-tasks/canary/report${buildEventEngineReportQuery(options)}`
  );

export const getSignTaskHistory = (
  name: string,
  accountName: string,
  limit: number = 20,
  signal?: AbortSignal
) => {
  const params = new URLSearchParams();
  params.append("account_name", accountName);
  params.append("limit", String(limit));
  return request<SignTaskHistoryItem[]>(
    `/sign-tasks/${pathSegment(name)}/history?${params.toString()}`,
    { signal }
  );
};

export const getSignTaskHistoryState = (name: string, accountName: string, signal?: AbortSignal) =>
  request<{ revision: string; running: boolean }>(
    `/sign-tasks/${pathSegment(name)}/history/state?account_name=${encodeURIComponent(accountName)}`,
    { signal }
  );
