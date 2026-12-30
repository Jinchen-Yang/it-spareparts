import { useCallback, useMemo, useRef, useState } from "react";
import { App, Form } from "antd";
import type { DefaultOptionType } from "antd/es/select";
import {
  type ReturnReceipt, getReturnReceiptDemands,
} from "../../../../api/maintenanceOperations";
import { listMaintenanceProjects } from "../../../../api/maintenanceProjects";
import { readError } from "../panelUtils";
import { availableReceiptDemand, receiptDemandOption } from "../returnReceiptCapacity";
import { useReceiptDemandPages } from "../useReceiptDemandPages";
import { isPanelAccessError } from "../panelAccess";
import { saveReceipt, EVIDENCE_MAX, type CreateAttempt, type PickedPart, type ReceiptFormValues, type Condition } from "./saveReceipt";

function demandEditContext(receipt: ReturnReceipt | null, projectId: string) {
  if (!receipt) return {};
  return {
    receipt_id: receipt.receipt_id,
    ...(receipt.project_id === projectId ? {} : { transfer_from_project_id: receipt.project_id }),
  };
}

type DemandOption = ReturnType<typeof receiptDemandOption>;

/** 同一打开的项目共享权限失效信号。切换返还记录或目标项目时只重置编辑状态。 */
export function useReceiptEditor(projectId: string, onInvalidate: (checkSource: boolean) => void) {
  const { message } = App.useApp();
  const pnDemandSeq = useRef(0);
  // 按 PN 建议需求单（2026-10-12 方案 §3.2）：选定返件 PN 后存「含此 PN」候选；
  // null 表示未选 PN 或建议未就绪/已降级，此时仅展示普通候选
  const [pnMatchedDemands, setPnMatchedDemands] = useState<DemandOption[] | null>(null);

  // 清空/重开表单时撤销建议：忽略在途响应并回到普通候选，不动用户已选的需求单
  const resetPnSuggestion = useCallback(() => {
    pnDemandSeq.current += 1;
    setPnMatchedDemands(null);
  }, []);

  const [form] = Form.useForm<ReceiptFormValues>();
  const [confirmAssociation, setConfirmAssociation] = useState(false);
  const editingContext = useRef<ReturnReceipt | null>(null);
  const creating = useRef(false);
  const formSeq = useRef(0);
  const projectSeq = useRef(0);
  const denied = useRef(false);
  const createAttempt = useRef<CreateAttempt | null>(null);
  const [projects, setProjects] = useState<{ value: string; label: string }[]>([]);
  const [projectError, setProjectError] = useState<string | null>(null);
  const [editing, setEditing] = useState<ReturnReceipt | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  // PartPicker 只回 part_id；pn/description 在选中时一并暂存，登记时随 part_id 提交
  const [pickedPart, setPickedPart] = useState<PickedPart | null>(null);

  const invalidateProject = useCallback((checkSource = false) => {
    // 先同步停止所有在途读写，不能等下一次渲染或另一个并发请求返回。
    denied.current = true;
    formSeq.current += 1;
    onInvalidate(checkSource);
    projectSeq.current += 1;
    resetPnSuggestion();
    if (!checkSource) setProjects([]);
    setSubmitting(false);
    setSubmitError(null);
    // 转移时两个项目都会鉴权。原项目未核实前隐藏编辑，确认失权或读取失败则丢弃。
    if (!checkSource && editingContext.current) {
      setModalOpen(false);
      setEditing(null);
      editingContext.current = null;
      setPickedPart(null);
    }
  }, [resetPnSuggestion, onInvalidate]);
  const rejectCandidates = useCallback((project?: string, error?: unknown) => {
    const transfer = !!project && project !== projectId && (error as { response?: { status?: number } })?.response?.status !== 401;
    invalidateProject(transfer);
    // 已发出的登记仍需用原关联及幂等键核对。其余被清除的关联必须由用户重新确认。
    if (transfer || (creating.current && !createAttempt.current && form.getFieldValue("source_order_id"))) {
      form.setFieldValue("source_order_id", null);
      setConfirmAssociation(true);
    }
  }, [form, projectId, invalidateProject]);
  const candidates = useReceiptDemandPages(rejectCandidates, () => form.getFieldValue("source_order_id"), resetPnSuggestion);
  const { checkOwner, rejectAccess, options: demands, cache: candidateCache, cancel: cancelCandidates, lazy, start: startCandidates } = candidates;
  const canContinue = useCallback(() => checkOwner() && !denied.current, [checkOwner]);
  const denyProject = useCallback(() => {
    if (!checkOwner()) return;
    cancelCandidates();
    invalidateProject();
  }, [checkOwner, cancelCandidates, invalidateProject]);
  const [targetProject, setTargetProject] = useState(projectId);
  const switchTargetProject = (next: string) => {
    formSeq.current += 1;
    setConfirmAssociation(false);
    setTargetProject(next);
    startCandidates(next, demandEditContext(editingContext.current, next));
  };

  const loadProjects = async () => {
    const seq = ++projectSeq.current;
    setProjectError(null);
    try {
      const options: { value: string; label: string }[] = [];
      for (let p = 1; ; p += 1) {
        const response = await listMaintenanceProjects({ page: p, page_size: 100, include_inactive: false });
        if (seq !== projectSeq.current || !checkOwner()) return;
        const rows = response.data.rows ?? [];
        options.push(...rows.map((row) => ({ value: row.project_id, label: `${row.display_name} · ${row.project_code}` })));
        if (options.length >= response.data.total) break;
        if (!rows.length) throw new Error("项目候选分页不完整");
      }
      setProjects(options);
    } catch (err) {
      if (seq !== projectSeq.current || !checkOwner()) return;
      if (isPanelAccessError(err)) denyProject();
      else setProjectError(readError(err, "项目候选加载失败，请重试"));
    }
  };

  const restoreAccess = useCallback(() => {
    if (denied.current && !editingContext.current && (creating.current || !lazy)) {
      startCandidates(projectId, {}, creating.current ? form.getFieldValue("source_order_id") : undefined);
    }
    denied.current = false;
  }, [lazy, startCandidates, projectId, form]);

  const resetEditor = useCallback(() => {
    setModalOpen(false);
    setEditing(null);
    editingContext.current = null;
    creating.current = false;
    setSubmitting(false);
    setPnMatchedDemands(null);
    setTargetProject(projectId);
    if (!lazy) startCandidates(projectId);
    return () => {
      cancelCandidates();
      formSeq.current += 1;
      pnDemandSeq.current += 1;
      projectSeq.current += 1;
    };
  }, [cancelCandidates, lazy, startCandidates, projectId]);

  // 选定 PN 后按 part_id 拉建议（page_size 50，建议只需置顶展示不必穷尽）；
  // 失败静默降级为普通候选，不打断填单。竞态沿用组件内既有序号守卫。
  const loadPnMatchedDemands = useCallback(async (project: string, partId: number | null) => {
    const seq = ++pnDemandSeq.current;
    setPnMatchedDemands(null);
    if (partId == null || !checkOwner()) return;
    try {
      const response = await getReturnReceiptDemands(project, {
        part_id: partId, page_size: 50,
        ...demandEditContext(editingContext.current, project),
      });
      if (seq !== pnDemandSeq.current || !checkOwner()) return;
      const options = (response.data.rows ?? []).filter(availableReceiptDemand).map(receiptDemandOption);
      options.forEach((option) => candidateCache.current.set(option.value, option));
      setPnMatchedDemands(options);
      // 恰好一张且用户尚未选择时预填建议；已有选择（含此刻正选的别的单）绝不覆盖
      if (!confirmAssociation && !editingContext.current && options.length === 1 && !options[0].capacity.duplicate_order_no) {
        const current = form.getFieldValue("source_order_id");
        if (current == null || current === "") form.setFieldValue("source_order_id", options[0].value);
      }
    } catch (err) {
      if (seq === pnDemandSeq.current && checkOwner() && !rejectAccess(err)) {
        console.warn("按 PN 匹配需求单失败，已回退到普通候选", err);
        setPnMatchedDemands(null);
      }
    }
  }, [form, rejectAccess, candidateCache, confirmAssociation, checkOwner]);

  // 需求单候选：选定 PN 后「含此 PN」置顶，已加载的普通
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

  const closeForm = () => {
    formSeq.current += 1;
    creating.current = false;
    cancelCandidates();
    resetPnSuggestion();
    projectSeq.current += 1;
    setModalOpen(false);
    setSubmitting(false);
  };

  const openCreate = () => {
    if (!canContinue()) return;
    creating.current = true;
    setSubmitError(null);
    setEditing(null);
    editingContext.current = null;
    setPickedPart(null);
    resetPnSuggestion();
    form.resetFields();
    form.setFieldsValue({ project_id: projectId });
    switchTargetProject(projectId);
    createAttempt.current = null;
    setModalOpen(true);
  };

  const openEdit = (receipt: ReturnReceipt) => {
    if (!canContinue()) return;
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

  const submit = async (refreshAfterChange: () => Promise<boolean>) => {
    if (submitting || candidates.denied || confirmAssociation || !canContinue()) return;
    const validation = formSeq.current;
    const values = await form.validateFields().catch(() => null);
    if (!values || validation !== formSeq.current || !canContinue()) return;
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
    setSubmitting(true);
    setSubmitError(null);
    try {
      const result = await saveReceipt({
        projectId, values, pickedPart, editing, createAttempt,
        demand: values.source_order_id ? candidateCache.current.get(values.source_order_id)?.capacity : undefined,
      });
      if (validation !== formSeq.current || !canContinue()) return;
      if ("error" in result) {
        setSubmitError(result.error);
        return;
      }
      message.success(result.message);
      closeForm();
      await refreshAfterChange();
    } catch (err) {
      if (validation !== formSeq.current || !canContinue()) return;
      if (isPanelAccessError(err)) {
        if (values.project_id === projectId || !rejectAccess(err)) denyProject();
      } else setSubmitError(readError(err, editing ? "修改失败。版本冲突时请加载最新记录后重新修改；网络失败可原样重试。" : "登记失败，可原样重试；相同内容不会重复登记。"));
    } finally {
      if (validation === formSeq.current) setSubmitting(false);
    }
  };

  return {
    checkOwner, canContinue, denyProject, restoreAccess, resetEditor,
    openCreate, openEdit, creating, editingContext, candidates,
    dialog: {
      form, projectId, editing, modalOpen, submitting, submitError, submit, closeForm,
      confirmAssociation, setConfirmAssociation, projects, projectError, loadProjects,
      targetProject, switchTargetProject, pickedPart, setPickedPart, resetPnSuggestion,
      loadPnMatchedDemands, wbddOptions, candidates,
    },
  };
}
