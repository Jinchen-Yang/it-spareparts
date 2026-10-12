import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { Grade, PageResult } from "./types.ts";

export type CellScalar = string | number | boolean | null;
export interface CollaborationWorkbook { id: string; file_name: string; sheets: { name: string; [key: string]: unknown }[]; revision: number; batch_id: string | null; batch_status: string | null; status: string; created_at: string }
export interface CollaborationColumn { column: number; letter: string; label: string; original_label: string }
export interface CollaborationCell { column: number; coordinate: string; value: unknown; original_value: unknown; overridden: boolean; data_type: string; number_format: string; formula: string | null; cached_value: unknown }
export interface CollaborationRow { id: string; sheet_name: string; row_number: number; cells: CollaborationCell[]; inventory_status: "inventory" | "pending" | "reverted" | "skipped" | "non_inventory"; message: string; matched_pn: { id: string; pn_norm: string; pn_display: string; thumbnail_url: string | null; image_url: string | null } | null }
export interface CollaborationRows extends PageResult<CollaborationRow> { workbook: CollaborationWorkbook; columns: CollaborationColumn[] }
export interface CollaborationChange { row_id: string; column: number; value: CellScalar }
export interface CollaborationPreview { preview_id: string; archive_id: string; expected_revision: number; status: "previewed" | "applied"; applied_revision: number | null; expires_at: string; reason: string; changes: { row_id: string; sheet_name: string; row_number: number; column: number; coordinate: string; before: unknown; after: unknown }[]; stock_changes: { pn: string; grade: Grade; quantity_before: number; delta: number; quantity_after: number }[]; notices: string[] }
export interface CollaborationHistory extends CollaborationPreview { actor_id: string; created_at: string; applied_at: string | null }
const base = "/api/collaboration";
export const listCollaborationWorkbooks = endpoint(
  { method: "GET", path: "/api/collaboration/workbooks", summary: "管理员读取 Excel 协作工作簿", pages: ["Excel 协作表"], request: "query: page=1, page_size=50", response: "PageResult<CollaborationWorkbook>", notes: "协作表覆盖值与原始工作簿分别保存，原始档案保持不变。" },
  (page = 1, signal?: AbortSignal) => request<PageResult<CollaborationWorkbook>>(`${base}/workbooks?page=${page}&page_size=50`, { signal }),
);
export const getCollaborationRows = endpoint(
  { method: "GET", path: "/api/collaboration/workbooks/{id}/rows", summary: "管理员逐工作表读取原列、有效值与匹配商品图片", pages: ["Excel 协作表"], request: "query: sheet_name?, page=1, page_size=50", response: "CollaborationRows { workbook, columns, items, total, page, page_size }", notes: "不传工作表时读取原工作簿第一表。包含无表头列及原始值；商品图片为只读派生字段。人员等业务字段仅限管理员协作页，不进入商品搜索和 AI 上下文。" },
  (id: string, page = 1, sheetName?: string, signal?: AbortSignal) => request<CollaborationRows>(`${base}/workbooks/${encodeURIComponent(id)}/rows?page=${page}&page_size=50${sheetName ? `&sheet_name=${encodeURIComponent(sheetName)}` : ""}`, { signal }),
);
export const previewCollaborationChanges = endpoint(
  { method: "POST", path: "/api/collaboration/workbooks/{id}/previews", summary: "预览协作表字段变化和库存增减", pages: ["Excel 协作表"], request: "{ expected_revision, reason, changes: [{ row_id, column, value }] }", response: "CollaborationPreview", notes: "每次最多 500 个原始单元格，value 仅文本、有限数字、布尔或 null。公式只保存覆盖文本，不执行。预览不修改库存，版本冲突返回409，业务不支持的变化返回422。" },
  (id: string, input: { expected_revision: number; reason: string; changes: CollaborationChange[] }, signal?: AbortSignal) => request<CollaborationPreview>(`${base}/workbooks/${encodeURIComponent(id)}/previews`, { method: "POST", body: input, signal, timeoutMs: 60_000 }),
);
export const confirmCollaborationChanges = endpoint(
  { method: "POST", path: "/api/collaboration/previews/{preview_id}/confirm", summary: "确认协作表变化并同步有效明细库存", pages: ["Excel 协作表"], response: "CollaborationPreview，status=applied", notes: "无请求体；重复确认同 preview_id 幂等，未知结果须重试同 ID。过期或版本冲突409，重载后重新预览；不覆盖原始档案。" },
  (id: string, signal?: AbortSignal) => request<CollaborationPreview>(`${base}/previews/${encodeURIComponent(id)}/confirm`, { method: "POST", signal, timeoutMs: 60_000 }),
);
export const getCollaborationHistory = endpoint(
  { method: "GET", path: "/api/collaboration/workbooks/{id}/history", summary: "管理员读取协作表修改记录", pages: ["Excel 协作表"], request: "query: page=1, page_size=50", response: "PageResult<CollaborationHistory>", notes: "记录操作人、原因、字段前后值、库存差量及确认时间。" },
  (id: string, page = 1, signal?: AbortSignal) => request<PageResult<CollaborationHistory>>(`${base}/workbooks/${encodeURIComponent(id)}/history?page=${page}&page_size=50`, { signal }),
);
