import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { PageResult, Pn, PnQuery, PnUpdate, PnSuggestion, PnSources, PnReceipts, Session, User } from "./types.ts";

export { ApiError, onUnauthorized, setCsrfToken } from "./client.ts";
export type * from "./types.ts";
export * from "./images.ts";
export * from "./uploads.ts";
export * from "./resumable.ts";
export * from "./inbox.ts";
export * from "./catalogTasks.ts";
export * from "./recognize.ts";
export * from "./bundles.ts";
export * from "./agents.ts";
export * from "./inventory.ts";
export * from "./warehouse.ts";
export * from "./returnHandoffs.ts";
export * from "./model-parts.ts";
export * from "./xgj-listings.ts";
export * from "./aliases.ts";
export * from "./pnMaster.ts";
export * from "./cloud-service.ts";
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
  { method: "GET", path: "/api/pn", summary: "查询 PN 商品列表", pages: ["商品列表", "手机商品"], request: "query: q, category, missing_image, fill_status, stock=in_stock|all（默认 in_stock）, page, page_size", response: "PageResult<Pn>，含 display_summary、main_image 和 gallery_revision", notes: "display_summary 是只读派生的中文展示简介，原始 summary 保留；category 为大类；q 同时检索实收/下单 PN、描述、品牌、制造商、品类和参数，支持 *、? 通配。默认只看有库存（任一好坏件在手合计大于 0），stock=all 包含有效零库存商品；隐藏仅作辅助下单编号的历史记录。零库存商品详情、联想和检索不受影响，仍可补图和编辑资料。列表仅加载主图缩略图；通用主图排除瑕疵图。仅有瑕疵图时 has_image=true、main_image=null。" },
  (query: PnQuery = {}, signal?: AbortSignal) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== "") params.set(key, String(value));
    }
    return request<PageResult<Pn>>(`/api/pn?${params}`, { signal });
  },
);

export const getPn = endpoint(
  { method: "GET", path: "/api/pn/{id}", summary: "读取 PN 详情、图库、候选图与好坏件描述", pages: ["PN 详情", "库房管理", "手机拍照建档", "手机商品", "手机原图", "PN 别名合并", "全局上传队列"], response: "Pn，含 display_summary、两个 SKU、images、candidates、main_image、gallery_revision", notes: "display_summary 仅用于展示；编辑仍读取原始 summary。图库和候选只返回未删除图片；瑕疵图只在坏件视图展示。缩略图未就绪时不自动加载原图。全局上传队列在登记完成后限时回读缩略图元数据。" },
  (id: string, signal?: AbortSignal) => request<Pn>(`/api/pn/${encodeURIComponent(id)}`, { signal }),
);

export const suggestPn = endpoint(
  { method: "GET", path: "/api/pn/suggest", summary: "实时联想商品", pages: ["商品列表", "手机商品", "混合批量上传", "PN 别名合并", "手机拍照建档"], request: "query: q, limit（默认 8；归档、合并与手机拍摄选择器为 10，范围 1–20）", response: "{ items: PnSuggestion[], query }", notes: "检索实收 PN、辅助下单 PN、描述、品牌、制造商、品类和参数，支持 *、? 通配；命中辅助 PN 时返回 matched_ordered_pns。" },
  (q: string, signal?: AbortSignal, limit = 8) => request<{ items: PnSuggestion[]; query: string }>(`/api/pn/suggest?q=${encodeURIComponent(q)}&limit=${limit}`, { signal }),
);
export const getPnSources = endpoint(
  { method: "GET", path: "/api/pn/{id}/sources", summary: "读取商品字段来源和 Excel 辅助描述", pages: ["PN 详情"], response: "PnSources { field_sources, source_conflicts, excel_descriptions, itsp_snapshot }", notes: "逐字段保留人工、上游、Excel 和 AI 来源；仅包含商品资料。" },
  (id: string, signal?: AbortSignal) => request<PnSources>(`/api/pn/${encodeURIComponent(id)}/sources`, { signal }),
);
export const getPnReceipts = endpoint(
  { method: "GET", path: "/api/pn/{id}/receipts", summary: "读取下单与实收 PN 的入库方向及独立盘点调整", pages: ["PN 详情"], response: "PnReceipts { items, adjustments, total_quantity }", notes: "按方向、好坏件、批次统计有效入库，实收缺失保持空值；不将下单 PN 作为商品合并依据。" },
  (id: string, signal?: AbortSignal) => request<PnReceipts>(`/api/pn/${encodeURIComponent(id)}/receipts`, { signal }),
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
  { method: "PATCH", path: "/api/pn/{id}", summary: "人工修改 PN 参数和好坏件描述", pages: ["PN 详情", "库房管理"], request: "PnUpdate { expected_catalog_revision, brand?, manufacturer?, category_major?, category_minor?, summary?, specs_patch?, skus?: [{ grade, title?, description? }] }", response: "Pn", notes: "必传打开编辑时的 expected_catalog_revision；缺失或过期返回409，保留输入供人工核对，不自动重试覆盖。通常仅提交实际变更字段，库房主动确认文案会同时提交本档标题和描述；specs_patch 仅含变更键，null 删除参数；SKU 仅含变更的标题/描述，保留并发补全的其他值。人工清空也保留意图。不在此调整库存。" },
  (id: string, input: PnUpdate) => request<Pn>(`/api/pn/${encodeURIComponent(id)}`, { method: "PATCH", body: input }),
);

