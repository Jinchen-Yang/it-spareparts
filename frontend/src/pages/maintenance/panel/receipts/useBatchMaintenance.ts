import { useRef, useState } from "react";
import { App } from "antd";
import { type ReturnReceipt, type ReturnReceiptUpdateInput, getReturnReceiptDemands, updateReturnReceipt, voidReturnReceipt } from "../../../../api/maintenanceOperations";
import { readError } from "../panelUtils";
import { isPanelAccessError, usePanelOwner } from "../panelAccess";
import {
  type EditRow, type RowStatus, type ResultRow, type FrozenRow, toEditRow, editRowError, buildEditDiff, errorStatus, UNKNOWN_RETRY_HINT, CONFLICT_HINT, RETRY_4XX_HINT,
} from "./batchMaintenance";

export interface BatchMaintenanceProps {
  mode: "update" | "void";
  /** 当前勾选且有效的返还记录（父级已过滤已作废行；打开弹窗时冻结快照）。 */
  receipts: ReturnReceipt[];
  onDone: () => Promise<void>;
  onAccessDenied?: () => void;
  canContinue?: () => boolean;
}

export function useBatchMaintenance({ mode, receipts, onDone, onAccessDenied, canContinue }: BatchMaintenanceProps) {
  const { message } = App.useApp();
  const isVoid = mode === "void";
  const [open, setOpen] = useState(false);
  const [phase, setPhase] = useState<"edit" | "results">("edit");
  const [rows, setRows] = useState<EditRow[]>([]);
  const [reason, setReason] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [results, setResults] = useState<ResultRow[]>([]);
  const lockRef = useRef(false);
  const frozenRef = useRef<FrozenRow[]>([]);
  const { checkOwner, sessionChanged, invalidate } = usePanelOwner(onAccessDenied, open, canContinue);
  // 容量预检和写入共享一次弹窗的授权。任一请求失权，都不能再发下一行。
  const seqRef = useRef(0);
  const isCurrent = (seq: number, error?: unknown) => {
    if (seq !== seqRef.current || !checkOwner()) return false;
    if (!isPanelAccessError(error)) return true;
    invalidate();
    return false;
  };

  const busy = submitting || retryingId !== null;

  const patchRow = (receiptId: string, patch: Partial<EditRow>) => {
    setRows((prev) => prev.map((row) => (row.receiptId === receiptId ? { ...row, ...patch } : row)));
  };

  const planOf = (reasonTrim: string) => {
    if (isVoid) {
      return rows.map((row) => ({ row, diff: {} as Partial<ReturnReceiptUpdateInput>, skip: null as string | null }));
    }
    return rows.map((row) => {
      const error = editRowError(row);
      if (error) return { row, diff: null, skip: error };
      const diff = buildEditDiff(row);
      if (!Object.keys(diff).length) return { row, diff: null, skip: "未作任何修改，未提交" };
      return { row, diff, skip: null };
    }).map((item) => ({ ...item, diff: item.diff ?? {} as Partial<ReturnReceiptUpdateInput> }));
  };

  const sendableCount = (() => {
    if (!open || phase !== "edit") return 0;
    const reasonTrim = reason.trim();
    if (!reasonTrim) return 0;
    return planOf(reasonTrim).filter((item) => !item.skip).length;
  })();

  const markResult = (receiptId: string, patch: Partial<ResultRow>) => {
    setResults((prev) => prev.map((row) => (row.receiptId === receiptId ? { ...row, ...patch } : row)));
  };

  const sendRow = async (item: FrozenRow) => {
    if (isVoid) {
      await voidReturnReceipt(item.receiptId, { version: item.version, reason: item.reason });
    } else {
      await updateReturnReceipt(item.receiptId, { version: item.version, reason: item.reason, ...item.diff });
    }
  };

  const describeError = (error: unknown, status: RowStatus): string => {
    if (status === "conflict") return `${CONFLICT_HINT}（${readError(error, "版本冲突")}）`;
    if (status === "unknown") return `${UNKNOWN_RETRY_HINT}（${readError(error, "网络异常")}）`;
    return readError(error, "提交被拒绝");
  };

  /** 用本次提交的最终局部结果算汇总提示——不读 state（闭包里还是初始空数组）。 */
  const summarize = (finalRows: ResultRow[]) => {
    const counts = finalRows.reduce<Record<RowStatus, number>>(
      (acc, row) => ({ ...acc, [row.status]: acc[row.status] + 1 }),
      { pending: 0, ok: 0, conflict: 0, unknown: 0, failed: 0, data_busy: 0 },
    );
    const label = isVoid ? "批量作废" : "批量修改";
    if (counts.ok === finalRows.length && finalRows.length > 0) {
      message.success(`${label}完成：${counts.ok} 条`);
    } else {
      const unsubmittedCount = counts.failed + counts.data_busy;
      const parts = [
        counts.ok ? `成功 ${counts.ok}` : null,
        counts.conflict ? `冲突 ${counts.conflict}` : null,
        counts.unknown ? `结果未知 ${counts.unknown}` : null,
        unsubmittedCount ? `未提交 ${unsubmittedCount}` : null,
      ].filter(Boolean);
      message.warning(`${label}结束：${parts.join("，")}；请按行核对结果`);
    }
  };

  const submitAll = async () => {
    // 同步锁：双击的第二次点击在 state 刷新前就应被挡下
    if (lockRef.current || !checkOwner()) return;
    const reasonTrim = reason.trim();
    if (!reasonTrim) {
      message.error(isVoid ? "批量作废必须填写共同原因" : "批量修改必须填写共同原因");
      return;
    }
    const plan = planOf(reasonTrim);
    const sendable = plan.filter((item) => !item.skip);
    if (!sendable.length) {
      message.warning("没有可提交的行：请先修改字段（或核对行内校验）");
      return;
    }
    lockRef.current = true;
    const mySeq = seqRef.current;
    setSubmitting(true);
    frozenRef.current = sendable.map(({ row, diff }) => ({
      receiptId: row.receiptId,
      pn: row.pn,
      qtyText: row.qtyText,
      version: row.version,
      reason: reasonTrim,
      diff,
    }));
    const finalRows: ResultRow[] = plan.map(({ row, skip }) => ({
      receiptId: row.receiptId,
      pn: row.pn,
      qtyText: row.qtyText,
      status: skip ? "failed" : "pending",
      detail: skip ?? "等待提交",
    }));
    setResults(finalRows);
    setPhase("results");
    for (const item of frozenRef.current) {
      if (!isCurrent(mySeq)) return;
      try {
        await sendRow(item);
        if (!isCurrent(mySeq)) return;
        const target = finalRows.find((row) => row.receiptId === item.receiptId);
        if (target) { target.status = "ok"; target.detail = "已提交"; }
        setResults([...finalRows]);
      } catch (error) {
        if (!isCurrent(mySeq, error)) return;
        const status = errorStatus(error);
        const target = finalRows.find((row) => row.receiptId === item.receiptId);
        if (target) { target.status = status; target.detail = describeError(error, status); }
        setResults([...finalRows]);
      }
    }
    if (!isCurrent(mySeq)) return;
    setSubmitting(false);
    lockRef.current = false;
    summarize(finalRows);
  };

  const retryRow = async ({ receiptId, status: previousStatus }: ResultRow) => {
    // 同步锁（与 submitAll 同一 lockRef）：双击重试在 state 刷新前就被挡下
    if (lockRef.current || !checkOwner()) return;
    const item = frozenRef.current.find((row) => row.receiptId === receiptId);
    if (!item) return;
    lockRef.current = true;
    const mySeq = seqRef.current;
    setRetryingId(receiptId);
    markResult(receiptId, { detail: previousStatus === "unknown"
      ? "正在原样重试（沿用原版本号，若首次已成功将返回版本冲突）…"
      : "正在原样重试（沿用原版本号）…" });
    try {
      await sendRow(item);
      if (!isCurrent(mySeq)) return;
      markResult(receiptId, { status: "ok", detail: "已提交" });
    } catch (error) {
      if (!isCurrent(mySeq, error)) return;
      const status = errorStatus(error);
      if (previousStatus === "unknown" && (status === "data_busy" || status === "failed")) {
        markResult(receiptId, {
          status: "unknown",
          detail: `${RETRY_4XX_HINT}（${readError(error, "重试被拒绝")}）`,
        });
      } else {
        markResult(receiptId, { status, detail: describeError(error, status) });
      }
    } finally {
      if (isCurrent(mySeq)) {
        lockRef.current = false;
        setRetryingId(null);
      }
    }
  };

  const loadCapacity = async (receipt: ReturnReceipt, seq: number) => {
    if (!isCurrent(seq)) return;
    try {
      const response = await getReturnReceiptDemands(receipt.project_id, {
        receipt_id: receipt.receipt_id, page: 1, page_size: 100,
      });
      if (!isCurrent(seq)) return;
      const capacity = response.data.rows.find((candidate) => candidate.source_order_id === receipt.source_order_id);
      patchRow(receipt.receipt_id, { capacity, capacityLoading: false, capacityLoadError: undefined });
    } catch (error) {
      if (!isCurrent(seq, error)) return;
      patchRow(receipt.receipt_id, { capacityLoading: false, capacityLoadError: readError(error, "需求单容量加载失败，请重试后再增加数量") });
    }
  };

  const openModal = () => {
    if (!checkOwner()) return;
    const seq = ++seqRef.current;
    setRows(receipts.map(toEditRow));
    setReason("");
    setResults([]);
    setPhase("edit");
    frozenRef.current = [];
    setOpen(true);
    if (!isVoid) receipts.filter((receipt) => receipt.source_order_id).forEach((receipt) => { void loadCapacity(receipt, seq); });
  };

  const close = () => {
    if (busy || !checkOwner()) return;
    ++seqRef.current;
    setOpen(false);
    // ok/conflict/unknown 都意味着服务端状态可能已变（conflict 可能是首次重试已成功）→ 刷新父列表
    if (results.some((row) => row.status === "ok" || row.status === "conflict" || row.status === "unknown")) void onDone();
  };

  const counts = results.reduce<{ ok: number; conflict: number; unknown: number }>(
    (acc, row) => ({
      ok: acc.ok + (row.status === "ok" ? 1 : 0),
      conflict: acc.conflict + (row.status === "conflict" ? 1 : 0),
      unknown: acc.unknown + (row.status === "unknown" ? 1 : 0),
    }),
    { ok: 0, conflict: 0, unknown: 0 },
  );

  const retryCapacity = (row: EditRow) => {
    const receipt = receipts.find((item) => item.receipt_id === row.receiptId);
    if (!receipt) return;
    patchRow(row.receiptId, { capacityLoading: true });
    void loadCapacity(receipt, seqRef.current);
  };
  const refresh = () => { if (checkOwner()) void onDone(); };

  return {
    isVoid, open, openModal, close, phase, rows, reason, setReason,
    submitting, retryingId, results, busy, patchRow, sendableCount,
    submitAll, retryRow, retryCapacity, refresh, counts, sessionChanged,
  };
}
