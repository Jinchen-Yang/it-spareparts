import type { MutableRefObject } from "react";
import {
  type ReturnReceipt, type ReturnReceiptCreateInput, type ReturnReceiptDemandCandidate,
  createReturnReceipt, updateReturnReceipt,
} from "../../../../api/maintenanceOperations";
import { receiptCapacityError } from "../returnReceiptCapacity";

export const CONDITIONS = ["成品", "坏品", "废品"] as const;

/** 凭据字段上限（v1.36）：与后端 _EVIDENCE_REF_MAX 对齐。 */
export const EVIDENCE_MAX = 16384;
export type Condition = (typeof CONDITIONS)[number];

export interface ReceiptFormValues {
  project_id: string;
  return_type?: ReturnReceipt["return_type"];
  source_order_id?: string | null;
  confirm_qty?: boolean;
  qty?: number;
  condition?: Condition | null;
  note?: string;
  evidence_ref?: string;
  reason?: string;
  serials_text?: string;
}

export interface PickedPart {
  part_id: number | null;
  pn: string;
  description: string | null;
}

export interface CreateAttempt {
  content: string;
  payload: ReturnReceiptCreateInput;
  unresolved: boolean;
}

interface ReceiptCommand {
  projectId: string;
  values: ReceiptFormValues;
  pickedPart: PickedPart;
  editing: ReturnReceipt | null;
  demand?: ReturnReceiptDemandCandidate;
  createAttempt: MutableRefObject<CreateAttempt | null>;
}

/** 保存前复核容量、序列号和关联，结果未知时只允许原命令复用原回执键。 */
export async function saveReceipt({
  projectId, values, pickedPart, editing, demand, createAttempt,
}: ReceiptCommand): Promise<{ error: string } | { message: string }> {
  // SN 凭证（v1.36）：非空时逐行 trim/去重，且数量必须等于 SN 行数（与后端一致）
  const serialsRaw = (values.serials_text ?? "").split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  const finalQty = editing ? (values.qty ?? Number(editing.qty)) : values.qty!;
  const sameDemand = editing && values.project_id === editing.project_id && values.source_order_id === editing.source_order_id;
  // 原数量无效时没有可信的容量快照，由后端排除本行后在锁内复核。
  const checkOnServer = sameDemand && (!Number.isFinite(Number(editing.qty)) || finalQty <= Number(editing.qty));
  const association = {
    source_order_id: values.source_order_id ?? null,
    wbdd_no: demand?.order_no ?? (sameDemand ? editing.order_no : null),
  };
  if (serialsRaw.length && serialsRaw.length !== finalQty) {
    return { error: `带 SN 时数量必须等于 SN 个数（当前数量 ${finalQty}，SN ${serialsRaw.length} 个）` };
  }
  const serialSet = new Set(serialsRaw);
  if (serialSet.size !== serialsRaw.length) {
    return { error: "SN 存在重复，请核对后重试" };
  }
  if (serialsRaw.length > 1000) {
    return { error: `SN 超过单条 1000 个上限（当前 ${serialsRaw.length}），请拆分成多条登记` };
  }
  // 单号由候选派生，满额后可能已不在候选中。按全部可编辑字段及稳定 ID 识别原命令。
  const registration = {
    pn: pickedPart.pn,
    qty: values.qty!,
    return_type: values.return_type,
    source_order_id: association.source_order_id,
    part_id: pickedPart.part_id,
    description: pickedPart.description,
    condition: values.condition ?? null,
    note: values.note?.trim() || null,
    evidence_ref: values.evidence_ref?.trim() || null,
    serial_numbers: serialsRaw.length ? serialsRaw : null,
  };
  const content = JSON.stringify(registration);
  const previous = !editing && createAttempt.current?.content === content ? createAttempt.current : null;
  // 服务端先查幂等回执，再检查新增容量。明确拒绝和内容变更不能绕过本地预检。
  if (values.source_order_id && !checkOnServer && !previous?.unresolved) {
    const capacityError = receiptCapacityError(demand, finalQty);
    if (capacityError) return { error: capacityError };
  }
  if (editing) {
    await updateReturnReceipt(editing.receipt_id, {
      project_id: values.project_id,
      version: editing.version,
      reason: values.reason!.trim(),
      ...association,
      ...(values.confirm_qty && finalQty === Number(editing.qty) ? { confirm_qty: true } : {}),
      // 历史型号可能已停用或改名。沿用原关联时不触发重新选型校验。
      ...(pickedPart.part_id == null || pickedPart.pn !== editing.pn || pickedPart.part_id !== editing.part_id
        ? pickedPart : {}),
      ...(values.qty !== Number(editing.qty) ? { qty: values.qty! } : {}),
      ...(values.return_type && values.return_type !== editing.return_type ? { return_type: values.return_type } : {}),
      ...((values.condition ?? null) !== editing.condition ? { condition: values.condition ?? null } : {}),
      note: values.note?.trim() || null,
      evidence_ref: values.evidence_ref?.trim() || null,
      ...(editing.receipt_kind !== "machine" && (serialsRaw.length || editing.serial_numbers?.length)
        ? { serial_numbers: serialsRaw }
        : {}),
    });
    return { message: "返还记录已修改" };
  }
  const payload = previous?.payload ?? {
    ...registration,
    wbdd_no: association.wbdd_no,
    idempotency_key: `return-${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`}`,
  };
  const attempt = { content, payload, unresolved: true };
  createAttempt.current = attempt;
  const response = await createReturnReceipt(projectId, payload).catch((error: unknown) => {
    const status = (error as { response?: { status?: number } })?.response?.status;
    // 后续请求被拒不能证明先前丢失响应的登记未落库。
    if (!previous?.unresolved && status && status >= 400 && status < 500 && status !== 408) {
      attempt.unresolved = false;
    }
    throw error;
  });
  return { message: response.data.replayed ? "重复提交：返回已有登记，未重复计数" : "返还已登记" };
}
