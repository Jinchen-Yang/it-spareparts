import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { Grade, PageResult } from "./types.ts";

export interface MergeSide {
  pn_id: string; pn: string; brand: string | null; summary: string | null; gallery_revision: number; updated_at: string;
  skus: { id: string; grade: Grade; qty_on_hand: number; stock_revision: number; title: string; description: string }[];
  images: { id: string; filename: string; status: string; is_defect: boolean }[];
}
export interface MergePreview {
  source: MergeSide; target: MergeSide; quantities: Record<Grade, number>; version_token: string;
  images: { source_image_id: string; target_image_id: string | null; action: "copy" | "deduplicate" | "keep_deleted"; result_status: "gallery" | "candidate" | "deleted"; filename: string; is_defect: boolean }[];
}
export interface AliasMerge {
  id: string; source_pn_id: string; target_pn_id: string; source_pn: string; target_pn: string; status: "queued" | "running" | "failed" | "applied" | "cancelled";
  copied: number; total: number; attempts: number; error_code: string | null; itsp_written?: boolean; created_at: string; applied_at: string | null;
}
export interface MergePair { source_pn_id: string; target_pn_id: string }
export const previewAliasMerge = endpoint(
  { method: "POST", path: "/api/alias-merges/preview", summary: "预览两个 PN 合并后的数量及图片处理", pages: ["PN 别名合并"], request: "{ source_pn_id, target_pn_id }", response: "MergePreview { source, target, quantities, images, version_token }", notes: "主 PN 的商品资料保留；预览不变更库存。前台不展示 SN。" },
  (pair: MergePair, signal?: AbortSignal) => request<MergePreview>("/api/alias-merges/preview", { method: "POST", body: pair, signal }),
);
export const createAliasMerge = endpoint(
  { method: "POST", path: "/api/alias-merges", summary: "确认预览并创建 PN 别名合并任务", pages: ["PN 别名合并"], request: "{ source_pn_id, target_pn_id, version_token, idempotency_key }", response: "202，AliasMerge", notes: "同一次确认重试沿用 UUID；409 时重新预览并确认。云端完成图片复制后一次性发布数量与图库。" },
  (input: MergePair & { version_token: string; idempotency_key: string }, signal?: AbortSignal) => request<AliasMerge>("/api/alias-merges", { method: "POST", body: input, signal }),
);
export const listAliasMerges = endpoint(
  { method: "GET", path: "/api/alias-merges", summary: "读取 PN 合并任务记录", pages: ["PN 别名合并"], request: "query: page=1, page_size=20", response: "PageResult<AliasMerge>" },
  (page = 1, signal?: AbortSignal) => request<PageResult<AliasMerge>>(`/api/alias-merges?page=${page}&page_size=20`, { signal }),
);
export const getAliasMerge = endpoint(
  { method: "GET", path: "/api/alias-merges/{id}", summary: "读取合并进度与结果", pages: ["PN 别名合并"], response: "AliasMerge { status, copied, total, attempts, error_code }" },
  (id: string, signal?: AbortSignal) => request<AliasMerge>(`/api/alias-merges/${encodeURIComponent(id)}`, { signal }),
);
export const retryAliasMerge = endpoint(
  { method: "POST", path: "/api/alias-merges/{id}/retry", summary: "恢复失败的 PN 合并任务", pages: ["PN 别名合并"], response: "AliasMerge", notes: "沿原快照和已完成的图片复制继续，不重新记账。" },
  (id: string, signal?: AbortSignal) => request<AliasMerge>(`/api/alias-merges/${encodeURIComponent(id)}/retry`, { method: "POST", signal }),
);
export const cancelAliasMerge = endpoint(
  { method: "POST", path: "/api/alias-merges/{id}/cancel", summary: "取消尚未完成的 PN 合并并解除预留", pages: ["PN 别名合并"], response: "AliasMerge", notes: "已写穿主数据的任务返回 409（只能重试）；已完成的合并不能撤销；取消后重新操作必须重新预览。" },
  (id: string, signal?: AbortSignal) => request<AliasMerge>(`/api/alias-merges/${encodeURIComponent(id)}/cancel`, { method: "POST", signal }),
);
