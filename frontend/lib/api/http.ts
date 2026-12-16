import { redirectToLogin, getToken, refreshAccessToken } from "../auth";
import { CSRF_HEADER_NAME, csrfHeaders } from "../utils";

export const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "/api";

export const pathSegment = (value: string) => encodeURIComponent(value);

const toRecord = (headers?: HeadersInit): Record<string, string> => {
  if (!headers) return {};
  if (headers instanceof Headers) {
    return Object.fromEntries(headers.entries());
  }
  if (Array.isArray(headers)) {
    return Object.fromEntries(headers);
  }
  return headers as Record<string, string>;
};

const buildHeaders = (headers?: HeadersInit, token?: string | null, body?: BodyInit | null, method?: string) => {
  const mergedHeaders: Record<string, string> = {
    ...toRecord(headers),
  };
  if (!mergedHeaders["Content-Type"] && typeof body === "string") {
    mergedHeaders["Content-Type"] = "application/json";
  }
  if (token) {
    mergedHeaders["Authorization"] = `Bearer ${token}`;
  }
  const methodName = (method || "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS", "TRACE"].includes(methodName) && !mergedHeaders[CSRF_HEADER_NAME]) {
    Object.assign(mergedHeaders, csrfHeaders());
  }
  return mergedHeaders;
};

const parseError = async (res: Response) => {
  let errorMessage = "请求失败";
  let errorCode: string | undefined;
  try {
    const errorData = await res.json();
    if (errorData && typeof errorData === "object") {
      errorMessage = errorData.detail || errorData.message || JSON.stringify(errorData);
      errorCode = errorData.code;
    } else {
      errorMessage = JSON.stringify(errorData);
    }
  } catch {
    try {
      errorMessage = await res.text() || "请求失败";
    } catch {
      // ignore
    }
  }
  const err: any = new Error(errorMessage);
  err.status = res.status;
  if (errorCode) {
    err.code = errorCode;
  }
  return err;
};

export async function request<T>(
  path: string,
  options: RequestInit = {},
  allowRefresh: boolean = true
): Promise<T> {
  const currentToken = getToken();
  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: buildHeaders(options.headers, currentToken, options.body, options.method),
    cache: "no-store",
    credentials: "include",
  });

  if (res.status === 401 && currentToken && allowRefresh && !path.startsWith("/auth/refresh") && !path.startsWith("/auth/login") && !path.startsWith("/auth/logout")) {
    const refreshedToken = await refreshAccessToken();
    if (refreshedToken) {
      return request<T>(path, options, false);
    }
    redirectToLogin();
  }

  if (!res.ok) {
    if (res.status === 401 && path.startsWith("/auth/refresh")) {
      redirectToLogin();
    }
    throw await parseError(res);
  }
  if (res.status === 204) {
    return {} as T;
  }
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return res.json();
  }
  return (await res.text()) as T;
}
