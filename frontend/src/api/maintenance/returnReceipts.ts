import { api } from "../../api";
import { receiptWriteConfig } from "../receiptWriteConfig";
import type { MaintenanceCategoryFilterInput } from "./categories";
import { categoryFilterParams } from "./categories";

// ---------------------------------------------------------------------------
// 返还收货台账（2026-09-11 口径：项目必选 / 需求单可选 / PN 不限原领用 /
// 按数量统计 / 可修改作废 + 审计；登记即视为已收到返件）
// ---------------------------------------------------------------------------

export type ReceiptReturnType = "unused" | "replaced";

export interface ReturnReceipt {
  receipt_id: string;
  project_id: string;
  source: "rkd_import" | "manual" | string;
  source_order_id: string | null;
  association_invalid?: boolean;
  order_no: string | null;
  batch_id: string | null;
  head_no: string;
  head_row_id?: string | null;
  source_ref?: string | null;
  part_id: number | null;
  pn: string;
  description: string | null;
  components?: { row_id: string; pn: string; description: string | null; qty: string | number; condition: string | null }[];
  receipt_kind?: "part" | "machine" | "component";
  return_type?: ReceiptReturnType | null;
  review_required?: boolean;
  /**三位小数字符串（后端 _qty 约定）；手工登记恒为整数。 */
  qty: string;
  /**逐件 SN 凭证（v1.36）：非空时长度恒等于数量；导入行/未登记者为空数组。 */
  serial_numbers?: string[];
  /** 导入来源中的备件/整机 SN，仅展示，不参与逐件 SN 数量校验。 */
  source_serial_number?: string | null;
  condition: "成品" | "坏品" | "废品" | string | null;
  note: string | null;
  evidence_ref: string | null;
  occurred_at: string | null;
  line_status: "active" | "voided" | string;
  version: number;
  created_by: string;
  /** 当前账号姓名；原始 created_by 继续作为审计身份。 */
  created_by_name?: string | null;
  created_at: string | null;
  updated_by: string | null;
  updated_at: string | null;
  voided_by: string | null;
  voided_at: string | null;
  void_reason: string | null;
}

export interface ReturnReceiptDemandTotal {
  source_order_id: string;
  order_no: string | null;
  qty: string | null;
}

export interface ReturnReceiptSummary {
  project_id: string;
  project_total_qty: string | null;
  unassigned_qty: string | null;
  by_demand: ReturnReceiptDemandTotal[];
}

export interface ReturnReceiptSearchResult {
  total: number;
  page: number;
  page_size: number;
  items: ReturnReceipt[];
}

export interface ReturnReceiptCreateInput {
  pn: string;
  qty: number;
  return_type?: ReceiptReturnType | null;
  wbdd_no?: string | null;
  source_order_id?: string | null;
  part_id?: number | null;
  description?: string | null;
  condition?: "成品" | "坏品" | "废品" | null;
  note?: string | null;
  evidence_ref?: string | null;
  serial_numbers?: string[] | null;
  idempotency_key?: string | null;
}

export interface ReturnReceiptUpdateInput {
  return_type?: ReceiptReturnType | null;
  project_id?: string;
  description?: string | null;
  version: number;
  reason: string;
  wbdd_no?: string | null;
  source_order_id?: string | null;
  confirm_qty?: boolean;
  pn?: string;
  part_id?: number | null;
  qty?: number;
  condition?: "成品" | "坏品" | "废品" | null;
  note?: string | null;
  evidence_ref?: string | null;
  serial_numbers?: string[] | null;
}

export interface ReturnReceiptAuditEntry {
  id: number;
  project_id: string;
  entity_id: string;
  action: string;
  before_json: Record<string, unknown> | null;
  after_json: Record<string, unknown> | null;
  reason: string;
  operated_by: string;
  operated_at: string | null;
}

const returnReceiptBase = (projectId: string) =>
  `/maintenance/projects/stable/${encodeURIComponent(projectId)}/return-receipts`;

export interface ReturnReceiptDemandCandidate {
  source_order_id: string;
  order_no: string;
  duplicate_order_no?: boolean;
  order_date: string | null;
  receiver_address?: string | null;
  demand_qty: string | null;
  received_qty: string | null;
  remaining_qty: string | null;
  /** 编辑时排除自身，可保留历史超量原数；只是预检快照，服务端仍锁后复验。 */
  max_qty: string | null;
  is_current: boolean;
  basis_state: "complete" | "incomplete" | "inactive" | "ownership_conflict";
}

export const getReturnReceiptDemands = (
  projectId: string,
  input: { page?: number; page_size?: number; q?: string; part_id?: number; receipt_id?: string; transfer_from_project_id?: string } = {},
) =>
  api.get<{ rows: ReturnReceiptDemandCandidate[]; total: number; page: number; page_size: number }>(
    `/maintenance/projects/stable/${encodeURIComponent(projectId)}/return-receipt-demands`,
    { params: {
      page: input.page ?? 1, page_size: input.page_size ?? 100,
      ...(input.q?.trim() ? { q: input.q.trim() } : {}),
      ...(input.part_id ? { part_id: input.part_id } : {}),
      ...(input.receipt_id ? { receipt_id: input.receipt_id } : {}),
      ...(input.transfer_from_project_id ? { transfer_from_project_id: input.transfer_from_project_id } : {}),
    } },
  );

export const getReturnReceiptSummary = (projectId: string) =>
  api.get<ReturnReceiptSummary>(`/maintenance/projects/stable/${encodeURIComponent(projectId)}/return-receipt-summary`);

export const searchReturnReceipts = (
  projectId: string,
  input: {
    page?: number;
    page_size?: number;
    line_status?: "active" | "voided" | "all";
    q?: string;
    receipt_id?: string;
    source_order_id?: string;
    source?: "rkd_import" | "manual";
    unassigned?: boolean;
  } & MaintenanceCategoryFilterInput = {},
) => api.get<ReturnReceiptSearchResult>(returnReceiptBase(projectId), {
  params: {
    ...categoryFilterParams(input),
    page: input.page ?? 1,
    page_size: input.page_size ?? 50,
    line_status: input.line_status ?? "active",
    ...(input.receipt_id ? { receipt_id: input.receipt_id } : {}),
    ...(input.q?.trim() ? { q: input.q.trim() } : {}),
    ...(input.source_order_id ? { source_order_id: input.source_order_id } : {}),
    ...(input.source ? { source: input.source } : {}),
    ...(input.unassigned ? { unassigned: true } : {}),
  },
});

export const createReturnReceipt = (
  projectId: string,
  input: ReturnReceiptCreateInput,
) => api.post<ReturnReceipt & { replayed: boolean }>(returnReceiptBase(projectId), input, receiptWriteConfig());

export const updateReturnReceipt = (
  receiptId: string,
  input: ReturnReceiptUpdateInput,
) => api.patch<ReturnReceipt>(
  `/maintenance/return-receipts/${encodeURIComponent(receiptId)}`,
  input,
  receiptWriteConfig(),
);

export const voidReturnReceipt = (
  receiptId: string,
  input: { version: number; reason: string },
) => api.post<ReturnReceipt>(
  `/maintenance/return-receipts/${encodeURIComponent(receiptId)}/void`,
  input,
  receiptWriteConfig(),
);

export const getReturnReceiptAudit = (receiptId: string) =>
  api.get<{ receipt_id: string; items: ReturnReceiptAuditEntry[] }>(
    `/maintenance/return-receipts/${encodeURIComponent(receiptId)}/audit`,
  );
