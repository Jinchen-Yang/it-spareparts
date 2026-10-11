import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { PageResult, Pn, PnQuery, PnUpdate, Session, User } from "./types.ts";

export { ApiError, onUnauthorized, setCsrfToken } from "./client.ts";
export type * from "./types.ts";
export * from "./images.ts";
export * from "./uploads.ts";
export * from "./recognize.ts";
export * from "./bundles.ts";
export * from "./agents.ts";
export * from "./inventory.ts";
export * from "./aliases.ts";
export { CONTRACT, type EndpointSpec } from "./registry.ts";

export const login = endpoint(
  { method: "POST", path: "/api/auth/login", summary: "账号密码登录", pages: ["登录"], request: "{ username, password }", response: "Session { user, csrf_token }", notes: "服务端设置 HttpOnly 会话 cookie；密码和令牌不写入浏览器持久存储。" },
  (input: { username: string; password: string }) => request<Session>("/api/auth/login", { method: "POST", body: input, publicRequest: true }),
);

export const getSession = endpoint(
  { method: "GET", path: "/api/auth/me", summary: "恢复当前登录状态", pages: ["登录", "商品列表", "PN 详情", "批量上传", "手机拍照建档", "账号管理"], response: "Session { user, csrf_token }", notes: "401 时清除前端用户数据和 CSRF 令牌，返回登录页。" },
  (signal?: AbortSignal) => request<Session>("/api/auth/me", { signal }),
);

export const logout = endpoint(
  { method: "POST", path: "/api/auth/logout", summary: "注销当前会话", pages: ["商品列表", "PN 详情", "批量上传", "手机拍照建档", "账号管理"], response: "204，无响应体", notes: "写请求携带 X-CSRF-Token；服务端清除会话 cookie。" },
  () => request<void>("/api/auth/logout", { method: "POST" }),
);

export const listPn = endpoint(
  { method: "GET", path: "/api/pn", summary: "查询 PN 商品列表", pages: ["商品列表", "批量上传", "手机商品", "PN 别名合并"], request: "query: q, category, missing_image, fill_status, page, page_size", response: "PageResult<Pn>，含 main_image 和 gallery_revision", notes: "category 为大类；默认包含零库存 PN。列表仅加载主图缩略图；通用主图排除瑕疵图。仅有瑕疵图时 has_image=true、main_image=null。" },
  (query: PnQuery = {}, signal?: AbortSignal) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== "") params.set(key, String(value));
    }
    return request<PageResult<Pn>>(`/api/pn?${params}`, { signal });
  },
);

export const getPn = endpoint(
  { method: "GET", path: "/api/pn/{id}", summary: "读取 PN 详情、图库、候选图与好坏件描述", pages: ["PN 详情", "手机拍照建档", "手机商品", "手机原图", "PN 别名合并"], response: "Pn，含两个 SKU、images、candidates、main_image、gallery_revision", notes: "图库和候选只返回未删除图片；瑕疵图只在坏件视图展示。缩略图未就绪时不自动加载原图。" },
  (id: string, signal?: AbortSignal) => request<Pn>(`/api/pn/${encodeURIComponent(id)}`, { signal }),
);

export const createPn = endpoint(
  { method: "POST", path: "/api/pn", summary: "确认新建 PN", pages: ["商品列表", "手机拍照建档"], request: "{ pn_display }", response: "201，Pn", notes: "归一后精确去重；新建状态为待填，好坏件各一份零库存 SKU。" },
  (pn_display: string, signal?: AbortSignal) => request<Pn>("/api/pn", { method: "POST", body: { pn_display }, signal }),
);

export const lookupPn = endpoint(
  { method: "GET", path: "/api/pn/lookup", summary: "按完整 PN 精确查找已有资料", pages: ["手机拍照建档"], request: "query: raw", response: "Pn，未找到为 404", notes: "用于手动确认 PN 和并发新建冲突恢复。未找到才提供明确新建按钮；网络失败不会被当作新 PN。" },
  (raw: string, signal?: AbortSignal) => request<Pn>(`/api/pn/lookup?raw=${encodeURIComponent(raw)}`, { signal }),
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
