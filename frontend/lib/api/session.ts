import type { Schema } from "./generated";
import { request } from "./http";

// ============ 认证 ============

export const login = (payload: Schema["LoginRequest"]) =>
  request<Schema["TokenResponse"]>("/auth/login", {
    method: "POST",
    body: JSON.stringify(payload),
  }, false);

export const getMe = () =>
  request<Schema["UserOut"]>("/auth/me");

export const resetTOTP = (payload: { username: string; password: string }) =>
  request<{ success: boolean; message: string }>("/auth/reset-totp", {
    method: "POST",
    body: JSON.stringify(payload),
  }, false);
