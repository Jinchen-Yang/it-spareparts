import { request } from "./client.ts";
import { CONTRACT, endpoint } from "./registry.ts";

export type XgjPublishMode = "create" | "update" | "relist";

export interface XgjImageRef {
  id: string;
  url: string;
}

export interface XgjShopListing {
  shop: string;
  shop_name?: string;
  listing_id: string | null;
  listing_revision: string | null;
  publish_mode: XgjPublishMode;
  state: XgjInventoryItem["state"];
  price: number | null;
  previous_price_cents?: number | null;
  price_source?: "last_sale";
  quantity: number | null;
  title?: string;
  listing_description: string;
  images: XgjImageRef[];
  image_ids?: string[];
  category_id: string | null;
  category_name?: string | null;
  category_source?: "rule" | "saved" | "locked" | "missing";
  category_locked: boolean;
  external_listing_id?: string | null;
  item_id?: string | null;
  error: string | null;
  publish_blocked?: string | null;
  content_revision?: string;
}

export interface XgjInventoryItem {
  sku_id: string;
  pn_id: string;
  pn: string;
  quality: "good" | "bad";
  category_name?: string | null;
  category_source?: "rule" | "saved" | "locked" | "missing";
  shop?: string;
  shop_name?: string;
  shop_locked?: boolean;
  price_source?: "last_sale";
  last_sale_price_cents?: number;
  /** 同一 SKU 跨店共享的库房默认售价。旧版服务端可不提供。 */
  default_price_cents?: number | null;
  previous_price_cents?: number | null;
  suggested_title?: string;
  suggested_description?: string;
  title?: string;
  /** 库管模式才提供。stock 表示可售件数，未知时不能用占位的 0 代替真实余额。 */
  content_revision?: string;
  stock_known?: boolean;
  on_hand?: number | null;
  publish_blocked?: string | null;
  description: string | null;
  listing_description: string;
  stock: number;
  images: XgjImageRef[];
  image_ids?: string[];
  default_images?: XgjImageRef[];
  explicit_images_on_create?: boolean;
  gallery_images?: XgjImageRef[];
  listings?: XgjShopListing[];
  category_id: string | null;
  category_locked: boolean;
  legacy_conflict?: boolean;
  listing_id: string | null;
  listing_revision: string | null;
  publish_mode: XgjPublishMode;
  state: "unlisted" | "queued" | "running" | "published" | "offline" | "failed" | "needs_review" | "legacy";
  quantity: number | null;
  price: number | null;
  external_listing_id?: string | null;
  item_id?: string | null;
  error: string | null;
}

export interface XgjStoreListing {
  product_id: string;
  item_id: string | null;
  title: string;
  price: number | null;
  quantity: number | null;
  image_url: string | null;
}

export const listXgjStoreListings = endpoint(
  { method: "GET", path: "/api/cycle-sell/store-listings", summary: "商城员工查看配置店铺的真实在售商品", pages: ["库存上架"], request: "query: page, page_size, shop?", response: "{ items: XgjStoreListing[], total, shop }" },
  (page: number, pageSize: number, signal?: AbortSignal, shop?: string) => {
    const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
    if (shop) params.set("shop", shop);
    return request<{ items: XgjStoreListing[]; total: number; shop: string }>(`/api/cycle-sell/store-listings?${params}`, { signal, timeoutMs: 90_000 });
  },
);

export interface XgjListingInput {
  shop?: string;
  quantity: number;
  price: number;
  category_id: string;
  mode: XgjPublishMode;
  expected_revision: string | null;
  content_revision?: string;
  title?: string;
  description?: string;
  image_ids?: string[];
}

export interface XgjDelistInput {
  shop?: string;
  expected_revision: string;
}

export interface XgjDescriptionInput extends XgjDelistInput {
  title?: string;
  description: string;
  image_ids?: string[];
}

export type XgjBatchOperation = { sku_id: string } & (
  | { action: "publish"; payload: XgjListingInput }
  | { action: "delist"; payload: XgjDelistInput }
);

export interface XgjBatch {
  request_id: string;
  created_at: string;
  items: {
    sku_id: string;
    shop?: string | null;
    pn: string | null;
    quality: XgjInventoryItem["quality"] | null;
    action: XgjBatchOperation["action"];
    job_id: string | null;
    status: "queued" | "running" | "done" | "failed" | "needs_review" | "rejected";
    awaiting_readback: boolean;
    error: string | null;
  }[];
}

export const listXgjInventory = endpoint(
  { method: "GET", path: "/api/cycle-sell/inventory", summary: "商城员工查看闲鱼上架库存与多店任务状态", pages: ["库存上架"], request: "query: q, page, page_size, shop?, include_zero_stock?", response: "{ items: XgjInventoryItem[]（含 listings[] 多店挂牌摘要、gallery_images[] 可选图库及可选 default_price_cents 库房默认售价）, total, enabled, warehouse_enabled, auto_stock_cap_enabled?, shops }" },
  (q: string, page: number, pageSize: number, signal?: AbortSignal, options?: { shop?: string; includeZeroStock?: boolean }) => {
    const params = new URLSearchParams({ q, page: String(page), page_size: String(pageSize) });
    if (options?.shop) params.set("shop", options.shop);
    if (options?.includeZeroStock) params.set("include_zero_stock", "true");
    return request<{ items: XgjInventoryItem[]; total: number; enabled: boolean; warehouse_enabled?: boolean; auto_stock_cap_enabled?: boolean; shops?: ShopOption[] }>(`/api/cycle-sell/inventory?${params}`, { signal });
  },
);

