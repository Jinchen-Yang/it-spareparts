import { shopUrl, unifiedMode } from "../deployment.ts";

let csrfToken: string | null = null;
let mainSession: string | null | undefined;
let sessionGeneration = 0;
let unauthorizedHandler: (() => void) | null = null;
export interface ApiMutation { path: string; method: string }
const mutationListeners = new Set<(event: ApiMutation) => void>();
const expiredListeners = new Set<() => void>();
export function onApiSessionExpired(listener: () => void) {
  expiredListeners.add(listener);
  return () => { expiredListeners.delete(listener); };
}
export function onApiMutation(listener: (event: ApiMutation) => void) {
  mutationListeners.add(listener);
  return () => { mutationListeners.delete(listener); };
}

export function setCsrfToken(token: string | null) {
  if (csrfToken !== token) sessionGeneration += 1;
  csrfToken = token;
}

export function onUnauthorized(handler: (() => void) | null) {
  unauthorizedHandler = handler;
}

// 仅用主站令牌识别标签页是否换人。商城 API 始终使用自己的 Cookie 和 CSRF。
export function bindMainSession(token: string | null) {
  mainSession = token;
  sessionGeneration += 1;
}

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

function errorMessage(payload: unknown, status: number): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = payload.detail;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail === "object" && "message" in detail && typeof detail.message === "string") return detail.message;
    if (Array.isArray(detail)) {
      const messages = detail.map((entry: unknown) => {
        if (entry && typeof entry === "object" && "msg" in entry && typeof entry.msg === "string") return entry.msg;
        return "请检查填写内容";
      });
      return `提交内容不符合要求：${messages.join("；")}`;
    }
  }
  if (status === 401) return "登录已失效，请重新登录";
  if (status === 403) return "没有权限执行此操作，请重新登录后重试";
  return "操作未完成，请稍后重试";
}

function errorDetail(payload: unknown, status: number): unknown {
  const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : undefined;
  // 后端将云暂停码放在顶层；只保留这一明确契约，其他错误的 detail 结构维持原样。
  if (status === 503 && payload && typeof payload === "object" && "code" in payload && payload.code === "cloud_paused") {
    const reason = "reason_code" in payload ? payload.reason_code : undefined;
    return {
      code: "cloud_paused",
      ...(typeof detail === "string" ? { message: detail } : {}),
      ...(reason === "debt" || reason === "unavailable" || reason === "authentication" ? { reason_code: reason } : {}),
    };
  }
  return detail;
}

export async function request<T>(
  path: string,
  options: { method?: string; body?: unknown; rawBody?: Blob; responseType?: "json" | "blob"; headers?: HeadersInit; signal?: AbortSignal; publicRequest?: boolean; timeoutMs?: number } = {},
): Promise<T> {
  const requestGeneration = sessionGeneration;
  const mainSessionChanged = () => unifiedMode && mainSession !== undefined && localStorage.getItem("token") !== mainSession;
  if (mainSessionChanged()) throw new DOMException("登录账号已变化", "AbortError");
  const method = options.method ?? "GET";
  const headers = new Headers(options.headers);
  const url = shopUrl(path);
  // 首次 /auth/me 尚无校验值。后续读取须与已核验页面属于同一商城会话。
  const checkReadSession = unifiedMode && !options.publicRequest && csrfToken !== null
    && ["GET", "HEAD"].includes(method) && url.startsWith(shopUrl("/api/"));
  headers.set("Accept", "application/json");
  if (options.body !== undefined) headers.set("Content-Type", "application/json");
  if (options.rawBody !== undefined) headers.set("Content-Type", "application/octet-stream");
  if (!["GET", "HEAD"].includes(method) && !options.publicRequest) {
    if (!csrfToken) throw new ApiError(403, "会话校验已失效，请重新登录");
    headers.set("X-CSRF-Token", csrfToken);
  } else if (checkReadSession && csrfToken) {
    headers.set("X-CSRF-Token", csrfToken);
  }

  const controller = new AbortController();
  const abort = () => controller.abort();
  if (options.signal?.aborted) controller.abort();
  options.signal?.addEventListener("abort", abort, { once: true });
  let timedOut = false;
  const timeout = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, options.timeoutMs ?? 15_000);

  const assertCurrent = () => {
    if (controller.signal.aborted || mainSessionChanged() || (!options.publicRequest && requestGeneration !== sessionGeneration)) {
      throw new DOMException("请求已取消或登录账号已变化", "AbortError");
    }
  };
  try {
    const response = await fetch(url, {
      method,
      headers,
      // 合并 PN 的站内 307 仍可跟随，禁止将会话校验值带到站外。
      ...(checkReadSession ? { mode: "same-origin" as const } : {}),
      credentials: "same-origin",
      cache: "no-store",
      body: options.rawBody ?? (options.body === undefined ? undefined : JSON.stringify(options.body)),
      signal: controller.signal,
    });
    assertCurrent();
    if (!response.ok) {
      const payload: unknown = await response.json().catch(() => null);
      assertCurrent();
      if (response.status === 401 && !options.publicRequest) {
        setCsrfToken(null);
        for (const listener of expiredListeners) listener();
        unauthorizedHandler?.();
      }
      throw new ApiError(response.status, errorMessage(payload, response.status), errorDetail(payload, response.status));
    }
    if (!["GET", "HEAD"].includes(method)) {
      for (const listener of mutationListeners) listener({ path: path.split("?")[0], method });
    }
    if (response.status === 204) return undefined as T;
    const result = options.responseType === "blob" ? await response.blob() : await response.json();
    assertCurrent();
    return result as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (options.signal?.aborted || (error instanceof DOMException && error.name === "AbortError" && !timedOut)) throw error;
    if (timedOut) throw new ApiError(0, "请求超时，请重试");
    throw new ApiError(0, "连接失败，请检查网络后重试");
  } finally {
    clearTimeout(timeout);
    options.signal?.removeEventListener("abort", abort);
  }
}
