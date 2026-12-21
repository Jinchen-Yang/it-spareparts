import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { Grade, PageResult } from "./types.ts";

export interface StockLocation {
  location: string;
  quantity: number;
  reserved: number;
  serials: string[];
}

export interface StockBalance {
  sku_id: string;
  version: number;
  tracked: boolean;
  on_hand: number;
  available: number;
  reserved: number;
  locations: StockLocation[];
}

export interface WarehouseSku {
  sku_id: string;
  grade: Grade;
  title: string;
  description: string;
  desc_status: string;
  price_cents: number | null;
  /** 列表按首发顺序解析的可预览图片，含自动选图，不能拿来覆盖手选的 image_ids。 */
  preview_images?: { id: string; url: string }[];
  image_ids: string[];
  offer_version: number;
  qty_on_hand: number;
  balance: StockBalance | null;
}

export interface WarehousePn {
  pn_id: string;
  pn: string;
  tracked: boolean | null;
  binding_pending?: boolean;
  skus: WarehouseSku[];
}

export interface StockOpening {
  sku_id: string;
  location: string;
  quantity: number;
  serials: string[];
}

export interface WarehouseBind {
  request_id: string;
  pn_id: string;
  tracked: boolean;
  opening: StockOpening[];
}

export interface WarehouseReceipt {
  request_id: string;
  notes: string;
  lines: { pn: string; grade: Grade; location: string; quantity: number; serials: string[] }[];
}

interface ReceiptResult {
  request_id: string;
  replayed: boolean;
  lines: number;
  quantity: number;
}

export type StockAction = "receive" | "issue" | "transfer" | "count" | "regrade";
export interface WarehouseCommand extends StockOpening {
  request_id: string;
  action: StockAction;
  expected_version: number;
  notes: string;
  destination?: string;
}

export interface StockHistory extends StockOpening {
  movement_id?: string | null;
  before: number | null;
  after: number | null;
  from_sku_id?: string | null;
  reservation_id?: string | null;
  request_id: string;
  action: string;
  notes: string;
  destination: string;
  actor: string;
  created_at: string;
}

export interface WarehouseOffer {
  price_cents: number | null;
  image_ids: string[];
  expected_version: number;
}

export interface WarehouseOrder {
  shop?: string;
  pn?: string | null;
  grade?: "good" | "bad" | null;
  unit_price_cents?: number | null;
  total_cents?: number | null;
  paid_cents?: number | null;
  express_cents?: number | null;
  refund_cents?: number | null;
  paid_at?: number | null;
  order_no: string;
  sku_id: string | null;
  quantity: number | null;
  stock_status: "none" | "reserved" | "shipped" | "cancelled";
  order_status: number | null;
  refund_status: number | null;
  sync_status: "pending" | "done" | "review" | "ignored";
  reason: string | null;
  updated_at: string;
}

const pages = ["库房管理"];
const api = "/api/warehouse";

export const listWarehouse = endpoint(
  { method: "GET", path: api + "/skus", summary: "管理员按 PN 查询好坏件及库位余额", pages, request: "search, page, page_size=20", response: "PageResult<WarehousePn> & { enabled, backend: shop 或 external }", notes: "每档 preview_images 按首发顺序返回 0–9 张图片的 id 和预览 url，独立于手选 image_ids。商城库房批量入库可自动绑定两档零库存的 PN。" },
  (search: string, page: number, signal?: AbortSignal) => {
    const query = new URLSearchParams({ search, page: String(page), page_size: "20" });
    return request<PageResult<WarehousePn> & { enabled: boolean; backend?: "shop" | "external" }>(`${api}/skus?${query}`, { signal, timeoutMs: 30_000 });
  },
);

export const receiveWarehouse = endpoint(
  { method: "POST", path: api + "/receipts", summary: "管理员向商城库房批量入库", pages, request: "{ request_id, notes, lines: [{ pn, grade, location, quantity, serials? }] }", response: "{ request_id, replayed, lines, quantity }", notes: "按主 PN 追加库存，每批 1–100 行，每行最多 500 个 SN，整批最多 2000 个。整批成功或回滚，超时使用相同单号与内容重试。" },
  (body: WarehouseReceipt) => request<ReceiptResult>(api + "/receipts", { method: "POST", body, timeoutMs: 60_000 }),
);

export const bindWarehouse = endpoint(
  { method: "POST", path: api + "/bind", summary: "管理员绑定 PN 和两档 SKU，核对原库存并建立期初", pages, request: "{ request_id, pn_id, tracked, opening: StockOpening[] }", response: "WarehousePn" },
  (body: WarehouseBind) => request<WarehousePn>(api + "/bind", { method: "POST", body, timeoutMs: 60_000 }),
);

export const sendWarehouseCommand = endpoint(
  { method: "POST", path: api + "/commands", summary: "管理员按库位收货、出库、调拨、盘点或改判", pages, request: "WarehouseCommand，含 request_id、expected_version、件数、原因及追踪件序列号", response: "{ request_id, balances: StockBalance[], replayed }", notes: "盘点数量为该库位实数。超时用同一请求号和原内容重试。" },
  (body: WarehouseCommand) => request<{ request_id: string; balances: StockBalance[]; replayed: boolean }>(api + "/commands", { method: "POST", body, timeoutMs: 60_000 }),
);

export const warehouseHistory = endpoint(
  { method: "GET", path: api + "/skus/{sku_id}/history", summary: "管理员核查库存凭证", pages, response: "{ items: StockHistory[] }" },
  (id: string, signal?: AbortSignal) => request<{ items: StockHistory[] }>(`${api}/skus/${encodeURIComponent(id)}/history`, { signal }),
);

export const updateWarehouseOffer = endpoint(
  { method: "PUT", path: api + "/skus/{sku_id}/offer", summary: "管理员设置单档默认售价与首发选图", pages, request: "{ price_cents（分或 null）, image_ids（0–9 张）, expected_version }", response: "WarehouseSku", notes: "空选图按正式图库规则自动筛选，不改动已有挂牌。" },
  (id: string, body: WarehouseOffer) => request<WarehouseSku>(`${api}/skus/${encodeURIComponent(id)}/offer`, { method: "PUT", body }),
);

export const listWarehouseOrders = endpoint(
  { method: "GET", path: "/api/xgj/orders", summary: "管理员核对闲管家订单的库存处理状态", pages, request: "page, page_size=20, review_only, sold_only", response: "PageResult<WarehouseOrder> & { enabled, cursor }" },
  (page: number, review: boolean, signal?: AbortSignal, sold?: boolean) => {
    const params = new URLSearchParams({ page: String(page), page_size: "20", review_only: String(review) });
    if (sold) params.set("sold_only", "true");
    return request<PageResult<WarehouseOrder> & { enabled: boolean; cursor: number | null }>(`/api/xgj/orders?${params}`, { signal });
  },
);

export const retryWarehouseOrder = endpoint(
  { method: "POST", path: "/api/xgj/orders/{order_no}/retry", summary: "管理员重新同步待核对订单", pages, request: "query: shop?", response: "202 { order_no, status: pending }" },
  (order: string, shop?: string) => request<{ order_no: string; status: string }>(`/api/xgj/orders/${encodeURIComponent(order)}/retry${shop ? "?shop=" + encodeURIComponent(shop) : ""}`, { method: "POST" }),
);
