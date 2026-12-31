import { useState } from "react";
import { ApiError } from "../../api/client";
import {
  delistXgjInventory, getXgjBatch, listXgjInventory, publishXgjInventory, submitXgjBatch, updateXgjDescription,
  type XgjBatch, type XgjBatchOperation,
} from "../../api/xgj-listings";
import { sameOperation, shopAvailable } from "./listingActions";
import { entryKey } from "./drafts";
import type { ListingConfirmation, ListingOperation, PendingBatch, Submission } from "./model";
import type { InventoryQuery } from "./useInventoryQuery";
import type { InventorySelection } from "./useInventorySelection";
import type { ListingSession } from "./useListingSession";

async function enqueue(operation: ListingOperation, signal: AbortSignal) {
  const result = operation.action === "publish"
    ? await publishXgjInventory(operation.skuId, operation.input, signal)
    : operation.action === "delist"
      ? await delistXgjInventory(operation.skuId, operation.input, signal)
      : await updateXgjDescription(operation.skuId, operation.input, signal);
  if (result?.status !== "queued" || !result.job_id) throw new ApiError(0, "未收到有效的任务回执");
}

function batchInputs(operations: ListingOperation[]): XgjBatchOperation[] {
  return operations.map((op) => {
    if (op.action === "description") throw new Error("商品图文只支持逐项提交");
    return op.action === "publish"
      ? { sku_id: op.skuId, action: "publish", payload: op.input }
      : { sku_id: op.skuId, action: "delist", payload: op.input };
  });
}

function outcomeUnknown(code: number) {
  return !code || code === 408 || code >= 500;
}

// 后台接收整批，未收到完整、匹配的回执之前只允许按原编号查回。
function batchSubmissions(pending: PendingBatch, receipt: XgjBatch): Submission[] {
  if (receipt?.request_id !== pending.id || !Array.isArray(receipt.items) || receipt.items.length !== pending.operations.length) {
    throw new ApiError(0, "批次回执不完整");
  }
  // 旧回执没有店铺，只能按 SKU 配对一次，不能把一个任务算作多家店铺都已受理。
  const legacy = receipt.items.every(item => !item.shop);
  const rows = new Map(receipt.items.map(item => [entryKey(item.sku_id, item.shop), item]));
  if (rows.size !== receipt.items.length) throw new ApiError(0, "批次回执存在重复项");
  return pending.operations.map((operation) => {
    const key = legacy ? operation.skuId : operation.key;
    const row = rows.get(key);
    if (!row || operation.action !== row.action) throw new ApiError(0, "批次回执不匹配");
    rows.delete(key);
    if (row.status === "rejected" || row.status === "failed" || row.status === "needs_review") {
      return { operation, status: "rejected", text: row.error ?? "该项未完成，请查看批次明细" };
    }
    if (!row.job_id || !["queued", "running", "done"].includes(row.status)) throw new ApiError(0, "未收到有效任务回执");
    return { operation, status: "queued", text: "已受理，进度见「我的批次」" };
  });
}

