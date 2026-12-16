import { request, pathSegment } from "./http";

// ============ 配置管理 ============

export const listConfigTasks = () =>
  request<{ sign_tasks: string[]; total: number }>("/config/tasks");

export const exportSignTask = (taskName: string, accountName?: string) => {
  const params = new URLSearchParams();
  if (accountName) params.append("account_name", accountName);
  const url = `/config/export/sign/${pathSegment(taskName)}${params.toString() ? `?${params.toString()}` : ""}`;
  return request<string>(url, {
    headers: {
      Accept: "text/plain",
    },
  });
};

export const importSignTask = (
  configJson: string,
  taskName?: string,
  accountName?: string
) =>
  request<{ success: boolean; task_name: string; message: string }>("/config/import/sign", {
    method: "POST",
    body: JSON.stringify({ config_json: configJson, task_name: taskName, account_name: accountName }),
  });

export const exportAllConfigs = () =>
  request<Record<string, unknown>>("/config/export/all");

export const importAllConfigs = (configJson: string, overwrite = false) =>
  request<{
    signs_imported: number;
    signs_skipped: number;
    errors: string[];
    message: string;
  }>("/config/import/all", {
    method: "POST",
    body: JSON.stringify({ config_json: configJson, overwrite }),
  });

export const deleteSignConfig = (taskName: string, accountName?: string) => {
  const params = new URLSearchParams();
  if (accountName) params.append("account_name", accountName);
  const url = `/config/sign/${pathSegment(taskName)}${params.toString() ? `?${params.toString()}` : ""}`;
  return request<{ success: boolean; message: string }>(url, {
    method: "DELETE",
  });
};


// ============ 用户设置 ============

export const changePassword = (oldPassword: string, newPassword: string) =>
  request<{ success: boolean; message: string }>("/user/password", {
    method: "PUT",
    body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
  });

export const getTOTPStatus = () =>
  request<{ enabled: boolean; secret?: string }>("/user/totp/status");

export const setupTOTP = () =>
  request<{ enabled: boolean; secret: string }>("/user/totp/setup", {
    method: "POST",
  });

export const enableTOTP = (totpCode: string) =>
  request<{ success: boolean; message: string }>("/user/totp/enable", {
    method: "POST",
    body: JSON.stringify({ totp_code: totpCode }),
  });

export const disableTOTP = (totpCode: string) =>
  request<{ success: boolean; message: string }>("/user/totp/disable", {
    method: "POST",
    body: JSON.stringify({ totp_code: totpCode }),
  });

export const changeUsername = (newUsername: string, password: string) =>
  request<ChangeUsernameResponse>("/user/username", {
    method: "PUT",
    body: JSON.stringify({ new_username: newUsername, password: password }),
  });

// ============ AI 配置 ============

export interface AIConfig {
  has_config: boolean;
  base_url?: string;
  model?: string;
  api_key_masked?: string;
}

export interface ChangeUsernameResponse {
  success: boolean;
  message: string;
  access_token?: string;
}

export interface AITestResult {
  success: boolean;
  message: string;
  model_used?: string;
}

export const getAIConfig = () =>
  request<AIConfig>("/config/ai");

export const saveAIConfig = (
  config: { api_key?: string; base_url?: string; model?: string }
) =>
  request<{ success: boolean; message: string }>("/config/ai", {
    method: "POST",
    body: JSON.stringify(config),
  });

export const testAIConnection = () =>
  request<AITestResult>("/config/ai/test", {
    method: "POST",
  });

export const deleteAIConfig = () =>
  request<{ success: boolean; message: string }>("/config/ai", {
    method: "DELETE",
  });

// ============ 全局设置 ============

export interface GlobalSettings {
  sign_interval?: number | null;  // null 表示随机 1-120 秒
  log_retention_days?: number;    // 日志保留天数，默认 7
  data_dir?: string | null;
}

export const getGlobalSettings = () =>
  request<GlobalSettings>("/config/settings");

export const saveGlobalSettings = (settings: GlobalSettings) =>
  request<{ success: boolean; message: string }>("/config/settings", {
    method: "POST",
    body: JSON.stringify(settings),
  });

// ============ Telegram API 配置 ============

export interface TelegramConfig {
  api_id: string;
  api_hash_masked?: string | null;
  has_api_hash: boolean;
  is_custom: boolean;
  default_api_id: string;
  default_api_hash_masked?: string | null;
}

export const getTelegramConfig = () =>
  request<TelegramConfig>("/config/telegram");

export const saveTelegramConfig = (
  config: { api_id: string; api_hash: string }
) =>
  request<{ success: boolean; message: string }>("/config/telegram", {
    method: "POST",
    body: JSON.stringify(config),
  });

export const resetTelegramConfig = () =>
  request<{ success: boolean; message: string }>("/config/telegram", {
    method: "DELETE",
  });
