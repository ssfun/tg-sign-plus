import type { Schema } from "./generated";
import type { SignTaskRunSummary } from "./run-summary";
import { getToken } from "../auth";
import { API_BASE, request, pathSegment } from "./http";

// ============ 账号管理（重构版）============

export type LoginStartRequest = Schema["LoginStartRequest"];
export type LoginStartResponse = Schema["LoginStartResponse"];
export type LoginVerifyRequest = Schema["LoginVerifyRequest"];
export type LoginVerifyResponse = Schema["LoginVerifyResponse"];
export type QrLoginStartRequest = Schema["QrLoginStartRequest"];
export type QrLoginStartResponse = Schema["QrLoginStartResponse"];
export type QrLoginStatusResponse = Schema["QrLoginStatusResponse"];
export type QrLoginCancelResponse = Schema["QrLoginCancelResponse"];
export type QrLoginPasswordRequest = Schema["QrLoginPasswordRequest"];
export type QrLoginPasswordResponse = Schema["QrLoginPasswordResponse"];
export type AccountStatusCheckRequest = Schema["AccountStatusCheckRequest"];
export type AccountStatusItem = Schema["AccountStatusItem"];
export type AccountStatusCheckResponse = Schema["AccountStatusCheckResponse"];
export type AccountInfo = Schema["AccountInfo"] & Partial<Pick<Schema["ListedAccount"], "task_count">>;

export const startAccountLogin = (data: LoginStartRequest) =>
  request<LoginStartResponse>("/accounts/login/start", {
    method: "POST",
    body: JSON.stringify(data),
    signal: AbortSignal.timeout(35000),
  });

export const verifyAccountLogin = (data: LoginVerifyRequest) =>
  request<LoginVerifyResponse>("/accounts/login/verify", {
    method: "POST",
    body: JSON.stringify(data),
    signal: AbortSignal.timeout(35000),
  });

export const cancelAccountLogin = (data: Pick<LoginVerifyRequest, "account_name" | "phone_number" | "phone_code_hash">) =>
  request<{ cancelled: boolean }>("/accounts/login/cancel", {
    method: "POST", body: JSON.stringify(data), keepalive: true,
    signal: AbortSignal.timeout(35000),
  });

export const listAccounts = () =>
  request<Schema["AccountListResponse"]>("/accounts");

export const checkAccountsStatus = (data: AccountStatusCheckRequest) =>
  request<AccountStatusCheckResponse>("/accounts/status/check", {
    method: "POST",
    body: JSON.stringify(data),
  });

export const deleteAccount = (accountName: string) =>
  request<{ success: boolean; message: string }>(`/accounts/${pathSegment(accountName)}`, {
    method: "DELETE",
  });

export const checkAccountExists = (accountName: string) =>
  request<{ exists: boolean; account_name: string }>(`/accounts/${pathSegment(accountName)}/exists`);

export const updateAccount = (
  accountName: string,
  data: { remark?: string | null; proxy?: string | null; chat_cache_ttl_minutes?: number | null }
) =>
  request<{ success: boolean; message: string; account?: AccountInfo | null }>(`/accounts/${pathSegment(accountName)}`, {
    method: "PATCH",
    body: JSON.stringify(data),
  });

export const startQrLogin = (data: QrLoginStartRequest) =>
  request<QrLoginStartResponse>("/accounts/qr/start", {
    method: "POST",
    body: JSON.stringify(data),
  });

export const getQrLoginStatus = (loginId: string, signal?: AbortSignal) =>
  request<QrLoginStatusResponse>(`/accounts/qr/status?login_id=${encodeURIComponent(loginId)}`, { signal });

export const cancelQrLogin = (loginId: string) =>
  request<QrLoginCancelResponse>("/accounts/qr/cancel", {
    method: "POST",
    body: JSON.stringify({ login_id: loginId }),
  });

export const submitQrPassword = (data: QrLoginPasswordRequest) =>
  request<QrLoginPasswordResponse>("/accounts/qr/password", {
    method: "POST",
    body: JSON.stringify(data),
  });

// ============ 账号日志 ============

export interface AccountLog {
  id: number;
  account_name: string;
  task_name: string;
  message: string;
  summary?: string;
  bot_message?: string;
  success: boolean;
  created_at: string;
  flow_event_counts?: Record<string, number>;
  run_summary?: SignTaskRunSummary;
}

export const getAccountLogs = (accountName: string, limit: number = 100, signal?: AbortSignal) =>
  request<AccountLog[]>(`/accounts/${pathSegment(accountName)}/logs?limit=${limit}`, { signal });

export const clearAccountLogs = (accountName: string) =>
  request<{ success: boolean; cleared: number; message: string; code?: string }>(
    `/accounts/${pathSegment(accountName)}/logs/clear`,
    { method: "POST" }
  );

export const exportAccountLogs = async (accountName: string) => {
  const res = await fetch(`${API_BASE}/accounts/${pathSegment(accountName)}/logs/export`, {
    headers: {
      Authorization: `Bearer ${getToken()}`,
    },
    credentials: "include",
    cache: "no-store",
  });
  if (!res.ok) throw new Error("Export failed");
  const blob = await res.blob();
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `logs_${accountName}.txt`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(url);
};