export const listXgjCategories = endpoint(
  { method: "GET", path: "/api/cycle-sell/categories", summary: "商城员工查看闲鱼可选类目", pages: ["库存上架"], response: "{ items: { id, name }[] }" },
  (signal?: AbortSignal) => request<{ items: { id: string; name: string }[] }>("/api/cycle-sell/categories", { signal }),
);

export const publishXgjInventory = endpoint(
  { method: "POST", path: "/api/cycle-sell/inventory/{sku_id}/publish", summary: "提交闲鱼上架或更新任务", pages: ["库存上架"], request: "{ quantity, price（分）, shop?, category_id?（省略时自动匹配）, mode, expected_revision, title?（仅首次创建时）, description?（仅首次创建时）, image_ids?（仅首次创建时，1–9 张）, content_revision?（独立库存时必填） }", response: "202 { job_id, status }" },
  (skuId: string, body: XgjListingInput, signal?: AbortSignal) => request<{ job_id: string; status: "queued" }>(`/api/cycle-sell/inventory/${encodeURIComponent(skuId)}/publish`, { method: "POST", body, signal }),
);

const batchPath = "/api/cycle-sell/inventory/batches";

export const submitXgjBatch = endpoint(
  { method: "POST", path: batchPath, summary: "商城员工按请求号提交批量上架或下架", pages: ["库存上架"], request: "{ request_id, items: [{ sku_id, action, payload }]（1–200 条，批内按 (sku_id, shop) 去重） }", response: "202 XgjBatch（逐项任务、店铺及拒绝原因）" },
  (requestId: string, items: XgjBatchOperation[], signal?: AbortSignal) =>
    request<XgjBatch>(batchPath, { method: "POST", body: { request_id: requestId, items }, signal, timeoutMs: 60_000 }),
);

export const listXgjBatches = endpoint(
  { method: "GET", path: batchPath, summary: "查看本人最近提交的库存上架批次", pages: ["库存上架"], request: "query: limit", response: "{ items: XgjBatch[] }" },
  (signal?: AbortSignal) => request<{ items: XgjBatch[] }>(`${batchPath}?limit=10`, { signal }),
);

export const getXgjBatch = endpoint(
  { method: "GET", path: batchPath + "/{request_id}", summary: "按请求号回查上架批次中每项任务的执行结果", pages: ["库存上架"], response: "XgjBatch" },
  (requestId: string, signal?: AbortSignal) => request<XgjBatch>(`${batchPath}/${encodeURIComponent(requestId)}`, { signal }),
);

export const delistXgjInventory = endpoint(
  { method: "POST", path: "/api/cycle-sell/inventory/{sku_id}/delist", summary: "提交闲鱼下架任务", pages: ["库存上架"], request: "{ expected_revision, shop? }", response: "202 { job_id, status }" },
  (skuId: string, body: XgjDelistInput, signal?: AbortSignal) => request<{ job_id: string; status: "queued" }>(`/api/cycle-sell/inventory/${encodeURIComponent(skuId)}/delist`, { method: "POST", body, signal }),
);

export const updateXgjDescription = endpoint(
  { method: "POST", path: "/api/cycle-sell/inventory/{sku_id}/description", summary: "提交已有闲鱼挂牌的商品图文编辑任务", pages: ["库存上架"], request: "{ description, title?, image_ids?, expected_revision, shop? }", response: "202 { job_id, status }" },
  (skuId: string, body: XgjDescriptionInput, signal?: AbortSignal) => request<{ job_id: string; status: "queued" }>(`/api/cycle-sell/inventory/${encodeURIComponent(skuId)}/description`, { method: "POST", body, signal }),
);

// 浏览器通过同源会话请求缩略图入口，再直读短时签名的 OSS 图片。
CONTRACT.push({
  method: "GET",
  path: "/api/cycle-sell/inventory/images/{image_id}",
  summary: "商城员工通过短时签名查看库存图库图片",
  pages: ["库存上架", "库房管理"],
  response: "302 跳转至 OSS",
});

export type ShopOption = { login: string; name: string; is_pro?: boolean | null };
export type ShopRegistry = {
  read_enabled: boolean;
  items: (ShopOption & {
    authorize_id: string | null;
    default: boolean;
    valid: boolean;
    enabled: boolean;
    valid_until: number | null;
    checked_at: string | null;
  })[];
};

export const listXgjShops = endpoint(
  { method: "GET", path: "/api/cycle-sell/shops", summary: "查看已同步的闲管家店铺与 ERP 权益", pages: ["库存上架"], response: "ShopRegistry" },
  (signal?: AbortSignal) => request<ShopRegistry>("/api/cycle-sell/shops", { signal }),
);

export const syncXgjShops = endpoint(
  { method: "POST", path: "/api/cycle-sell/shops/sync", summary: "同步当前自研应用的店铺授权列表", pages: ["库存上架"], response: "ShopRegistry" },
  () => request<ShopRegistry>("/api/cycle-sell/shops/sync", { method: "POST", timeoutMs: 35_000 }),
);

export const enableXgjShop = endpoint(
  { method: "POST", path: "/api/cycle-sell/shops/{authorize_id}/enable", summary: "添加有效授权的店铺到本地管理", pages: ["库存上架"], response: "ShopRegistry" },
  (id: string) => request<ShopRegistry>(`/api/cycle-sell/shops/${encodeURIComponent(id)}/enable`, { method: "POST" }),
);

export const syncXgjCategories = endpoint(
  { method: "POST", path: "/api/cycle-sell/categories/sync", summary: "从闲管家刷新可发布的闲鱼类目", pages: ["库存上架"], response: "{ count }" },
  () => request<{ count: number }>("/api/cycle-sell/categories/sync", { method: "POST", timeoutMs: 40_000 }),
);
