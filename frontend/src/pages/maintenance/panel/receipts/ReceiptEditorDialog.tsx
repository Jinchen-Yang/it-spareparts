import { useMemo } from "react";
import { Alert, Button, Checkbox, Form, Input, InputNumber, Modal, Radio, Select, Space } from "antd";
import type { ReturnReceiptDemandCandidate } from "../../../../api/maintenanceOperations";
import PartPicker from "../../../../components/PartPicker";
import { capacityQty } from "../returnReceiptCapacity";
import { returnTypeOptions } from "../returnReceiptType";
import { fmtQty } from "./receiptFormat";
import { CONDITIONS, EVIDENCE_MAX } from "./saveReceipt";
import type { useReceiptEditor } from "./useReceiptEditor";

function demandAddress(demand?: ReturnReceiptDemandCandidate) {
  const address = demand?.receiver_address?.trim();
  return address ? <div className="receipt-demand-address">收货地址：{address}</div> : null;
}

interface EditorProps {
  editor: ReturnType<typeof useReceiptEditor>["dialog"];
  refresh: () => Promise<boolean>;
  refreshAfterChange: () => Promise<boolean>;
}

export function ReceiptEditorDialog({ editor, refresh, refreshAfterChange }: EditorProps) {
  const {
    form, projectId, editing, modalOpen, submitting, submitError, submit, closeForm,
    confirmAssociation, setConfirmAssociation, projects, projectError, loadProjects,
    targetProject, switchTargetProject, pickedPart, setPickedPart, resetPnSuggestion,
    loadPnMatchedDemands, wbddOptions, candidates,
  } = editor;
  const evidenceValue = Form.useWatch("evidence_ref", form);
  const evidenceLength = evidenceValue?.length ?? 0;
  const serialsValue = Form.useWatch("serials_text", form);
  const qtyValue = Form.useWatch("qty", form);
  const demandValue = Form.useWatch("source_order_id", form);
  const selectedCapacity = candidates.cache.current.get(demandValue ?? "")?.capacity;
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

  return (
    <Modal
      open={modalOpen}
      title={editing ? `修改返还记录（${editing.pn} × ${fmtQty(editing.qty)}）` : "登记返还"}
      confirmLoading={submitting}
      okButtonProps={{ disabled: candidates.denied || confirmAssociation }}
      okText={editing ? "保存修改" : "登记"}
      cancelText="取消"
      onCancel={() => { if (!submitting) closeForm(); }}
      cancelButtonProps={{ disabled: submitting }}
      maskClosable={!submitting}
      onOk={() => { void submit(refreshAfterChange); }}
    >
      {submitError ? <Alert type="error" showIcon message={submitError} action={editing ? <Button size="small" disabled={submitting} onClick={() => {
        closeForm(); void refresh();
      }}>加载最新记录</Button> : undefined} /> : null}
      <Form form={form} layout="vertical" disabled={submitting}>
        <Form.Item name="project_id" label={editing ? "项目（转移需同时具备原项目和目标项目修改权限）" : "项目（当前项目）"} rules={[{ required: true, message: "请选择项目" }]}>
          <Select disabled={!editing} showSearch optionFilterProp="label" options={projects.some((item) => item.value === projectId) ? projects : [{ value: projectId, label: "当前项目" }, ...projects]} onChange={(value: string) => {
            const original = editing?.project_id === value;
            form.setFieldValue("source_order_id", original ? editing.source_order_id : null);
            resetPnSuggestion();
            switchTargetProject(value);
            if (!original && (confirmAssociation || candidates.denied)) setConfirmAssociation(true);
            void loadPnMatchedDemands(value, pickedPart?.part_id ?? null);
          }} />
        </Form.Item>
        {editing && projectError ? <Alert type="error" message={projectError} action={<Button size="small" onClick={() => { void loadProjects(); }}>重试加载项目</Button>} /> : null}
        {candidates.error ? <Alert type="warning" message={candidates.error} action={<Button size="small" onClick={candidates.retry}>重试加载需求单</Button>} /> : null}
        {confirmAssociation && !candidates.denied && <Alert type="warning" message="原关联已清除，请重新选择需求单或确认不关联。"
          action={<Button size="small" onClick={() => setConfirmAssociation(false)}>确认不关联</Button>} />}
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
            key={String(candidates.denied)}
            onChange={() => setConfirmAssociation(false)}
            disabled={submitting || candidates.denied}
            filterOption={false}
            onSearch={candidates.search}
            onOpenChange={candidates.onOpenChange}
            popupRender={candidates.popupRender}
            placeholder="选择或搜索需求单（单号 / PN / 完整 ID）"
            options={editing?.association_invalid && targetProject === editing.project_id
              && demandValue && demandValue === editing.source_order_id && !selectedCapacity
              ? [{ value: demandValue, label: `原关联失效 · ID ${demandValue}`, disabled: true }, ...wbddOptions]
              : wbddOptions}
            classNames={{ popup: { root: "receipt-demand-popup" } }}
            optionRender={({ label, data }) => <>{label}{demandAddress(data.capacity)}</>}
            loading={candidates.loading}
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
            disabled={submitting || candidates.denied}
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
  );
}
