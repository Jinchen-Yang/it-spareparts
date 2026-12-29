import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { isPanelAccessError } from "../panelAccess";
import { App } from "antd";
import { createReturnReceipt, type ReceiptReturnType } from "../../../../api/maintenanceOperations";
import { raw, readError } from "../panelUtils";
import { useReceiptDemandPages } from "../useReceiptDemandPages";
import { receiptCapacityError } from "../returnReceiptCapacity";
import {
  uuid, fingerprintOf, type BatchLine, type ResultRow, parseBatchText, validateLineConstraints, isDefiniteRejection, type SubmitSession, canRetry,
} from "./batchEntry";

export interface BatchEntryProps {
  projectId: string;
  onDone: () => Promise<void>;
  onAccessDenied?: () => void;
  blocked?: boolean;
  canContinue?: () => boolean;
}

export function useBatchEntry({ projectId, onDone, onAccessDenied, blocked, canContinue }: BatchEntryProps) {
  const { message } = App.useApp();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [returnTypes, setReturnTypes] = useState<Record<string, ReceiptReturnType>>({});
  const [phase, setPhase] = useState<"input" | "preview" | "results">("input");
  const [submitting, setSubmitting] = useState(false);
  const [results, setResults] = useState<ResultRow[]>([]);
  const [sourceOrderId, setSourceOrderId] = useState<string | null>(null);
  /** 当前有效提交会话；projectId 切换 / unmount / close / 新批次将其置 null */
  const sessionRef = useRef<SubmitSession | null>(null);
  /**
   * 同步防双击锁（React setState 异步不可靠）。只在两处清零：会话拥有者的循环正常跑完、
   * 失效方（projectId 切换 / unmount 的 effect）。过期异步任务绝不触碰本 ref——否则
   * 旧项目的迟到 Promise 会把新项目刚拿到的锁误清掉。
   */
  const busyRef = useRef(false);
  const [interrupted, setInterrupted] = useState(false);

  // 失权后只保留内存中的行身份。已发出但未确认的行（含上轮未知）不能降为“未提交”。
  const stopBatch = useCallback(() => {
    const inFlight = sessionRef.current?.inFlight;
    if (busyRef.current) setInterrupted(true);
    sessionRef.current = null;
    busyRef.current = false;
    setSubmitting(false);
    setResults((rows) => rows.map((row) => {
      if (row.status !== "pending") return row;
      const unknown = row.wasUnknown || row.idempotencyKey === inFlight;
      return { ...row, status: unknown ? "unknown" : "skipped", wasUnknown: unknown };
    }));
  }, []);
  const denyAccess = useCallback(() => {
    stopBatch();
    onAccessDenied?.();
  }, [onAccessDenied, stopBatch]);
  const candidates = useReceiptDemandPages(denyAccess, () => sourceOrderId);
  const { cancel: cancelCandidates, checkOwner, sessionChanged } = candidates;

  // 父台账失权时卸下弹窗，保留行回执、未知键及草稿，重新授权后由用户明确重开。
  useLayoutEffect(() => {
    if (!blocked) return;
    cancelCandidates();
    stopBatch();
    setOpen(false);
  }, [blocked, cancelCandidates, stopBatch]);

  const lines = useMemo(() => parseBatchText(text), [text]);
  const lineError = (line: BatchLine) => line.error || validateLineConstraints(line);
  const validLines = lines.filter((line) => !lineError(line));
  const errorCount = lines.length - validLines.length;
  const missingTypes = validLines.filter((line) => !returnTypes[line.key]).length;
  /** 预览件数只累计实际可提交行（parse 与约束预检都通过），避免夸大 */
  const totalQty = validLines.reduce(
    (sum, line) => sum + (line.serials.length || line.qty || 0),
    0,
  );

  const selectedDemand = sourceOrderId ? candidates.cache.current.get(sourceOrderId)?.capacity : undefined;
  const capacityError = sourceOrderId ? receiptCapacityError(selectedDemand, totalQty) : null;

  // unmount：立即失效在途会话——旧 Promise 迟到时循环直接退出，不再发后续行、不写状态
  useEffect(() => () => { sessionRef.current = null; }, []);

  // projectId 变化 = 组件被复用于新项目：立即失效旧会话（在途回调作废、锁由这里清）、
  // 清空并关闭界面。旧项目保留的结果/幂等键一并丢弃，防跨项目污染。
  useEffect(() => {
    sessionRef.current = null;
    busyRef.current = false;
    setSubmitting(false);
    setInterrupted(false);
    cancelCandidates();
    setSourceOrderId(null);
    setText("");
    setReturnTypes({});
    setResults([]);
    setPhase("input");
    setOpen(false);
  }, [projectId, cancelCandidates]);

  /** 关闭只隐藏：保留 results（含 unknown/failed 行的 key 与冻结 payload）与草稿，重开可继续同批重试 */
  const close = () => {
    if (busyRef.current) return; // 提交期间拒绝关闭（防未知成功后重开盲重复）
    sessionRef.current = null;
    cancelCandidates();
    setOpen(false);
    const hadSuccess = results.some((r) => r.status === "ok" || r.status === "replayed");
    if (hadSuccess) void onDone();
  };

  /**
   * 显式开新批次：清掉本批结果与重试身份（按钮旁的提示说明后果）。
   * 存在 unknown 行时禁止开新批次——旧 key 一丢，若服务器其实已登记，同内容新 key
   * 提交就是重复登记；必须先点「重试」用原 key 核对出确定结果（failed 行无此风险：
   * 服务器确定没登记）。busyRef 是同步守卫（setState 异步不可靠）。
   */
  const startNewBatch = () => {
    if (busyRef.current || !checkOwner()) return;
    if (results.some((r) => r.status === "unknown")) return;
    sessionRef.current = null;
    setInterrupted(false);
    setResults([]);
    setText("");
    setReturnTypes({});
    setSourceOrderId(null);
    candidates.start(projectId);
    setPhase("input");
  };

  /**
   * 提交（首轮或重试）。首轮：行身份 = 批次 UUID + 行序号，一次生成永不重算；
   * 重试：直接复用先前 ResultRow 保存的 key 与冻结 payload（不重算、不从可编辑文本取）。
   * 过期会话（isCurrent=false）的循环路径只 return：不碰 busyRef、不碰任何 state/ref。
   */
  const submitAll = async (retry: boolean) => {
    if (busyRef.current || candidates.denied || !checkOwner() || canContinue?.() === false) return;
    let pendingRows: ResultRow[];
    let ordered: ResultRow[];
    if (retry) {
      const failed = results.filter(canRetry);
      if (!failed.length) return;
      const failedKeys = new Set(failed.map((r) => r.idempotencyKey));
      pendingRows = failed.map((r) => ({ ...r, status: "pending", detail: "" }));
      // 成功行原位保留展示；重试行保持原行序，key/payload 原样复用
      ordered = results.map((r) =>
        failedKeys.has(r.idempotencyKey) ? { ...r, status: "pending" as const, detail: "" } : r);
    } else {
      if (capacityError || !validLines.length || missingTypes) return;
      const batchId = uuid();
      pendingRows = validLines.map((line, i) => {
        const fingerprint = fingerprintOf(line, selectedDemand, returnTypes[line.key]);
        return {
          idempotencyKey: `br-${batchId}-${i}`,
          fingerprint,
          pn: line.pn,
          qty: fingerprint.qty,
          status: "pending" as const,
          wasUnknown: false,
          detail: "",
        };
      });
      ordered = pendingRows;
    }

    const mySession: SubmitSession = { projectId };
    sessionRef.current = mySession;
    const isCurrent = () => sessionRef.current === mySession && checkOwner() && canContinue?.() !== false;
    busyRef.current = true;
    setResults([...ordered]);
    setPhase("results");
    setSubmitting(true);

    const rows = [...ordered];
    let okCount = 0;
    for (const row of pendingRows) {
      // 会话已失效（项目切换/unmount/关闭）：立即退出。锁与状态由失效方负责清理，
      // 这里绝不递减 busyRef、绝不 setResults/setSubmitting——不能污染新会话。
      if (!isCurrent()) return;
      mySession.inFlight = row.idempotencyKey;
      try {
        const response = await createReturnReceipt(mySession.projectId, {
          pn: row.fingerprint.pn,
          wbdd_no: row.fingerprint.wbddNo,
          source_order_id: row.fingerprint.sourceOrderId,
          return_type: row.fingerprint.returnType,
          qty: row.fingerprint.qty,
          serial_numbers: row.fingerprint.serials.length ? row.fingerprint.serials : null,
          idempotency_key: row.idempotencyKey,
        });
        if (!isCurrent()) return;
        const idx = rows.findIndex((r) => r.idempotencyKey === row.idempotencyKey);
        rows[idx] = {
          ...row,
          status: response.data.replayed ? "replayed" : "ok",
          detail: response.data.replayed
            ? "重复提交：返回已有登记"
            : raw(response.data.receipt_id).slice(0, 8),
        };
        okCount += 1;
      } catch (err) {
        if (!isCurrent()) return;
        const idx = rows.findIndex((r) => r.idempotencyKey === row.idempotencyKey);
        if (isPanelAccessError(err)) {
          // 当前请求明确被拒，其他待提交行不再续发。未知行仍需以原键重试。
          rows[idx] = { ...row, status: row.wasUnknown ? "unknown" : "failed" };
          setResults([...rows]);
          cancelCandidates();
          denyAccess();
          return;
        }
        const definite = isDefiniteRejection(err);
        // 曾 unknown 的行即使本次重试被确定 4xx 拒（登录过期 401/权限变化 403/409），
        // 也只证明“本次重试被拒”，不能证明首次没登记成功——必须保持 unknown，
        // 锁住「新批次」直到 API 成功或幂等重放核实。普通首次 4xx 才是 failed。
        if (definite && !row.wasUnknown) {
          rows[idx] = { ...row, status: "failed", detail: readError(err, "登记失败") };
        } else {
          rows[idx] = {
            ...row,
            status: "unknown",
            wasUnknown: true,
            detail: definite
              ? `${readError(err, "登记失败")}——此前结果未知，仍按未知处理（重试被拒不能证明首次未登记，恢复后继续原 key 重试）`
              // 5xx/代理 502/无响应：数据库可能已成功、响应断在下游 → 未知；重试复用同 key
              // 幂等重放核对结果，不会重复登记。绝不当作确定失败丢弃 key。
              : `${readError(err, "网络错误，结果未知")}——可重试（复用原幂等键，不会重复登记）`,
          };
        }
      }
      if (isCurrent()) setResults([...rows]);
    }

    busyRef.current = false; // 只有走完全程的拥有者才清锁（失效方已在 effect 里清过）
    if (!isCurrent()) return;
    setSubmitting(false);
    setInterrupted(false);
    if (okCount === pendingRows.length) message.success(`批量登记完成：${okCount} 条`);
    else message.warning(`批量登记结束：成功 ${okCount} 条，失败/未知 ${pendingRows.length - okCount} 条`);
  };

  const retryable = results.filter(canRetry).length;
  const hasPending = results.some((r) => r.status === "pending");
  /** unknown 在场 = 旧 key 的核对义务还在，新批次被锁（详见 startNewBatch 注释） */
  const hasUnknown = results.some((r) => r.status === "unknown");

  const openModal = () => {
    if (!checkOwner()) return;
    setOpen(true);
    if (phase !== "results" || candidates.denied) candidates.start(projectId, {}, sourceOrderId);
  };

  return {
    open, openModal, close, startNewBatch, phase, setPhase, submitting, submitAll,
    text, setText, returnTypes, setReturnTypes, sourceOrderId, setSourceOrderId, candidates,
    lines, lineError, validLines, errorCount, missingTypes, totalQty, capacityError,
    interrupted, results, retryable, hasPending, hasUnknown, sessionChanged,
  };
}
