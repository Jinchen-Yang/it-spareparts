/** 页面使用的真实接口在此登记；npm run api-contract 从登记结果生成文档。 */
export interface EndpointSpec {
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  path: string;
  summary: string;
  pages: string[];
  request?: string;
  response?: string;
  notes?: string;
}

export const CONTRACT: EndpointSpec[] = [];

function endpoint<Args extends unknown[], Result>(
  spec: EndpointSpec,
  implementation: (...args: Args) => Promise<Result>,
): (...args: Args) => Promise<Result> {
  CONTRACT.push(spec);
  return implementation;
}

export interface HealthResponse {
  status: "ok";
}

export const getHealth = endpoint<[AbortSignal?], HealthResponse>(
  {
    method: "GET",
    path: "/api/health",
    summary: "检查后端服务存活状态",
    pages: ["建设中首页"],
    response: '{ status: "ok" }',
    notes: "无需登录；仅表示后端存活，不表示数据库或业务功能就绪。",
  },
  async (signal) => {
    const response = await fetch("/api/health", {
      method: "GET",
      headers: { Accept: "application/json" },
      credentials: "same-origin",
      cache: "no-store",
      signal,
    });
    if (!response.ok) throw new Error("服务暂不可用");
    const data: unknown = await response.json();
    if (!data || typeof data !== "object" || !("status" in data) || data.status !== "ok") {
      throw new Error("服务状态响应异常");
    }
    return { status: "ok" };
  },
);