export const listUsers = endpoint(
  { method: "GET", path: "/api/users", summary: "管理员查看账号列表", pages: ["账号管理", "维修可买"], request: "query: page, page_size（默认 20，上限 100）, q?（账号或显示名）, role?（admin/user）, active?, newest_first?（默认 false）", response: "PageResult<User>" },
  (page = 1, pageSize = 20, signal?: AbortSignal, filters: {
    q?: string; role?: User["role"]; active?: boolean; newest_first?: boolean;
  } = {}) => {
    const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
    if (filters.q?.trim()) params.set("q", filters.q.trim());
    if (filters.role) params.set("role", filters.role);
    if (filters.active !== undefined) params.set("active", String(filters.active));
    if (filters.newest_first) params.set("newest_first", "true");
    return request<PageResult<User>>(`/api/users?${params}`, { signal });
  },
);

export const createUser = endpoint(
  { method: "POST", path: "/api/users", summary: "管理员创建账号", pages: ["账号管理"], request: "{ username, password, display_name, role, can_view_purchase? }", response: "201，User", notes: "账号去首尾空白后长度 3–64；密码 8–128；显示名 1–100。can_view_purchase 默认 false，创建时授权会写审计。" },
  (input: { username: string; password: string; display_name: string; role: User["role"]; can_view_purchase?: boolean }) => request<User>("/api/users", { method: "POST", body: input }),
);

export const updateUser = endpoint(
  { method: "PATCH", path: "/api/users/{id}", summary: "修改账号显示名、角色、启停状态和采购价授权", pages: ["账号管理"], request: "{ display_name?, role?, active?, can_view_purchase? }", response: "User", notes: "仅管理员；后端保护最后一个有效管理员。can_view_purchase 授予/撤销写审计，对被授权账号的下一个请求立即生效；停用账号同时撤销授权（审计 reason=deactivated），停用状态不可授予，重新启用不自动恢复。前端仅发送被实际改动过的字段（含采购价开关），避免并发编辑时覆盖他人改动；无改动时不发请求；停用请求不携带授权 true，显式撤销的 false 仍发送。" },
  (id: string, input: { display_name?: string; role?: User["role"]; active?: boolean; can_view_purchase?: boolean }) => request<User>(`/api/users/${encodeURIComponent(id)}`, { method: "PATCH", body: input }),
);

export const resetUserPassword = endpoint(
  { method: "POST", path: "/api/users/{id}/reset-password", summary: "管理员重置账号密码", pages: ["账号管理"], request: "{ password }", response: "204，无响应体", notes: "重置后撤销该账号已有会话，需要重新登录。" },
  (id: string, password: string) => request<void>(`/api/users/${encodeURIComponent(id)}/reset-password`, { method: "POST", body: { password } }),
);

export interface CycleDelivery {
  delivery_id: string;
  part_id: number;
  condition_bucket: "good" | "bad";
  pn_display: string | null;
  qty: number;
  qty_on_hand: number | null;
  buyable: boolean;
  list_price_cents: number | null;
  publish_status: string | null;
  status: string;
  block_code: string | null;
}

export const readCycleSell = {
  settings: endpoint(
    { method: "GET", path: "/api/cycle-sell/settings", summary: "查看维修入库经办人", pages: ["维修可买"], response: "{ operator_user_id }" },
    () => request<{ operator_user_id: string | null }>("/api/cycle-sell/settings"),
  ),
  deliveries: endpoint(
    { method: "GET", path: "/api/cycle-sell/deliveries", summary: "查看维修送过来的可买货", pages: ["维修可买"], response: "{ items: CycleDelivery[], total, page, page_size }", notes: "page 从 1 开始，page_size 默认 50、最大 100。按入库时间倒序，不截断更早的货。每一项的 qty 是这一笔意向的件数；qty_on_hand 仍是该 SKU 当前在手。" },
    (page = 1) => request<{ items: CycleDelivery[]; total: number; page: number; page_size: number }>(`/api/cycle-sell/deliveries?page=${page}&page_size=50`),
  ),
};

export const saveCycleOperator = endpoint(
  { method: "PUT", path: "/api/cycle-sell/settings", summary: "保存维修入库经办人", pages: ["维修可买"], request: "{ operator_user_id }", response: "{ operator_user_id }" },
  (operatorUserId: string) => request<{ operator_user_id: string }>("/api/cycle-sell/settings", { method: "PUT", body: { operator_user_id: operatorUserId } }),
);

export const saveCyclePrice = endpoint(
  { method: "PUT", path: "/api/cycle-sell/price", summary: "填写可买货的标价", pages: ["维修可买"], request: "{ part_id, condition_bucket, list_price_cents }", response: "{ ok: true }" },
  (partId: number, bucket: "good" | "bad", cents: number | null) => request<{ ok: boolean }>("/api/cycle-sell/price", { method: "PUT", body: { part_id: partId, condition_bucket: bucket, list_price_cents: cents } }),
);
