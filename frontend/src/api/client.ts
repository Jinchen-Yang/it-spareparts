let csrfToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

export function setCsrfToken(token: string | null) {
  csrfToken = token;
}

export function onUnauthorized(handler: (() => void) | null) {
  unauthorizedHandler = handler;
}

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function errorMessage(payload: unknown, status: number): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = payload.detail;
    if (typeof detail === "string") return detail;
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

export async function request<T>(
  path: string,
  options: { method?: string; body?: unknown; headers?: HeadersInit; signal?: AbortSignal; publicRequest?: boolean; timeoutMs?: number } = {},
): Promise<T> {
  const method = options.method ?? "GET";
  const headers = new Headers(options.headers);
  headers.set("Accept", "application/json");
  if (options.body !== undefined) headers.set("Content-Type", "application/json");
  if (!["GET", "HEAD"].includes(method) && !options.publicRequest) {
    if (!csrfToken) throw new ApiError(403, "会话校验已失效，请重新登录");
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

  try {
    const response = await fetch(path, {
      method,
      headers,
      credentials: "same-origin",
      cache: "no-store",
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: controller.signal,
    });
    if (!response.ok) {
      const payload: unknown = await response.json().catch(() => null);
      if (response.status === 401 && !options.publicRequest) {
        setCsrfToken(null);
        unauthorizedHandler?.();
      }
      throw new ApiError(response.status, errorMessage(payload, response.status));
    }
    if (response.status === 204) return undefined as T;
    return await response.json() as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (options.signal?.aborted) throw error;
    if (timedOut) throw new ApiError(0, "请求超时，请重试");
    throw new ApiError(0, "连接失败，请检查网络后重试");
  } finally {
    clearTimeout(timeout);
    options.signal?.removeEventListener("abort", abort);
  }
}
