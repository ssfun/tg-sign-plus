import type { Schema } from "./generated";
import { request, pathSegment } from "./http";
import type { SignTaskRunSummary, LastRunInfo } from "./run-summary";

export type SignTaskAction = Schema["SignTaskAction"];
export type SignTaskChat = Schema["ChatConfig"];
type ExecutionMode = "fixed" | "range";
export type SignTask = Omit<Schema["SignTaskOut"], "chats" | "last_run" | "execution_mode"> & {
  chats: SignTaskChat[];
  last_run?: LastRunInfo | null;
  execution_mode?: ExecutionMode | null;
};
export type CreateSignTaskRequest = Schema["SignTaskCreate"] & { execution_mode?: ExecutionMode };
export type UpdateSignTaskRequest = Schema["SignTaskUpdate"] & { execution_mode?: ExecutionMode };
export type ChatInfo = Schema["ChatOut"];
export type ChatSearchResponse = Schema["ChatSearchResponse"];
export type ChatCacheResponse = Schema["ChatCacheResponse"];
export type SchedulerSignTaskStatus = Schema["SchedulerSignTaskStatus"];
export type SchedulerStatus = Schema["SchedulerStatusOut"];

export async function listSignTasks(accountName?: string, forceRefresh?: boolean, signal?: AbortSignal): Promise<SignTask[]> {
  const params = new URLSearchParams();
  if (accountName) params.append('account_name', accountName);
  if (forceRefresh) params.append('force_refresh', 'true');
  const url = `/sign-tasks${params.toString() ? `?${params.toString()}` : ''}`;
  return request<SignTask[]>(url, { signal });
}

export const getSignTask = (name: string, accountName?: string) => {
  const params = new URLSearchParams();
  if (accountName) params.append("account_name", accountName);
  const url = `/sign-tasks/${pathSegment(name)}${params.toString() ? `?${params.toString()}` : ""}`;
  return request<SignTask>(url);
};

export const createSignTask = (data: CreateSignTaskRequest) =>
  request<SignTask>("/sign-tasks", {
    method: "POST",
    body: JSON.stringify(data),
  });

export const updateSignTask = (name: string, data: UpdateSignTaskRequest, accountName?: string) => {
  const params = new URLSearchParams();
  if (accountName) params.append("account_name", accountName);
  return request<SignTask>(`/sign-tasks/${pathSegment(name)}${params.toString() ? `?${params.toString()}` : ""}`, {
    method: "PUT",
    body: JSON.stringify(data),
  });
};

export const deleteSignTask = (name: string, accountName?: string) => {
  const params = new URLSearchParams();
  if (accountName) params.append("account_name", accountName);
  return request<{ ok: boolean }>(`/sign-tasks/${pathSegment(name)}${params.toString() ? `?${params.toString()}` : ""}`, {
    method: "DELETE",
  });
};

export const setSignTaskEnabled = (name: string, accountName: string, enabled: boolean) =>
  request<SignTask>(`/sign-tasks/${pathSegment(name)}/enabled`, {
    method: "PATCH",
    body: JSON.stringify({ account_name: accountName, enabled }),
  });

export const runSignTask = (name: string, accountName: string) => {
  const params = new URLSearchParams({ account_name: accountName });
  return request<{ success: boolean; output: string; error: string; run_summary?: SignTaskRunSummary; started: boolean; code: string }>(`/sign-tasks/${pathSegment(name)}/run?${params.toString()}`, {
    method: "POST",
  });
};

export const getSignTaskStatus = (name: string, accountName: string, signal?: AbortSignal) =>
  request<{ running: boolean; history_pending?: boolean }>(`/sign-tasks/${pathSegment(name)}/status?${new URLSearchParams({ account_name: accountName })}`, { signal });

export const getAccountChats = (
  accountName: string,
  options?: { forceRefresh?: boolean; autoRefreshIfExpired?: boolean; ensureExists?: boolean; includeItems?: boolean },
  signal?: AbortSignal
) => {
  const params = new URLSearchParams();
  if (options?.forceRefresh) params.append("force_refresh", "true");
  if (options?.autoRefreshIfExpired) params.append("auto_refresh_if_expired", "true");
  if (options?.ensureExists) params.append("ensure_exists", "true");
  if (options?.includeItems === false) params.append("include_items", "false");
  const query = params.toString();
  return request<ChatCacheResponse>(`/sign-tasks/chats/${pathSegment(accountName)}${query ? `?${query}` : ""}`, { signal });
};

export const refreshAccountChats = (accountName: string, includeItems = true, signal?: AbortSignal) =>
  request<ChatCacheResponse>(`/sign-tasks/chats/${pathSegment(accountName)}/refresh?include_items=${includeItems}`, {
    method: "POST",
    signal,
  });

export const getAccountChatCacheMeta = (accountName: string) =>
  request<Pick<ChatCacheResponse, "last_cached_at" | "cache_ttl_minutes" | "expired" | "count"> & { account_name: string }>(`/sign-tasks/chats/${pathSegment(accountName)}/meta`);

export const searchAccountChats = (
  accountName: string,
  query: string,
  limit: number = 50,
  offset: number = 0,
  signal?: AbortSignal
) => {
  const params = new URLSearchParams();
  params.append("q", query);
  params.append("limit", String(limit));
  params.append("offset", String(offset));
  return request<ChatSearchResponse>(`/sign-tasks/chats/${pathSegment(accountName)}/search?${params.toString()}`, { signal });
};

export const getSignTaskLogs = (name: string, accountName?: string) => {
    const params = new URLSearchParams();
    if (accountName) params.append("account_name", accountName);
    const url = `/sign-tasks/${pathSegment(name)}/logs${params.toString() ? `?${params.toString()}` : ""}`;
    return request<string[]>(url);
};

export const getSchedulerStatus = (accountName?: string, signal?: AbortSignal) => {
  const params = new URLSearchParams();
  if (accountName) params.append("account_name", accountName);
  return request<SchedulerStatus>(`/sign-tasks/scheduler/status${params.toString() ? `?${params.toString()}` : ""}`, { signal });
};
