import { request } from "./client.ts";
import type { PageResult, Pn, PnQuery, PnUpdate, Session, User } from "./types.ts";

export { ApiError, onUnauthorized, setCsrfToken } from "./client.ts";
export type * from "./types.ts";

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

function endpoint<Args extends unknown[], Result>(spec: EndpointSpec, implementation: (...args: Args) => Promise<Result>) {
  CONTRACT.push(spec);
  return implementation;
}

export const login = endpoint(
  { method: "POST", path: "/api/auth/login", summary: "账号密码登录", pages: ["登录"], request: "{ username, password }", response: "Session { user, csrf_token }", notes: "服务端设置 HttpOnly 会话 cookie；密码和令牌不写入浏览器持久存储。" },
  (input: { username: string; password: string }) => request<Session>("/api/auth/login", { method: "POST", body: input, publicRequest: true }),
);

export const getSession = endpoint(
  { method: "GET", path: "/api/auth/me", summary: "恢复当前登录状态", pages: ["登录", "商品列表", "PN 详情", "账号管理"], response: "Session { user, csrf_token }", notes: "401 时清除前端用户数据和 CSRF 令牌，返回登录页。" },
  (signal?: AbortSignal) => request<Session>("/api/auth/me", { signal }),
);

export const logout = endpoint(
  { method: "POST", path: "/api/auth/logout", summary: "注销当前会话", pages: ["商品列表", "PN 详情", "账号管理"], response: "204，无响应体", notes: "写请求携带 X-CSRF-Token；服务端清除会话 cookie。" },
  () => request<void>("/api/auth/logout", { method: "POST" }),
);

export const listPn = endpoint(
  { method: "GET", path: "/api/pn", summary: "查询 PN 商品列表", pages: ["商品列表"], request: "query: q, category, missing_image, fill_status, page, page_size", response: "PageResult<Pn>", notes: "category 为大类；默认包含零库存 PN。" },
  (query: PnQuery = {}, signal?: AbortSignal) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== "") params.set(key, String(value));
    }
    return request<PageResult<Pn>>(`/api/pn?${params}`, { signal });
  },
);

export const getPn = endpoint(
  { method: "GET", path: "/api/pn/{id}", summary: "读取 PN 详情与好坏件描述", pages: ["PN 详情"], response: "Pn，含两个 SKU" },
  (id: string, signal?: AbortSignal) => request<Pn>(`/api/pn/${encodeURIComponent(id)}`, { signal }),
);

export const createPn = endpoint(
  { method: "POST", path: "/api/pn", summary: "确认新建 PN", pages: ["商品列表"], request: "{ pn_display }", response: "201，Pn", notes: "归一后精确去重；新建状态为待填，好坏件各一份零库存 SKU。" },
  (pn_display: string) => request<Pn>("/api/pn", { method: "POST", body: { pn_display } }),
);

export const updatePn = endpoint(
  { method: "PATCH", path: "/api/pn/{id}", summary: "人工修改 PN 参数和好坏件描述", pages: ["PN 详情"], request: "PnUpdate { brand?, category_major?, category_minor?, summary?, specs?, skus?: [{ grade, title, description }] }", response: "Pn", notes: "修改后补全状态为已确认；不在此调整库存。" },
  (id: string, input: PnUpdate) => request<Pn>(`/api/pn/${encodeURIComponent(id)}`, { method: "PATCH", body: input }),
);

export const listUsers = endpoint(
  { method: "GET", path: "/api/users", summary: "管理员查看账号列表", pages: ["账号管理"], request: "query: page, page_size（默认 20，上限 100）", response: "PageResult<User>" },
  (page = 1, pageSize = 20, signal?: AbortSignal) => request<PageResult<User>>(`/api/users?page=${page}&page_size=${pageSize}`, { signal }),
);

export const createUser = endpoint(
  { method: "POST", path: "/api/users", summary: "管理员创建账号", pages: ["账号管理"], request: "{ username, password, display_name, role }", response: "201，User", notes: "账号去首尾空白后长度 3–64；密码 8–128；显示名 1–100。" },
  (input: { username: string; password: string; display_name: string; role: User["role"] }) => request<User>("/api/users", { method: "POST", body: input }),
);

export const updateUser = endpoint(
  { method: "PATCH", path: "/api/users/{id}", summary: "修改账号显示名、角色和启停状态", pages: ["账号管理"], request: "{ display_name?, role?, active? }", response: "User", notes: "仅管理员；后端保护最后一个有效管理员。" },
  (id: string, input: { display_name?: string; role?: User["role"]; active?: boolean }) => request<User>(`/api/users/${encodeURIComponent(id)}`, { method: "PATCH", body: input }),
);

export const resetUserPassword = endpoint(
  { method: "POST", path: "/api/users/{id}/reset-password", summary: "管理员重置账号密码", pages: ["账号管理"], request: "{ password }", response: "204，无响应体", notes: "重置后撤销该账号已有会话，需要重新登录。" },
  (id: string, password: string) => request<void>(`/api/users/${encodeURIComponent(id)}/reset-password`, { method: "POST", body: { password } }),
);
