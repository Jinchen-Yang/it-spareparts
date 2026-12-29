import { type ReturnReceipt, type ReturnReceiptUpdateInput, type ReturnReceiptDemandCandidate } from "../../../../api/maintenanceOperations";
import { receiptCapacityError } from "../returnReceiptCapacity";

export const CONDITIONS = ["成品", "坏品", "废品"] as const;
/** 凭据字段上限（v1.36）：与后端 ReceiptUpdate.evidence_ref 对齐；不设原生 maxLength 静默截断。 */
const EVIDENCE_MAX = 16384;
const SN_COUNT_MAX = 1000;
export const QTY_MAX = 99999999999;

/** 行内编辑快照：touched 区分「未改（不发该字段）」与「清空（显式发 null）」。 */
export interface EditRow {
  sourceOrderId?: string | null;
  orderNo?: string | null;
  associationInvalid?: boolean;
  capacity?: ReturnReceiptDemandCandidate;
  capacityLoading?: boolean;
  capacityLoadError?: string;
  receiptId: string;
  pn: string;
  version: number;
  kind: string | undefined;
  hasSerials: boolean;
  qtyText: string;
  qtyOriginal: number;
  qty: number | null;
  qtyTouched: boolean;
  returnType?: ReturnReceipt["return_type"];
  returnTypeOriginal?: ReturnReceipt["return_type"];
  condition: string | null;
  conditionOriginal: string | null;
  conditionTouched: boolean;
  note: string;
  noteOriginal: string;
  noteTouched: boolean;
  evidence: string;
  evidenceOriginal: string;
  evidenceTouched: boolean;
  serialsText: string;
  serialsOriginal: string[];
  serialsTouched: boolean;
}

export type RowStatus = "pending" | "ok" | "conflict" | "unknown" | "failed" | "data_busy";

export interface ResultRow {
  receiptId: string;
  pn: string;
  qtyText: string;
  status: RowStatus;
  detail: string;
}

/** 提交时冻结的行计划：{id, version, payload}。结果阶段的重试只允许原样重放。 */
export interface FrozenRow {
  receiptId: string;
  pn: string;
  qtyText: string;
  version: number;
  reason: string;
  diff: Partial<ReturnReceiptUpdateInput>;
}

const parseSerials = (text: string): string[] =>
  text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);

export const toEditRow = (receipt: ReturnReceipt): EditRow => ({
  sourceOrderId: receipt.source_order_id,
  orderNo: receipt.order_no,
  associationInvalid: receipt.association_invalid,
  capacityLoading: !!receipt.source_order_id,
  receiptId: receipt.receipt_id,
  pn: receipt.pn,
  version: receipt.version,
  kind: receipt.receipt_kind,
  hasSerials: !!receipt.serial_numbers?.length,
  qtyText: Number.isFinite(Number(receipt.qty)) ? receipt.qty : "待核对",
  qtyOriginal: Number(receipt.qty),
  qty: Number.isFinite(Number(receipt.qty)) ? Number(receipt.qty) : null,
  qtyTouched: false,
  returnType: receipt.return_type,
  returnTypeOriginal: receipt.return_type,
  condition: receipt.condition ?? null,
  conditionOriginal: receipt.condition ?? null,
  conditionTouched: false,
  note: receipt.note ?? "",
  noteOriginal: (receipt.note ?? "").trim(),
  noteTouched: false,
  evidence: receipt.evidence_ref ?? "",
  evidenceOriginal: (receipt.evidence_ref ?? "").trim(),
  evidenceTouched: false,
  serialsText: receipt.serial_numbers?.length ? receipt.serial_numbers.join("\n") : "",
  serialsOriginal: receipt.serial_numbers ?? [],
  serialsTouched: false,
});

