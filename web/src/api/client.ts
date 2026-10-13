// API 客户端：类型由 OpenAPI 生成（npm run gen:api），不手写字段。
// Access Token 只放内存；Refresh Token 在 HttpOnly Cookie 里，脚本读不到。
// 401 时自动用 Cookie 换一次新 token 再重试；还失败就回登录页。
import createClient from "openapi-fetch";
import type { paths } from "./schema";

let accessToken: string | null = null;
let refreshing: Promise<boolean> | null = null;
let onUnauthorized: () => void = () => {};

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

export function hasAccessToken(): boolean {
  return accessToken !== null;
}

export function setUnauthorizedHandler(handler: () => void): void {
  onUnauthorized = handler;
}

export async function refreshAccessToken(): Promise<boolean> {
  refreshing ??= (async () => {
    try {
      const res = await fetch("/api/auth/refresh", { method: "POST", credentials: "same-origin" });
      if (!res.ok) return false;
      accessToken = (await res.json()).access_token;
      return true;
    } catch {
      return false;
    } finally {
      setTimeout(() => (refreshing = null), 0);
    }
  })();
  return refreshing;
}

const NO_RETRY = ["/api/auth/login", "/api/auth/refresh", "/api/auth/mfa/verify", "/api/auth/invitation/accept"];

async function authFetch(input: Request): Promise<Response> {
  const retry = input.clone();
  if (accessToken) input.headers.set("Authorization", `Bearer ${accessToken}`);
  const res = await fetch(input);
  if (res.status !== 401 || NO_RETRY.some((p) => input.url.includes(p))) return res;
  if (await refreshAccessToken()) {
    retry.headers.set("Authorization", `Bearer ${accessToken}`);
    const again = await fetch(retry);
    if (again.status !== 401) return again;
  }
  accessToken = null;
  onUnauthorized();
  return res;
}

export const api = createClient<paths>({ baseUrl: "", fetch: authFetch, credentials: "same-origin" });

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public detail: unknown = null,
  ) {
    super(message);
  }
}

interface ErrorBody {
  code?: string;
  message?: string;
  detail?: unknown;
}

/** 统一取结果：错误转成 ApiError（带后端的中文 message 与 code），调用方只关心成功路径。 */
export async function unwrap<T>(p: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  let r;
  try {
    r = await p;
  } catch {
    throw new ApiError(0, "NETWORK", "网络连接失败，请检查网络后重试");
  }
  if (r.error !== undefined || !r.response.ok) {
    const body = (r.error ?? {}) as ErrorBody;
    throw new ApiError(r.response.status, body.code ?? "HTTP_" + r.response.status, body.message ?? "请求失败", body.detail);
  }
  return r.data as T;
}

export type Schemas = import("./schema").components["schemas"];