export function useSubmissions(
  query: Pick<InventoryQuery, "mutation" | "cache" | "enabled" | "queryKey" | "refresh" | "view" | "listing">,
  selection: Pick<InventorySelection, "setSelected" | "setConfirmation" | "setBatchError">,
  state: Pick<ListingSession, "session" | "writing" | "setFeedback" | "rowForShop">,
) {
  const { mutation, cache, enabled, queryKey, refresh, view } = query;
  const { setSelected, setConfirmation, setBatchError } = selection;
  const { session, writing, setFeedback, rowForShop } = state;
  const [receipt, setReceipt] = useState<XgjBatch>();
  const [pending, setPending] = useState(session.pending);
  const [canReplay, setCanReplay] = useState(false);
  const [batchResult, setBatchResult] = useState<Submission[]>();
  const [progress, setProgress] = useState<{ completed: number; total: number }>();

  const canSubmitBatch = (batch: PendingBatch) =>
    enabled && batch.operations.every(op => shopAvailable(op.shop, query.listing.data?.shops));

  async function runBatch(batch: PendingBatch, lookup = false) {
    if (mutation.current || (!lookup && !canSubmitBatch(batch))) return;
    const controller = new AbortController();
    mutation.current = controller;
    session.pending = batch;
    setConfirmation(undefined);
    setBatchResult(undefined);
    setCanReplay(false);
    setBatchError(undefined);
    setProgress({ completed: 0, total: batch.operations.length });
    try {
      const result = lookup
        ? await getXgjBatch(batch.id, controller.signal)
        : await submitXgjBatch(batch.id, batchInputs(batch.operations), controller.signal);
      if (controller.signal.aborted) return;
      const submissions = batchSubmissions(batch, result);
      session.pending = undefined;
      setPending(undefined);
      setReceipt(result);
      cache.setQueryData(["xgj-batch", result.request_id], result);
      const next = { ...session.feedback };
      const skuStatuses = new Map<string, boolean>();
      for (const submission of submissions) {
        next[submission.operation.key] = submission;
        const prev = skuStatuses.get(submission.operation.skuId) ?? true;
        skuStatuses.set(submission.operation.skuId, prev && submission.status === "queued");
      }
      session.feedback = next;
      setFeedback(next);
      setSelected((old) => new Map(Array.from(old).filter(([id]) => skuStatuses.get(id) !== true)));
      await refresh();
    } catch (error) {
      if (controller.signal.aborted) return;
      const code = error instanceof ApiError ? error.status : 0;
      if (lookup || outcomeUnknown(code)) {
        setPending(batch);
        setCanReplay(lookup && code === 404);
        if (lookup) setBatchError(code === 404 ? "暂时未查到回执，可稍后再核对或用原批次号重试" : "回查失败，请稍后再核对");
      } else {
        session.pending = undefined;
        setPending(undefined);
        setBatchError(error instanceof Error ? error.message : "批次提交失败");
      }
    } finally {
      if (!controller.signal.aborted) setProgress(undefined);
      mutation.current = null;
    }
  }

  async function submit(approved: ListingConfirmation, batchChanged: boolean) {
    if (!enabled || mutation.current || batchChanged) return;
    if (approved.requestId) {
      await runBatch({ id: approved.requestId, operations: approved.operations });
      return;
    }
    const bulk = approved.skipped !== undefined;
    const approvedView = view.current;
    const controller = new AbortController();
    mutation.current = controller;
    setConfirmation(undefined);
    setProgress({ completed: 0, total: approved.operations.length });
    if (bulk) setBatchResult(undefined);
    const results: Submission[] = [];
    function record(result: Submission) {
      results.push(result);
      session.feedback = { ...session.feedback, [result.operation.key]: result };
      setFeedback(session.feedback);
      setProgress({ completed: results.length, total: approved.operations.length });
    }
    let stopped = false;
    try {
      for (const operation of approved.operations) {
        if (controller.signal.aborted) return;
        const current = cache.getQueryData<Awaited<ReturnType<typeof listXgjInventory>>>(queryKey);
        if (stopped || view.current !== approvedView || !current?.enabled || cache.getQueryState(queryKey)?.status === "error") {
          record({ operation, status: "not_sent", text: "未提交，请刷新核对后再操作" });
          continue;
        }
        if (bulk) {
          const base = current.items.find(({ sku_id }) => sku_id === operation.skuId);
          const currentOperation = base && rowForShop(base, operation.shop).row.actions[operation.action];
          if (!sameOperation(operation, currentOperation)) {
            record({ operation, status: "rejected", text: "库存或挂牌信息已变化，请重新确认" });
            continue;
          }
        }
        writing.current = operation;
        try {
          await enqueue(operation, controller.signal);
          if (controller.signal.aborted) return;
          record({ operation, status: "queued", text: "任务已提交" });
        } catch (error) {
          if (controller.signal.aborted) return;
          const code = error instanceof ApiError ? error.status : 0;
          const unknown = outcomeUnknown(code);
          record({
            operation,
            status: unknown ? "unknown" : "rejected",
            text: unknown ? "提交结果未知，请刷新核对后再操作" : error instanceof Error ? error.message : "操作未完成",
          });
          stopped = unknown || code === 401 || code === 403;
        } finally {
          writing.current = undefined;
        }
      }
      if (bulk) setBatchResult(results);
      const submitted = results.filter(({ status }) => status === "queued").map(({ operation }) => operation.skuId);
      setSelected((old) => {
        const next = new Map(old);
        submitted.forEach((skuId) => next.delete(skuId));
        return next;
      });
      await refresh();
    } finally {
      if (!controller.signal.aborted) setProgress(undefined);
      mutation.current = null;
    }
  }

  return { receipt, pending, canReplay: canReplay && !!pending && canSubmitBatch(pending),
    batchResult, setBatchResult, progress, runBatch, submit };
}
