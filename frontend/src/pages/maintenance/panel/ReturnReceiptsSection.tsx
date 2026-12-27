import { formatBusinessDateTime } from "../../../utils/date";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import MaintenanceCategoryFilter from "../../../components/maintenance/MaintenanceCategoryFilter";
import type { MaintenanceCategoryFilterInput } from "../../../api/maintenanceOperations";
import { App, Alert, Button, Card, Checkbox, Col, Descriptions, Form, Input, InputNumber, Modal, Radio, Row, Select, Space, Table, Tag, Timeline, Tooltip, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import type { DefaultOptionType } from "antd/es/select";
import PartPicker from "../../../components/PartPicker";
import { listMaintenanceProjects } from "../../../api/maintenanceProjects";
import {
  type ReturnReceipt, type ReturnReceiptAuditEntry, type ReturnReceiptSummary,
  createReturnReceipt, getReturnReceiptAudit, getReturnReceiptSummary, getReturnReceiptDemands,
  searchReturnReceipts, updateReturnReceipt, voidReturnReceipt,
} from "../../../api/maintenanceOperations";
import { readPermissionMap } from "../../../nav";
import { raw, readError, type RegisterPanelRefresh } from "./panelUtils";
import ReturnReceiptImport from "./ReturnReceiptImport";
import { handoffsEnabled, ReturnHandoffs } from "./ReturnHandoffs";
import ReturnReceiptBatchEntry from "./ReturnReceiptBatchEntry";
import ReturnReceiptBatchMaintenance from "./ReturnReceiptBatchMaintenance";
import ReceiptWorkbookEditor from "./ReceiptWorkbookEditor";
import PanelActionBar from "./PanelActionBar";
import { availableReceiptDemand, capacityQty, receiptCapacityError, receiptDemandName, receiptDemandOption } from "./returnReceiptCapacity";
import { returnTypeLabel, returnTypeOptions } from "./returnReceiptType";

const { Text } = Typography;

const CONDITIONS = ["成品", "坏品", "废品"] as const;

/** 凭据字段上限（v1.36）：与后端 _EVIDENCE_REF_MAX 对齐。 */
const EVIDENCE_MAX = 16384;
type Condition = (typeof CONDITIONS)[number];

const CONDITION_COLOR: Record<string, string> = {
  成品: "green",
  坏品: "red",
  废品: "default",
};

const AUDIT_ACTION_LABEL: Record<string, string> = {
  create: "登记",
  update: "修改",
  void: "作废",
  transfer_out: "转出项目",
  import: "入库导入",
  import_update: "导入更正",
  import_create: "入库导入",
  import_correct: "导入更正",
};

interface DemandOption {
  value: string; // source_order_id，单号可能重复
  label: string;
  capacity: import("../../../api/maintenanceOperations").ReturnReceiptDemandCandidate;
}

function demandAddress(demand?: DemandOption["capacity"]) {
  const address = demand?.receiver_address?.trim();
  return address ? <div className="receipt-demand-address">收货地址：{address}</div> : null;
}

interface ReceiptFormValues {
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

interface PickedPart {
  part_id: number | null;
  pn: string;
  description: string | null;
}

function fmtQty(value: string | number | null | undefined): string {
  if (value == null) return "—";
  if (!Number.isFinite(Number(value))) return "待核对";
  const text = String(value);
  return /^-?\d+(?:\.\d+)?$/.test(text) ? text.replace(/(\.\d*?[1-9])0+$|\.0+$/, "$1") : text;
}

function demandEditContext(receipt: ReturnReceipt | null, projectId: string) {
  if (!receipt) return {};
  return {
    receipt_id: receipt.receipt_id,
    ...(receipt.project_id === projectId ? {} : { transfer_from_project_id: receipt.project_id }),
  };
}

const AUDIT_FIELD_LABEL: Record<string, string> = {
  return_type: "返还类型",
  pn: "PN", description: "描述", qty: "数量", condition: "件况", project_id: "项目",
  source_order_id: "需求单身份", order_no: "需求单号", note: "备注", evidence_ref: "凭据",
  source: "来源", batch_id: "批次", head_no: "来源单号", head_row_id: "原始单据身份",
  source_ref: "原始明细身份", line_status: "有效状态", version: "版本", created_by: "登记人",
  created_at: "登记时间", updated_by: "修改人", updated_at: "修改时间", voided_by: "作废人",
  voided_at: "作废时间", void_reason: "作废原因", receipt_id: "记录身份", occurred_at: "收到时间",
  source_evidence: "导入来源凭证",
  part_id: "型号身份", receipt_kind: "返件层级", review_required: "数量待审",
};
function auditValue(value: unknown, item?: { field?: string }): string {
  if (item?.field === "return_type" && value !== undefined) return returnTypeLabel(value);
  if (item?.field === "source_evidence" && value && typeof value === "object") {
    const evidence = value as Record<string, unknown>;
    const metadata = evidence.source_metadata as Record<string, unknown> | undefined;
    return [evidence.batch_id ? `导入批次：${evidence.batch_id}` : null,
      evidence.file_hash ? `原件校验：${evidence.file_hash}` : null,
      evidence.category ? `入库类别：${evidence.category}` : null,
      metadata?.sn ? `SN：${metadata.sn}` : null,
      metadata?.machine_source_qty != null ? `整机原始数量：${metadata.machine_source_qty}` : null,
    ].filter(Boolean).join("；") || "来源凭证已保留";
  }
  if (value === null) return "已清空 / 未填写";
  if (value === undefined) return "—";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/**
 * 返还收货台账（2026-09-11 拍板口径）：
 * 项目必选、需求单可选、PN 不限原领用、按数量统计；登记即视为已收到返件；
 * 修改/作废带版本 CAS 与审计。汇总满足恒等式 Σ(需求单) + 未关联 = 项目总量。
 */
export function ReturnReceiptsSection({ projectId, canImport = true, onChanged, registerRefresh, focusReceiptId, onClearFocus }: {
  projectId: string; canImport?: boolean; onChanged?: () => Promise<boolean>;
  registerRefresh?: RegisterPanelRefresh;
  focusReceiptId?: string;
  onClearFocus?: () => void;
}) {
  const { message } = App.useApp();
  const [summary, setSummary] = useState<ReturnReceiptSummary | null>(null);
  const [receipts, setReceipts] = useState<ReturnReceipt[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [includeVoided, setIncludeVoided] = useState(false);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [demands, setDemands] = useState<DemandOption[]>([]);
  const requestSeq = useRef(0);
  const contextSeq = useRef(0);
  const demandSeq = useRef(0);
  const candidateCache = useRef(new Map<string, DemandOption>());
  const editingContext = useRef<ReturnReceipt | null>(null);
  // 需求单下拉服务端搜索的防抖定时器（2026-10-13：q 匹配单号或单内 PN）
  const demandSearchTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // PN 建议请求序号：选/换/清 PN 与换项目都会发新请求，晚到的旧响应不得覆盖新结果
  const pnDemandSeq = useRef(0);
  const auditSeq = useRef(0);
  const projectSeq = useRef(0);
  const [demandError, setDemandError] = useState<string | null>(null);
  const [demandLoading, setDemandLoading] = useState(false);
  const [targetProject, setTargetProject] = useState(projectId);
  // 防抖回调读当前目标项目的引用，避免 300ms 窗口内切项目/换弹窗后陈旧闭包
  // 用旧项目发请求覆盖新上下文（PR #363 评审 P2）。
  const targetProjectRef = useRef(projectId);
  const switchTargetProject = (next: string) => {
    if (demandSearchTimer.current) clearTimeout(demandSearchTimer.current);
    candidateCache.current.clear();
    targetProjectRef.current = next;
    setTargetProject(next);
  };
  const [projects, setProjects] = useState<{ value: string; label: string }[]>([]);
  const [projectError, setProjectError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [demandFilter, setDemandFilter] = useState<string | undefined>();
  const filters = useRef<{ q?: string; source_order_id?: string; unassigned?: boolean } & MaintenanceCategoryFilterInput>({});
  const [categoryFilter, setCategoryFilter] = useState<MaintenanceCategoryFilterInput>({});
  const createAttempt = useRef<{ content: string; key: string } | null>(null);
  // 批量修改/作废勾选（v1.36）：只存当前页有效行；分页/项目/筛选一变即清空，不跨项目缓存
  const [selectedIds, setSelectedIds] = useState<string[]>([]);

  const perms = readPermissionMap();
  const canManage = !!perms.action_maintenance_bad_return_manage;
  // 冻结勾选快照交给批量组件；列表刷新后选中集清空，旧请求不会污染新数据
  const selectedReceipts = useMemo(
    () => receipts.filter((item) => selectedIds.includes(item.receipt_id) && item.line_status === "active"),
    [receipts, selectedIds],
  );

  const loadDemands = useCallback(async (id: string, q?: string) => {
    const seq = ++demandSeq.current;
    setDemandLoading(true);
    setDemandError(null);
    setDemands([]);
    const options: DemandOption[] = [];
    let loaded = 0;
    try {
      for (let p = 1; ; p += 1) {
        const response = await getReturnReceiptDemands(id, {
          page: p, page_size: 100, ...(q ? { q } : {}),
          ...demandEditContext(editingContext.current, id),
        });
        if (seq !== demandSeq.current) return;
        const rows = response.data.rows ?? [];
        loaded += rows.length;
        const candidates = rows.filter(availableReceiptDemand).map(receiptDemandOption);
        candidates.forEach((option) => candidateCache.current.set(option.value, option));
        options.push(...candidates);
        if (loaded >= (response.data.total ?? 0)) break;
        if (!rows.length) throw new Error("需求单分页不完整，请重新加载");
      }
      setDemands(options);
    } catch (err) {
      if (seq === demandSeq.current) setDemandError(readError(err, "需求单候选加载失败，请重试后选择；也可明确不关联需求单"));
    } finally {
      if (seq === demandSeq.current) setDemandLoading(false);
    }
  }, []);

  const loadProjects = async () => {
    const seq = ++projectSeq.current;
    setProjectError(null);
    try {
      const options: { value: string; label: string }[] = [];
      for (let p = 1; ; p += 1) {
        const response = await listMaintenanceProjects({ page: p, page_size: 100, include_inactive: false });
        if (seq !== projectSeq.current) return;
        const rows = response.data.rows ?? [];
        options.push(...rows.map((row) => ({ value: row.project_id, label: `${row.display_name} · ${row.project_code}` })));
        if (options.length >= response.data.total) break;
        if (!rows.length) throw new Error("项目候选分页不完整");
      }
      setProjects(options);
    } catch (err) {
      if (seq === projectSeq.current) setProjectError(readError(err, "项目候选加载失败，请重试"));
    }
  };

  const load = useCallback(async (targetPage: number, withVoided: boolean) => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setLoadError(null);
    try {
      const [summaryResult, listResult] = await Promise.allSettled([
        getReturnReceiptSummary(projectId),
        searchReturnReceipts(projectId, {
          page: targetPage,
          page_size: 20,
          line_status: withVoided ? "all" : "active",
          ...(focusReceiptId ? { receipt_id: focusReceiptId } : {}),
          ...filters.current,
        }),
      ]);
      if (seq !== requestSeq.current) return false;
      if (summaryResult.status === "rejected") throw summaryResult.reason;
      if (listResult.status === "rejected") throw listResult.reason;
      setSummary(summaryResult.value.data);
      setReceipts(listResult.value.data.items ?? []);
      setTotal(listResult.value.data.total ?? 0);
      return true;
    } catch (err) {
      if (seq === requestSeq.current) {
        setSummary(null);
        setReceipts([]);
        setTotal(0);
        setLoadError(readError(err, "返还记录加载失败；若刚刚已提交成功，请重试刷新，不要重复登记。"));
      }
      return false;
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [projectId, focusReceiptId]);

  const refresh = useCallback(() => load(page, includeVoided), [load, page, includeVoided]);
  useEffect(() => {
    registerRefresh?.("return-receipts", refresh);
    return () => registerRefresh?.("return-receipts", null);
  }, [refresh, registerRefresh]);

  // 注册后由项目统一读回自己及兄弟区域；独立使用时仍自行刷新，不重复请求。
  const refreshAfterChange = useCallback(async () => {
    if (registerRefresh && onChanged) return onChanged();
    const seq = contextSeq.current;
    const loaded = await refresh();
    if (seq !== contextSeq.current) return false;
    const changed = onChanged ? await onChanged() : true;
    return loaded && changed;
  }, [refresh, registerRefresh, onChanged]);

  // 批量收尾只清选择并进入同一读回屏障；独立挂载的跨项目守卫由 refreshAfterChange 处理。
  const refreshAfterBatch = useCallback(async () => {
    setSelectedIds([]);
    await refreshAfterChange();
  }, [refreshAfterChange]);

  useEffect(() => {
    setPage(1);
    setIncludeVoided(false);
    setModalOpen(false);
    setEditing(null);
    editingContext.current = null;
    setAuditTarget(null);
    setVoidTarget(null);
    setSubmitting(false);
    setVoiding(false);
    setQuery("");
    setCategoryFilter({});
    setDemandFilter(undefined);
    setSelectedIds([]);
    setPnMatchedDemands(null);
    switchTargetProject(projectId);
    filters.current = {};
    void loadDemands(projectId);
    void load(1, false);
    return () => {
      if (demandSearchTimer.current) clearTimeout(demandSearchTimer.current);
      contextSeq.current += 1; requestSeq.current += 1; demandSeq.current += 1; pnDemandSeq.current += 1; auditSeq.current += 1; projectSeq.current += 1;
    };
  }, [load, loadDemands]);

  // ---- 登记与修改 ----
  const [form] = Form.useForm<ReceiptFormValues>();
  const evidenceValue = Form.useWatch("evidence_ref", form);
  const evidenceLength = evidenceValue?.length ?? 0;
  const serialsValue = Form.useWatch("serials_text", form);
  const qtyValue = Form.useWatch("qty", form);
  const demandValue = Form.useWatch("source_order_id", form);
  const selectedCapacity = candidateCache.current.get(demandValue ?? "")?.capacity;
  const snPendingQty = qtyValue ?? 0;
  const snStats = useMemo(() => {
    const lines = (serialsValue ?? "").split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    const seen = new Set<string>();
    const duplicates: string[] = [];
    for (const sn of lines) {
      if (seen.has(sn)) duplicates.push(sn);
      else seen.add(sn);
    }
    return { count: lines.length, duplicates };
  }, [serialsValue]);
  const [editing, setEditing] = useState<ReturnReceipt | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  // PartPicker 只回 part_id；pn/description 在选中时一并暂存，登记时随 part_id 提交
  const [pickedPart, setPickedPart] = useState<PickedPart | null>(null);
  // 按 PN 建议需求单（2026-10-12 方案 §3.2）：选定返件 PN 后存「含此 PN」候选；
  // null 表示未选 PN 或建议未就绪/已降级，此时需求单下拉维持全量单列表（现状）
  const [pnMatchedDemands, setPnMatchedDemands] = useState<DemandOption[] | null>(null);

  // 选定 PN 后按 part_id 拉建议（page_size 50，建议只需置顶展示不必穷尽）；
  // 失败静默降级为全量列表，不打断填单。竞态沿用组件内既有序号守卫。
  const loadPnMatchedDemands = useCallback(async (project: string, partId: number | null) => {
    const seq = ++pnDemandSeq.current;
    setPnMatchedDemands(null);
    if (partId == null) return;
    try {
      const response = await getReturnReceiptDemands(project, {
        part_id: partId, page_size: 50,
        ...demandEditContext(editingContext.current, project),
      });
      if (seq !== pnDemandSeq.current) return;
      const options = (response.data.rows ?? []).filter(availableReceiptDemand).map(receiptDemandOption);
      options.forEach((option) => candidateCache.current.set(option.value, option));
      setPnMatchedDemands(options);
      // 恰好一张且用户尚未选择时预填建议；已有选择（含此刻正选的别的单）绝不覆盖
      if (!editingContext.current && options.length === 1 && !options[0].capacity.duplicate_order_no) {
        const current = form.getFieldValue("source_order_id");
        if (current == null || current === "") form.setFieldValue("source_order_id", options[0].value);
      }
    } catch (err) {
      if (seq === pnDemandSeq.current) {
        console.warn("按 PN 匹配需求单失败，已回退为全量需求单列表", err);
        setPnMatchedDemands(null);
      }
    }
  }, [form]);

  // 清空/重开表单时撤销建议：取消在途请求并回到全量单列表，不动用户已选的需求单
  const resetPnSuggestion = useCallback(() => {
    pnDemandSeq.current += 1;
    setPnMatchedDemands(null);
  }, []);

  // 需求单候选：未选 PN 维持全量单列表（现状）；选定 PN 后「含此 PN」置顶，其余全量
  // 候选扣除匹配单归入「其他需求单」；匹配为空时分组下提示无候选（禁用项，不可选）。
  const wbddOptions = useMemo<DefaultOptionType[]>(() => {
    if (pickedPart?.part_id == null || !pnMatchedDemands) return demands;
    const matchedValues = new Set(pnMatchedDemands.map((option) => option.value));
    const others = demands.filter((option) => !matchedValues.has(option.value));
    return [
      { label: "含此 PN", options: pnMatchedDemands.length ? pnMatchedDemands
        : [{ value: "__pn_no_match__", label: "本项目无含此 PN 的需求单", disabled: true }] },
      ...(others.length ? [{ label: "其他需求单", options: others }] : []),
    ];
  }, [demands, pickedPart, pnMatchedDemands]);

  const openCreate = () => {
    setSubmitError(null);
    setEditing(null);
    editingContext.current = null;
    setPickedPart(null);
    resetPnSuggestion();
    form.resetFields();
    form.setFieldsValue({ project_id: projectId });
    switchTargetProject(projectId);
    createAttempt.current = null;
    void loadDemands(projectId);
    setModalOpen(true);
  };

  const openEdit = (receipt: ReturnReceipt) => {
    setSubmitError(null);
    setEditing(receipt);
    editingContext.current = receipt;
    setPickedPart({
      part_id: receipt.part_id ?? null,
      pn: receipt.pn,
      description: receipt.description,
    });
    // 编辑回填的 PN 不主动拉建议（未经过 PartPicker onChange）；清掉上一张单据残留的建议
    resetPnSuggestion();
    switchTargetProject(receipt.project_id);
    void loadDemands(receipt.project_id);
    void loadProjects();
    form.setFieldsValue({
      project_id: receipt.project_id,
      source_order_id: receipt.source_order_id ?? undefined,
      qty: Number.isFinite(Number(receipt.qty)) ? Number(receipt.qty) : receipt.receipt_kind === "machine" ? 1 : undefined,
      confirm_qty: false,
      return_type: receipt.return_type ?? undefined,
      condition: (receipt.condition as Condition | null) ?? undefined,
      note: receipt.note ?? undefined,
      evidence_ref: receipt.evidence_ref ?? undefined,
      serials_text: receipt.serial_numbers?.length ? receipt.serial_numbers.join("\n") : "",
      reason: undefined,
    });
    setModalOpen(true);
  };

  const submit = async () => {
    const seq = contextSeq.current;
    const values = await form.validateFields().catch(() => null);
    if (!values || seq !== contextSeq.current) return;
    // 超限硬闸：不依赖 maxLength 截断（会静默丢扫描内容），按钮直接不发请求
    if ((values.evidence_ref?.length ?? 0) > EVIDENCE_MAX) {
      setSubmitError(`凭据超过 ${EVIDENCE_MAX} 字符上限（当前 ${values.evidence_ref!.length}），请删减后再保存`);
      return;
    }
    if (!pickedPart?.pn) {
      message.error("请先搜索并选择返件 PN");
      return;
    }
    if (editing && !values.reason?.trim()) {
      message.error("修改必须填写原因");
      return;
    }
    // SN 凭证（v1.36）：非空时逐行 trim/去重，且数量必须等于 SN 行数（与后端一致）
    const serialsRaw = (values.serials_text ?? "").split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    const finalQty = editing ? (values.qty ?? Number(editing.qty)) : values.qty!;
    const demand = values.source_order_id ? candidateCache.current.get(values.source_order_id)?.capacity : undefined;
    const sameDemand = editing && values.project_id === editing.project_id && values.source_order_id === editing.source_order_id;
    // 原数量无效时没有可信的容量快照，由后端排除本行后在锁内复核。
    const checkOnServer = sameDemand && (!Number.isFinite(Number(editing.qty)) || finalQty <= Number(editing.qty));
    if (values.source_order_id && !checkOnServer) {
      const capacityError = receiptCapacityError(demand, finalQty);
      if (capacityError) { setSubmitError(capacityError); return; }
    }
    const association = {
      source_order_id: values.source_order_id ?? null,
      wbdd_no: demand?.order_no ?? (sameDemand ? editing.order_no : null),
    };
    if (serialsRaw.length && serialsRaw.length !== finalQty) {
      setSubmitError(`带 SN 时数量必须等于 SN 个数（当前数量 ${finalQty}，SN ${serialsRaw.length} 个）`);
      return;
    }
    const serialSet = new Set(serialsRaw);
    if (serialSet.size !== serialsRaw.length) {
      setSubmitError("SN 存在重复，请核对后重试");
      return;
    }
    if (serialsRaw.length > 1000) {
      setSubmitError(`SN 超过单条 1000 个上限（当前 ${serialsRaw.length}），请拆分成多条登记`);
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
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
        if (seq !== contextSeq.current) return;
        message.success("返还记录已修改");
      } else {
        const payload = {
          pn: pickedPart.pn,
          qty: values.qty!,
          return_type: values.return_type,
          ...association,
          part_id: pickedPart.part_id,
          description: pickedPart.description,
          condition: values.condition ?? null,
          note: values.note?.trim() || null,
          evidence_ref: values.evidence_ref?.trim() || null,
          serial_numbers: serialsRaw.length ? serialsRaw : null,
        };
        const content = JSON.stringify(payload);
        if (createAttempt.current?.content !== content) {
          createAttempt.current = { content, key: `return-${globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`}` };
        }
        const response = await createReturnReceipt(projectId, { ...payload, idempotency_key: createAttempt.current.key });
        if (seq !== contextSeq.current) return;
        message.success(response.data.replayed ? "重复提交：返回已有登记，未重复计数" : "返还已登记");
      }
      setModalOpen(false);
      await refreshAfterChange();
    } catch (err) {
      if (seq === contextSeq.current) setSubmitError(readError(err, editing ? "修改失败。版本冲突时请加载最新记录后重新修改；网络失败可原样重试。" : "登记失败，可原样重试；相同内容不会重复登记。"));
    } finally {
      if (seq === contextSeq.current) setSubmitting(false);
    }
  };

  // ---- 作废 ----
  const [voidTarget, setVoidTarget] = useState<ReturnReceipt | null>(null);
  const [voidReason, setVoidReason] = useState("");
  const [voiding, setVoiding] = useState(false);

  const confirmVoid = async () => {
    if (!voidTarget || !voidReason.trim()) return;
    const seq = contextSeq.current;
    setVoiding(true);
    try {
      await voidReturnReceipt(voidTarget.receipt_id, {
        version: voidTarget.version,
        reason: voidReason.trim(),
      });
      if (seq !== contextSeq.current) return;
      message.success("返还记录已作废，不再计入统计");
      setVoidTarget(null);
      setVoidReason("");
      await refreshAfterChange();
    } catch (err) {
      if (seq === contextSeq.current) message.error(readError(err, "作废失败，请刷新后重试"));
    } finally {
      if (seq === contextSeq.current) setVoiding(false);
    }
  };

  // ---- 审计历史 ----
  const [auditTarget, setAuditTarget] = useState<ReturnReceipt | null>(null);
  const [auditItems, setAuditItems] = useState<ReturnReceiptAuditEntry[] | null>(null);
  const [auditError, setAuditError] = useState<string | null>(null);

  const openAudit = async (receipt: ReturnReceipt) => {
    const seq = ++auditSeq.current;
    setAuditTarget(receipt);
    setAuditItems(null);
    setAuditError(null);
    try {
      const response = await getReturnReceiptAudit(receipt.receipt_id);
      if (seq === auditSeq.current) setAuditItems(response.data.items ?? []);
    } catch (err) {
      if (seq === auditSeq.current) setAuditError(readError(err, "历史加载失败，请重试"));
    }
  };

  const demandTotal = useMemo(
    () => {
      if (!summary) return "0";
      // Source quantities retain three decimal places; sum integer thousandths.
      let total = 0n;
      for (const item of summary.by_demand) {
        if (!item.qty || !/^\d+(?:\.\d{1,3})?$/.test(item.qty)) return "待核对";
        const [whole, fraction = ""] = item.qty.split(".");
        total += BigInt(whole) * 1000n + BigInt(fraction.padEnd(3, "0"));
      }
      return fmtQty(`${total / 1000n}.${String(total % 1000n).padStart(3, "0")}`);
    },
    [summary],
  );

  const demandNames = useMemo(() => {
    const items = summary?.by_demand ?? [];
    const counts = new Map<string | null, number>();
    for (const item of items) counts.set(item.order_no, (counts.get(item.order_no) ?? 0) + 1);
    return new Map(items.map(({ source_order_id, order_no }) =>
      [source_order_id, receiptDemandName(order_no, source_order_id, (counts.get(order_no) ?? 0) > 1)]));
  }, [summary]);

  const columns: ColumnsType<ReturnReceipt> = [
    {
      title: "来源",
      dataIndex: "source",
      width: 96,
      render: (value: string) => value === "manual"
        ? <Tag color="blue">手工登记</Tag>
        : <Tag color="purple">入库导入</Tag>,
    },
    {
      title: "返件 PN",
      width: 180,
      render: (_v, item) => (
        <Space direction="vertical" size={0}>
          <Text copyable style={{ fontFamily: "monospace" }}>{item.pn}</Text>
          {item.description
            ? <span style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>{item.description}</span>
            : null}
        </Space>
      ),
    },
    { title: "数量", dataIndex: "qty", width: 120, render: (v: string, item) => <>{fmtQty(v)} {item.review_required ? <Tag color="gold">待审</Tag> : null}{item.receipt_kind === "machine" ? <Tag>整机</Tag> : null}</> },
    { title: "返还类型", dataIndex: "return_type", width: 148, render: returnTypeLabel },
    {
      title: "件况",
      dataIndex: "condition",
      width: 84,
      render: (value: string | null) => value
        ? <Tag color={CONDITION_COLOR[value] ?? "default"}>{value}</Tag>
        : <span style={{ color: "rgba(0,0,0,.35)" }}>未填写</span>,
    },
    {
      title: "关联需求单",
      dataIndex: "order_no",
      width: 160,
      render: (value: string | null, item) => item.association_invalid
        ? <Tag color="gold">未关联（原关联失效）</Tag> : item.source_order_id
        ? <Text style={{ fontFamily: "monospace" }}>{demandNames.get(item.source_order_id) ?? receiptDemandName(value, item.source_order_id)}</Text>
        : <span style={{ color: "rgba(0,0,0,.35)" }}>未关联</span>,
    },
    { title: "备注", dataIndex: "note", width: 160, render: (v: string | null) => raw(v) },
    {
      title: "SN / 凭据 / 单号", key: "evidence", width: 190,
      render: (_value, item) => {
        const serials = (item.serial_numbers ?? []).map((sn) => sn.trim()).filter(Boolean);
        const sn = serials.length ? serials.join("\n") : item.source_serial_number?.trim();
        const evidence = item.evidence_ref?.trim() || item.head_no?.trim();
        return <Space direction="vertical" size={2}>
          {sn ? <>
            <Text strong>SN{serials.length > 1 ? `（${serials.length} 个）` : ""}</Text>
            <div style={{ maxHeight: 96, overflowY: "auto", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              <Text copyable style={{ fontFamily: "monospace" }}>{sn}</Text>
            </div>
          </> : null}
          {evidence ? <div style={{ maxHeight: 96, overflowY: "auto", overflowWrap: "anywhere", whiteSpace: "pre-wrap" }}>
            <Text type={sn ? "secondary" : undefined}>{sn ? `凭据/单号：${evidence}` : evidence}</Text>
          </div> : !sn ? <Text type="secondary">返还记录 {item.receipt_id}</Text> : null}
        </Space>;
      },
    },
    { title: "收到时间", dataIndex: "occurred_at", width: 150, render: (v: string | null) => formatBusinessDateTime(v) },
    {
      title: "登记人",
      dataIndex: "created_by",
      width: 120,
      render: (value: string, item) => (
        <Space direction="vertical" size={0}>
          <span>{item.created_by_name?.trim() || (/^\+?[\d\s()-]+$/.test(value?.trim() ?? "") ? "未填写姓名" : raw(value))}</span>
          <span style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>{formatBusinessDateTime(item.created_at)}</span>
        </Space>
      ),
    },
    {
      title: "状态",
      dataIndex: "line_status",
      width: 110,
      render: (value: string, item) => value === "active"
        ? <Tag color="green">有效</Tag>
        : (
          <Tooltip title={item.void_reason}>
            <Tag>已作废</Tag>
          </Tooltip>
        ),
    },
    {
      title: "操作",
      key: "ops",
      width: (canManage ? 200 : 90) + (handoffsEnabled() ? 100 : 0),
      render: (_v, item) => (
        <Space size={4} wrap={handoffsEnabled()}>
          {canManage && item.line_status === "active" ? (
            <>
              <Button size="small" type="link" onClick={() => openEdit(item)}>修改</Button>
              <Button size="small" type="link" danger onClick={() => { setVoidTarget(item); setVoidReason(""); }}>作废</Button>
            </>
          ) : null}
          <Button size="small" type="link" onClick={() => { void openAudit(item); }}>历史</Button>
          {handoffsEnabled() && <ReturnHandoffs key={item.receipt_id} receipt={item} canManage={canManage} />}
        </Space>
      ),
    },
  ];

  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      <PanelActionBar
        actionsFirst
        actions={canManage ? (
          <>
            <Button type="primary" size="small" onClick={openCreate}>登记返还</Button>
            <ReturnReceiptBatchEntry projectId={projectId} onDone={async () => { await refreshAfterChange(); }} />
            <ReceiptWorkbookEditor key={projectId} projectId={projectId} onChanged={refreshAfterChange} />
            {selectedReceipts.length ? (
              <>
                {/* key 含 projectId：项目一换组件立即换实例，旧实例的卸载 effect 使在途批次失效 */}
                <ReturnReceiptBatchMaintenance
                  key={`update-${projectId}`}
                  mode="update"
                  receipts={selectedReceipts}
                  onDone={() => refreshAfterBatch()}
                />
                <ReturnReceiptBatchMaintenance
                  key={`void-${projectId}`}
                  mode="void"
                  receipts={selectedReceipts}
                  onDone={() => refreshAfterBatch()}
                />
              </>
            ) : null}
          </>
        ) : undefined}
        workbook={canImport && canManage ? (
          <ReturnReceiptImport onApplied={refreshAfterChange} />
        ) : undefined}
        trailing={(
          <Button
            size="small"
            type={includeVoided ? "primary" : "default"}
            onClick={() => {
              const next = !includeVoided;
              setIncludeVoided(next);
              setPage(1);
              setSelectedIds([]);
              void load(1, next);
            }}
          >
            {includeVoided ? "含已作废" : "只看有效"}
          </Button>
        )}
        hint="先登记现场收到的返件；批量录入或入库单导入用于一次处理多条记录。PN 不要求与领用一致"
      />

      {loadError ? (
        <Alert
          type="error"
          showIcon
          message="返还记录加载失败，不代表没有记录"
          description={loadError}
          action={<Button size="small" onClick={() => { void load(page, includeVoided); }}>重新加载</Button>}
        />
      ) : null}
      <Row gutter={12}>
        <Col xs={24} sm={8}>
          <Card size="small">
            <div style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>项目累计实收（全部类型）</div>
            <div style={{ fontSize: 26, fontWeight: 600 }}>
              {summary ? fmtQty(summary.project_total_qty ?? "待核对") : "—"}
            </div>
          </Card>
        </Col>
        <Col xs={24} sm={8}>
          <Card size="small">
            <div style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>已关联需求单</div>
            <div style={{ fontSize: 26, fontWeight: 600 }}>
              {summary ? demandTotal : "—"}
            </div>
            {summary?.by_demand.length ? (
              <div style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>
                {summary.by_demand
                  .slice(0, 3)
                  .map((item) => `${demandNames.get(item.source_order_id)}: ${fmtQty(item.qty ?? "待核对")}`)
                  .join("；")}
                {summary.by_demand.length > 3 ? ` 等 ${summary.by_demand.length} 张需求单` : ""}
              </div>
            ) : null}
          </Card>
        </Col>
        <Col xs={24} sm={8}>
          <Card size="small">
            <div style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>未关联需求单</div>
            <div style={{ fontSize: 26, fontWeight: 600 }}>
              {summary ? fmtQty(summary.unassigned_qty ?? "待核对") : "—"}
            </div>
          </Card>
        </Col>
      </Row>

      {focusReceiptId ? (
        <Alert showIcon type="info" message="当前仅显示指定的返还记录"
          action={onClearFocus ? <Button size="small" onClick={onClearFocus}>查看全部返还</Button> : undefined} />
      ) : (
        <>
          <Space wrap>
            <Input.Search value={query} allowClear placeholder="搜索返件 PN、凭据或备注" onChange={(event) => setQuery(event.target.value)} onSearch={(value) => {
              filters.current = { ...filters.current, q: value }; setPage(1); setSelectedIds([]); void load(1, includeVoided);
            }} style={{ width: 280 }} />
            {demandFilter ? <Button size="small" onClick={() => {
              setDemandFilter(undefined); filters.current = { ...filters.current, source_order_id: undefined, unassigned: undefined }; setPage(1); setSelectedIds([]); void load(1, includeVoided);
            }}>清除需求单筛选</Button> : null}
          </Space>

          <MaintenanceCategoryFilter labelPrefix="返还" value={categoryFilter} onChange={(next) => {
            const { category_major: _major, category_minor: _minor, category_state: _state, ...otherFilters } = filters.current;
            filters.current = { ...otherFilters, ...next };
            setCategoryFilter(next);
            setPage(1);
            setSelectedIds([]);
            void load(1, includeVoided);
          }} />
        </>
      )}

      <Table<ReturnReceipt>
        rowKey="receipt_id"
        size="small"
        loading={loading}
        dataSource={receipts}
        columns={columns}
        rowSelection={canManage ? {
          selectedRowKeys: selectedIds,
          // 已作废行不可勾选；筛选/搜索变化后重置选择，避免对不可见行误操作
          getCheckboxProps: (item) => ({ disabled: item.line_status !== "active" }),
          onChange: (keys) => setSelectedIds(keys as string[]),
        } : undefined}
        scroll={{ x: handoffsEnabled() ? 1568 : 1468 }}
        expandable={{ expandedRowRender: (item) => <Space direction="vertical" style={{ width: "100%" }}><Descriptions size="small" column={{ xs: 1, sm: 2 }}>
          <Descriptions.Item label="备注">{raw(item.note)}</Descriptions.Item>
          <Descriptions.Item label="来源单号">{raw(item.head_no)}</Descriptions.Item>
          <Descriptions.Item label="导入批次">{raw(item.batch_id)}</Descriptions.Item>
          <Descriptions.Item label="原始单据身份">{raw(item.head_row_id)}</Descriptions.Item>
          <Descriptions.Item label="原始明细身份">{raw(item.source_ref)}</Descriptions.Item>
          <Descriptions.Item label="最后修改">{raw(item.updated_by)} · {formatBusinessDateTime(item.updated_at)}</Descriptions.Item>
          {item.line_status === "voided" ? <Descriptions.Item label="作废">{raw(item.voided_by)} · {formatBusinessDateTime(item.voided_at)} · {raw(item.void_reason)}</Descriptions.Item> : null}
        </Descriptions>
          {item.components?.length ? <>
            <Text type="secondary">整机附属明细（仅展示，不计入已返还数量）</Text>
            <Table size="small" rowKey="row_id" pagination={false} dataSource={item.components} scroll={{ x: 600 }} columns={[
              { title: "附属备件 PN", dataIndex: "pn" },
              { title: "描述", dataIndex: "description", render: raw },
              { title: "原始数量", dataIndex: "qty", render: fmtQty },
              { title: "件况", dataIndex: "condition", render: raw },
              { title: "来源明细身份", dataIndex: "row_id" },
            ]} />
          </> : null}
        </Space> }}
        pagination={{
          current: page,
          pageSize: 20,
          total,
          showSizeChanger: false,
          onChange: (next) => { setPage(next); setSelectedIds([]); void load(next, includeVoided); },
        }}
        locale={{ emptyText: loadError ? "记录读取失败，请重新加载" : includeVoided ? "暂无返还记录" : "暂无有效返还记录" }}
      />

      {summary && !focusReceiptId ? <Table
        size="small"
        rowKey="key"
        pagination={false}
        dataSource={[
          ...summary.by_demand.map((item) => ({ key: item.source_order_id, label: demandNames.get(item.source_order_id), qty: item.qty })),
          { key: "unassigned", label: "未关联需求单", qty: summary.unassigned_qty },
        ]}
        columns={[
          { title: "按需求单核对实收", dataIndex: "label" },
          { title: "实收数量（全部类型）", dataIndex: "qty", render: (value) => fmtQty(value ?? "待核对") },
          { title: "操作", render: (_v, item) => <Button size="small" type="link" onClick={() => {
            setDemandFilter(item.key); setPage(1); setSelectedIds([]);
            filters.current = { ...filters.current, source_order_id: item.key === "unassigned" ? undefined : item.key, unassigned: item.key === "unassigned" };
            void load(1, includeVoided);
          }}>查看明细</Button> },
        ]}
      /> : null}

      <Modal
        open={modalOpen}
        title={editing ? `修改返还记录（${editing.pn} × ${fmtQty(editing.qty)}）` : "登记返还"}
        confirmLoading={submitting}
        okText={editing ? "保存修改" : "登记"}
        cancelText="取消"
        onCancel={() => { if (!submitting) setModalOpen(false); }}
        cancelButtonProps={{ disabled: submitting }}
        maskClosable={!submitting}
        onOk={() => { void submit(); }}
      >
        {submitError ? <Alert type="error" showIcon message={submitError} action={editing ? <Button size="small" disabled={submitting} onClick={() => {
          setModalOpen(false); void load(page, includeVoided);
        }}>加载最新记录</Button> : undefined} /> : null}
        <Form form={form} layout="vertical" disabled={submitting}>
          <Form.Item name="project_id" label={editing ? "项目（转移需同时具备原项目和目标项目修改权限）" : "项目（当前项目）"} rules={[{ required: true, message: "请选择项目" }]}>
            <Select disabled={!editing} showSearch optionFilterProp="label" options={projects.some((item) => item.value === projectId) ? projects : [{ value: projectId, label: "当前项目" }, ...projects]} onChange={(value: string) => {
              form.setFieldValue("source_order_id", null); resetPnSuggestion(); switchTargetProject(value); void loadDemands(value); void loadPnMatchedDemands(value, pickedPart?.part_id ?? null);
            }} />
          </Form.Item>
          {editing && projectError ? <Alert type="error" message={projectError} action={<Button size="small" onClick={() => { void loadProjects(); }}>重试加载项目</Button>} /> : null}
          {demandError ? <Alert type="warning" message={demandError} action={<Button size="small" onClick={() => { void loadDemands(targetProject); }}>重试加载需求单</Button>} /> : null}
          {editing?.association_invalid && targetProject === editing.project_id ? (
            <Alert type="warning" showIcon message="原需求单关联已失效，当前计入未关联。可清空关联、另选需求单，或转移到正确项目后重新选择。" />
          ) : null}
          <Form.Item
            name="source_order_id"
            extra={selectedCapacity ? (
              <>
                {demandAddress(selectedCapacity)}
                {`已收 ${capacityQty(selectedCapacity.received_qty)} / 下单 ${capacityQty(selectedCapacity.demand_qty)}；剩余可录 ${capacityQty(selectedCapacity.remaining_qty)}${editing ? `；本行最多可填 ${capacityQty(selectedCapacity.max_qty)}` : ""}`}
              </>
            ) : undefined}
            label="维保需求单（可选——不选则计入项目「未关联需求单」）"
          >
            <Select
              allowClear
              showSearch
              filterOption={false}
              onSearch={(text) => {
                // 2026-10-13：服务端搜索——q 同时匹配单号与单内 PN 文本，直接打
                // PN 也能搜出需求单；清空搜索词回全量。300ms 防抖读 targetProjectRef
                // 防陈旧闭包，切换项目/重开弹窗时由 switchTargetProject 清定时器。
                if (demandSearchTimer.current) clearTimeout(demandSearchTimer.current);
                const q = text.trim();
                demandSearchTimer.current = setTimeout(() => {
                  void loadDemands(targetProjectRef.current, q || undefined);
                }, 300);
              }}
              placeholder={demands.length ? "选择或搜索需求单（单号 / PN / 完整 ID）" : "本项目暂无可选需求单"}
              options={editing?.association_invalid && targetProject === editing.project_id
                && demandValue && demandValue === editing.source_order_id && !selectedCapacity
                ? [{ value: demandValue, label: `原关联失效 · ID ${demandValue}`, disabled: true }, ...wbddOptions]
                : wbddOptions}
              classNames={{ popup: { root: "receipt-demand-popup" } }}
              optionRender={({ label, data }) => <>{label}{demandAddress(data.capacity)}</>}
              loading={demandLoading}
            />
          </Form.Item>
          {editing && pickedPart?.part_id === null ? <Alert type="info" message={`保留原返件 PN：${pickedPart.pn}`} description="此返件尚未关联型号主数据。可保留原 PN 修改其他字段，或搜索选择新型号。" /> : null}
          <Form.Item label="返件 PN（必选——搜型号/别名/描述，不要求与领用一致）" required>
            <PartPicker
              value={pickedPart?.part_id ?? null}
              onChange={(partId, item) => {
                setPickedPart(item
                  ? { part_id: partId, pn: item.pn_std, description: item.description ?? null }
                  : null);
                // 选/换 PN 拉建议；清空 PN 只撤建议分组，不撤销用户已选的需求单
                void loadPnMatchedDemands(targetProject, partId);
              }}
              key={editing?.receipt_id ?? "create"}
              disabled={submitting}
              initialItem={editing?.part_id != null
                ? { part_id: editing.part_id, pn_std: editing.pn, description: editing.description }
                : null}
            />
          </Form.Item>
          <Form.Item
            name="return_type"
            label="返还类型"
            extra={editing && !editing.return_type ? "原记录待核对，可补选类型或留空保留原状。" : undefined}
            rules={editing ? [] : [{ required: true, message: "请选择返还类型" }]}
          >
            <Radio.Group options={returnTypeOptions} />
          </Form.Item>
          <Space size={12} wrap>
            <Form.Item
              name="qty"
              label="数量"
              extra={editing?.receipt_kind === "machine" ? "整机固定计 1 台，附属明细不累计" : undefined}
              rules={[{ required: true, message: "数量必填" }, { validator: (_rule, value: unknown) =>
                typeof value === "number" && ((!!editing && value === Number(editing.qty)) || (Number.isInteger(value) && value > 0 && value <= 99999999999))
                  ? Promise.resolve() : Promise.reject(new Error("数量须为正整数，且不超过 99999999999")) }]}
            >
              <InputNumber disabled={editing?.receipt_kind === "machine" || submitting} min={editing && Number(editing.qty) < 1 ? Number(editing.qty) : 1} max={99999999999} style={{ width: 120 }} placeholder="正整数" />
            </Form.Item>
            <Form.Item name="condition" label="件况（可选）" initialValue={null}>
              <Select
                allowClear
                style={{ width: 140 }}
                placeholder="未填写"
                options={CONDITIONS.map((value) => ({ value, label: value }))}
              />
            </Form.Item>
          </Space>
          {editing && !Number.isFinite(Number(editing.qty)) ? (
            <Alert showIcon type="warning" message="原数量无效，请核实后更正数量或作废该记录。保存时将重新核对需求单容量。" />
          ) : editing?.review_required && Number(editing.qty) > 0 && qtyValue === Number(editing.qty) ? (
            <Form.Item name="confirm_qty" valuePropName="checked" preserve={false}>
              <Checkbox>确认原数量 {fmtQty(editing.qty)} 无误，解除数量待审</Checkbox>
            </Form.Item>
          ) : null}
          <Form.Item
            name="evidence_ref"
            label="来源单号/凭据（可选）"
            extra={`支持逐行扫描 SN / 粘贴快递单号等长凭据；当前 ${evidenceLength}/16384 字符${evidenceLength > EVIDENCE_MAX ? "，已超限，请删减" : ""}`}
            validateStatus={evidenceLength > EVIDENCE_MAX ? "error" : undefined}
            help={evidenceLength > EVIDENCE_MAX ? "凭据超过 16384 字符上限，后端会拒绝保存" : undefined}
          >
            <Input.TextArea
              rows={3}
              placeholder={"原始入库单号、快递单号；扫多个 SN 可直接逐行扫入：\nSN-A001\nSN-A002"}
              style={{ fontFamily: "monospace" }}
            />
          </Form.Item>
          {editing?.receipt_kind !== "machine" ? (
            <Form.Item
              name="serials_text"
              label="逐件 SN 凭证（可选，每行一个）"
              extra={`逐行扫描或整段粘贴（换行分隔）；Enter 换行不提交表单。已录入 ${snStats.count} 个${snStats.duplicates.length ? `，重复 ${snStats.duplicates.length} 个：${snStats.duplicates.slice(0, 5).join("、")}${snStats.duplicates.length > 5 ? " 等" : ""}` : ""}${snStats.count > 0 ? `；需与数量一致（当前数量 ${snPendingQty}）` : ""}。清空表示不留逐件凭证；整机返还不单独记录 SN。`}
              validateStatus={snStats.duplicates.length || snStats.count > 1000 || (snStats.count > 0 && snStats.count !== snPendingQty) || (submitError?.includes("SN") ?? false) ? "error" : undefined}
            >
              <Input.TextArea
                rows={6}
                placeholder={"扫码枪逐个扫描（每扫一个自动换行），或从 Excel 整列粘贴：\nSN-A001\nSN-A002"}
                style={{ fontFamily: "monospace" }}
                onPressEnter={(e) => {
                  // 扫描场景：Enter 只换行，绝不触发表单提交
                  e.preventDefault();
                  const target = e.currentTarget as HTMLTextAreaElement;
                  const { selectionStart, selectionEnd, value } = target;
                  target.value = `${value.slice(0, selectionStart)}\n${value.slice(selectionEnd)}`;
                  target.setSelectionRange(selectionStart + 1, selectionStart + 1);
                  form.setFieldValue("serials_text", target.value);
                }}
              />
            </Form.Item>
          ) : null}
          <Form.Item name="note" label="备注（可选）">
            <Input.TextArea rows={2} maxLength={512} placeholder="现场说明" />
          </Form.Item>
          {editing ? (
            <Form.Item
              name="reason"
              label="修改原因（必填，留痕审计）"
              rules={[{ required: true, message: "必须填写修改原因" }]}
            >
              <Input.TextArea rows={2} maxLength={256} placeholder="如：实物清点修正 / 补选需求单" />
            </Form.Item>
          ) : null}
        </Form>
      </Modal>

      <Modal
        open={voidTarget !== null}
        title={voidTarget ? `作废返还记录（${voidTarget.pn} × ${fmtQty(voidTarget.qty)}）` : ""}
        confirmLoading={voiding}
        okText="确认作废"
        okButtonProps={{ danger: true, disabled: !voidReason.trim() }}
        cancelText="取消"
        onCancel={() => { setVoidTarget(null); setVoidReason(""); }}
        onOk={() => { void confirmVoid(); }}
      >
        <Space direction="vertical" style={{ width: "100%" }}>
          <span style={{ fontSize: 12, color: "rgba(0,0,0,.55)" }}>
            作废后该记录退出项目/需求单的全部有效统计；历史与审计保留，可追溯。
          </span>
          <Input.TextArea
            value={voidReason}
            onChange={(event) => setVoidReason(event.target.value)}
            placeholder="作废原因（必填），如：重复登记 / 数量录入错误"
            rows={2}
            autoFocus
          />
        </Space>
      </Modal>

      <Modal
        open={auditTarget !== null}
        title={auditTarget ? `操作历史（${auditTarget.pn} × ${fmtQty(auditTarget.qty)}）` : ""}
        footer={null}
        onCancel={() => { auditSeq.current += 1; setAuditTarget(null); }}
        width={640}
      >
        {auditError ? <Alert type="error" message={auditError} action={<Button onClick={() => { if (auditTarget) void openAudit(auditTarget); }}>重新加载历史</Button>} /> : auditItems === null ? (
          <Text type="secondary">加载中…</Text>
        ) : auditItems.length === 0 ? (
          <Text type="secondary">暂无历史记录</Text>
        ) : (
          <Timeline
            items={auditItems.map((entry) => ({
              color: entry.action === "void" ? "red" : entry.action === "create" ? "green" : "blue",
              children: (
                <Descriptions
                  size="small"
                  column={1}
                  title={`${AUDIT_ACTION_LABEL[entry.action] ?? entry.action} · ${entry.operated_by} · ${formatBusinessDateTime(entry.operated_at)}`}
                >
                  <Descriptions.Item label="原因">{entry.reason}</Descriptions.Item>
                  <Descriptions.Item label="项目">{entry.project_id}</Descriptions.Item>
                  <Descriptions.Item label="变更详情">
                    <Table size="small" pagination={false} rowKey="field" scroll={{ x: 480 }}
                      dataSource={Array.from(new Set([...Object.keys(entry.before_json ?? {}), ...Object.keys(entry.after_json ?? {})])).map((field) => ({
                        field, before: entry.before_json?.[field], after: entry.after_json?.[field],
                      }))}
                      columns={[
                        { title: "字段", dataIndex: "field", render: (field: string) => AUDIT_FIELD_LABEL[field] ?? field },
                        { title: "之前", dataIndex: "before", render: auditValue },
                        { title: "之后", dataIndex: "after", render: auditValue },
                      ]}
                    />
                  </Descriptions.Item>
                </Descriptions>
              ),
            }))}
          />
        )}
      </Modal>
    </Space>
  );
}

export default ReturnReceiptsSection;