/** 行级校验：不合法行阻止该行提交，不影响其他行。 */
export function editRowError(row: EditRow): string | null {
  if (row.qtyTouched) {
    const value = row.qty;
    if (value == null || !Number.isInteger(value) || value <= 0 || value > QTY_MAX) {
      return "数量须为正整数，且不超过 99999999999";
    }
  }
  if (row.qtyTouched && row.qty != null && row.qty > row.qtyOriginal && row.sourceOrderId) {
    if (row.capacityLoading) return "需求单容量加载中，请稍候再增加数量";
    if (row.capacityLoadError) return row.capacityLoadError;
    const capacityError = receiptCapacityError(row.capacity, row.qty);
    if (capacityError) return capacityError;
  }
  if (row.evidenceTouched && row.evidence.length > EVIDENCE_MAX) {
    return `凭据超过 ${EVIDENCE_MAX} 字符上限（当前 ${row.evidence.length}），请删减后再保存`;
  }
  // SN 与「最终数量」一致性：改 qty 或改 SN 任一触碰都要按合并后的终态校验
  // （与后端 update_receipt 相同口径：qty 单独改也不能留下与 SN 不一致的行）
  if (row.serialsTouched || (row.qtyTouched && (row.hasSerials || row.serialsTouched))) {
    const serials = row.serialsTouched ? parseSerials(row.serialsText) : row.serialsOriginal;
    if (row.serialsTouched) {
      const seen = new Set<string>();
      for (const sn of serials) {
        if (!sn) return "SN 不能为空白";
        if (sn.length > 128) return `SN 长度不能超过 128（当前 ${sn.length}）：${sn.slice(0, 16)}…`;
        if (seen.has(sn)) return `SN 重复：${sn}`;
        seen.add(sn);
      }
      if (serials.length > SN_COUNT_MAX) {
        return `SN 超过单条 ${SN_COUNT_MAX} 个上限（当前 ${serials.length} 个）`;
      }
    }
    if (serials.length) {
      const finalQty = row.qtyTouched ? row.qty : row.qtyOriginal;
      if (finalQty == null || serials.length !== finalQty) {
        return `带 SN 时数量必须等于 SN 个数（当前数量 ${finalQty ?? "—"}，SN ${serials.length} 个）`;
      }
    }
  }
  return null;
}

/** 只发有实际变更的字段；后端 PATCH exclude_unset，未列字段不会被覆盖。 */
export function buildEditDiff(row: EditRow): Partial<ReturnReceiptUpdateInput> {
  const diff: Partial<ReturnReceiptUpdateInput> = {};
  if (row.qtyTouched && row.qty != null && row.qty !== row.qtyOriginal) diff.qty = row.qty;
  if (row.returnType && row.returnType !== row.returnTypeOriginal) diff.return_type = row.returnType;
  if (row.conditionTouched && row.condition !== row.conditionOriginal) {
    diff.condition = row.condition as ReturnReceiptUpdateInput["condition"];
  }
  if (row.noteTouched && row.note.trim() !== row.noteOriginal) diff.note = row.note.trim() || null;
  if (row.evidenceTouched && row.evidence.trim() !== row.evidenceOriginal) {
    diff.evidence_ref = row.evidence.trim() || null;
  }
  if (row.serialsTouched
    && parseSerials(row.serialsText).join("\n") !== row.serialsOriginal.join("\n")) {
    diff.serial_numbers = parseSerials(row.serialsText);
  }
  return diff;
}

/** 网络层无响应或 5xx 归为「结果未知」：首次可能已落库，绝不能伪称失败或成功。 */
export const errorStatus = (error: unknown): RowStatus => {
  const status = (error as { response?: { status?: number } })?.response?.status;
  const detail = (error as { response?: { data?: { detail?: { code?: string } } } })?.response?.data?.detail;
  if (status === 409) {
    if (detail?.code === "return_receipt_data_busy") return "data_busy";
    if (detail?.code === "return_capacity_exceeded" || detail?.code === "return_capacity_unknown") return "failed";
    return "conflict";
  }
  // 访问拒绝已在批次层处理。其他 4xx 是确定拒绝，无响应/5xx 仍未知。
  if (status != null && status >= 400 && status < 500) return "failed";
  return "unknown";
};

export const UNKNOWN_RETRY_HINT = "网络异常或服务错误，结果未知。可原样重试（沿用原版本号，若首次已成功将返回版本冲突），或刷新核对";
export const CONFLICT_HINT = "版本冲突：可能此前一次提交已成功，或他人已修改。请刷新核对，系统不会自动用新版本覆盖";
/** 非版本冲突的 4xx 只说明本次重试被拒。 */
export const RETRY_4XX_HINT = "本次重试被拒绝：不改变原提交「结果未知」判定，请刷新核对实际状态";
