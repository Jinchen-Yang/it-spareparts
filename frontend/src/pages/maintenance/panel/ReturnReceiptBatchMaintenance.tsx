import { Alert, Button, Input, InputNumber, Modal, Select, Space, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { capacityQty, receiptDemandName } from "./returnReceiptCapacity";
import { returnTypeLabel, returnTypeOptions } from "./returnReceiptType";
import {
  CONDITIONS, QTY_MAX, type EditRow, type RowStatus, type ResultRow, editRowError, buildEditDiff,
} from "./receipts/batchMaintenance";
import { useBatchMaintenance, type BatchMaintenanceProps } from "./receipts/useBatchMaintenance";

export { editRowError, buildEditDiff } from "./receipts/batchMaintenance";

const { Text } = Typography;

const STATUS_TAG: Record<RowStatus, { color: string; label: string }> = {
  pending: { color: "default", label: "等待提交" },
  ok: { color: "green", label: "已提交" },
  conflict: { color: "red", label: "版本冲突" },
  unknown: { color: "orange", label: "结果未知" },
  failed: { color: "default", label: "未提交" },
  data_busy: { color: "default", label: "未提交" },
};

/**
 * 返还台账批量修改 / 批量作废（v1.36 剩余需求）：
 * 逐行独立编辑、独立版本 CAS、共同原因留痕；只提交有实际变更的行。
 * 部分成功语义：行间不构成事务；成功行锁定不重发；409 不自动升级 version；
 * 网络失败/5xx 视为结果未知，只允许沿用原 version 原样重试（首次已成功时会得到 409）。
 * 数据忙时本次写入确认未提交，也可以原样重试。
 */
export default function ReturnReceiptBatchMaintenance(props: BatchMaintenanceProps) {
  const {
    isVoid, open, openModal, close, phase, rows, reason, setReason,
    submitting, retryingId, results, busy, patchRow, sendableCount,
    submitAll, retryRow, retryCapacity, refresh, counts, sessionChanged,
  } = useBatchMaintenance(props);

  const { receipts } = props;
  const editColumns: ColumnsType<EditRow> = [
    {
      title: "返件 PN", dataIndex: "pn", width: 150,
      render: (_v, row) => (
        <Space direction="vertical" size={0}>
          <Text copyable style={{ fontFamily: "monospace", fontSize: 12 }}>{row.pn}</Text>
          <Space size={4}>
            <Tag style={{ marginRight: 0 }}>v{row.version}</Tag>
            {row.kind === "machine" ? <Tag style={{ marginRight: 0 }}>整机</Tag> : null}
          </Space>
        </Space>
      ),
    },
    {
      title: "需求单容量", width: 210,
      render: (_v, row) => row.sourceOrderId ? <Space direction="vertical" size={0}>
        <Text>{row.associationInvalid ? "未关联（原关联失效）" : receiptDemandName(row.orderNo ?? null, row.sourceOrderId, row.capacity?.duplicate_order_no)}</Text>
        {row.capacityLoading ? <Text type="secondary">容量加载中</Text> : row.capacity ? <>
          <Text>已收 {capacityQty(row.capacity.received_qty)} / 下单 {capacityQty(row.capacity.demand_qty)}</Text>
          <Text>剩余可录 {capacityQty(row.capacity.remaining_qty)}；本行最多可填 {capacityQty(row.capacity.max_qty)}</Text>
        </> : <Text type="warning">{row.capacityLoadError ?? "需求单容量暂不可核对"}</Text>}
        {!row.capacityLoading && !row.capacity ? (
          <Button size="small" onClick={() => retryCapacity(row)}>重试容量</Button>
        ) : null}
      </Space> : <Text type="secondary">未关联需求单</Text>,
    },
    { title: "原数量", dataIndex: "qtyText", width: 70 },
    {
      title: "数量", width: 100,
      render: (_v, row) => (
        <InputNumber
          min={Number.isFinite(row.qtyOriginal) && row.qtyOriginal < 1 ? row.qtyOriginal : 1}
          max={QTY_MAX}
          style={{ width: "100%" }}
          value={row.kind === "machine" ? 1 : row.qty}
          disabled={row.kind === "machine"}
          onChange={(value) => patchRow(row.receiptId, { qty: value, qtyTouched: value !== row.qtyOriginal })}
        />
      ),
    },
    {
      title: "返还类型", width: 176,
      render: (_v, row, index) => (
        <Select
          aria-label={`第 ${index + 1} 行返还类型`}
          style={{ width: "100%" }}
          placeholder="待核对"
          value={row.returnType ?? undefined}
          options={returnTypeOptions}
          onChange={(returnType) => patchRow(row.receiptId, { returnType })}
        />
      ),
    },
    {
      title: "件况", width: 96,
      render: (_v, row) => (
        <Select
          allowClear
          style={{ width: "100%" }}
          size="small"
          placeholder="未填写"
          value={row.condition ?? undefined}
          options={CONDITIONS.map((value) => ({ value, label: value }))}
          onChange={(value) => patchRow(row.receiptId, { condition: value ?? null, conditionTouched: true })}
        />
      ),
    },
    {
      title: "逐件 SN（每行一个）", width: 240,
      render: (_v, row) => row.kind === "machine"
        ? <Text type="secondary" style={{ fontSize: 12 }}>整机不单独记录 SN</Text>
        : row.hasSerials
          ? (
            <Input.TextArea
              rows={3}
              style={{ fontFamily: "monospace", fontSize: 12 }}
              placeholder="每行一个 SN"
              value={row.serialsText}
              onChange={(event) => patchRow(row.receiptId, { serialsText: event.target.value, serialsTouched: true })}
            />
          )
          : <Text type="secondary" style={{ fontSize: 12 }}>—（无逐件凭证，保持不变）</Text>,
    },
    {
      title: "备注", width: 160,
      render: (_v, row) => (
        <Input.TextArea
          rows={2}
          placeholder="备注"
          maxLength={512}
          value={row.note}
          onChange={(event) => patchRow(row.receiptId, { note: event.target.value, noteTouched: true })}
        />
      ),
    },
    {
      title: "凭据/单号", width: 190,
      render: (_v, row) => (
        <Input.TextArea
          rows={2}
          placeholder="凭据/单号"
          style={{ fontFamily: "monospace", fontSize: 12 }}
          value={row.evidence}
          onChange={(event) => patchRow(row.receiptId, { evidence: event.target.value, evidenceTouched: true })}
        />
      ),
    },
    {
      title: "行校验", width: 200,
      render: (_v, row) => {
        const error = editRowError(row);
        if (error) return <Text type="danger" style={{ fontSize: 12 }}>{error}</Text>;
        const changed = Object.keys(buildEditDiff(row)).length > 0;
        return changed ? <Tag color="blue">将提交变更</Tag> : <Tag>未修改，不发</Tag>;
      },
    },
  ];

  const resultColumns: ColumnsType<ResultRow> = [
    { title: "返件 PN", dataIndex: "pn", render: (v: string) => <Text style={{ fontFamily: "monospace", fontSize: 12 }}>{v}</Text> },
    { title: "数量", dataIndex: "qtyText", width: 70 },
    {
      title: "结果", dataIndex: "status", width: 96,
      render: (status: RowStatus) => <Tag color={STATUS_TAG[status].color}>{STATUS_TAG[status].label}</Tag>,
    },
    {
      title: "说明", dataIndex: "detail",
      render: (detail: string, row) => (
        <Space direction="vertical" size={4} style={{ width: "100%" }}>
          <Text type={row.status === "ok" ? undefined : row.status === "failed" ? "secondary" : "danger"} style={{ fontSize: 12 }}>{detail}</Text>
          {row.status === "unknown" || row.status === "data_busy" ? (
            <Button
              size="small"
              loading={retryingId === row.receiptId}
              disabled={busy}
              onClick={() => { void retryRow(row); }}
            >
              原样重试（原版本号）
            </Button>
          ) : null}
        </Space>
      ),
    },
  ];

  if (!receipts.length || sessionChanged) return null;
  const actionLabel = isVoid ? "批量作废" : "批量修改";

  return (
    <>
      <Button size="small" danger={isVoid} onClick={openModal}>{actionLabel}</Button>
      <Modal
        open={open}
        title={`${actionLabel}返还（已选 ${rows.length} 条）`}
        width={isVoid ? 720 : 1080}
        confirmLoading={submitting}
        okText={phase === "results" ? "关闭" : isVoid
          ? (sendableCount ? `作废 ${sendableCount} 条` : "确认作废")
          : (sendableCount ? `修改 ${sendableCount} 条` : "确认修改")}
        okButtonProps={phase === "edit" ? { danger: isVoid, disabled: !sendableCount } : undefined}
        cancelText={phase === "results" ? undefined : "取消"}
        cancelButtonProps={{ disabled: busy }}
        maskClosable={!busy}
        onCancel={close}
        onOk={() => { if (phase === "edit") { void submitAll(); return; } close(); }}
      >
        <Space direction="vertical" size={8} style={{ width: "100%" }}>
          {phase === "edit" ? (
            <>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {isVoid
                  ? "每条记录分别作废，结果逐条显示；作废后不再计入项目和需求单的有效统计，历史记录保留。"
                  : "每条记录分别保存，结果逐条显示；未修改的记录不提交；清空备注或凭据会删除原内容；项目、PN 和需求单保持不变。"}
              </Text>
              {isVoid ? (
                <Table<EditRow>
                  size="small"
                  rowKey="receiptId"
                  pagination={false}
                  dataSource={rows}
                  scroll={{ x: 640, y: 320 }}
                  columns={[
                    { title: "返件 PN", dataIndex: "pn", render: (v: string, row) => (
                      <Space direction="vertical" size={0}>
                        <Text style={{ fontFamily: "monospace", fontSize: 12 }}>{v}</Text>
                        <Tag style={{ marginRight: 0 }}>v{row.version}</Tag>
                      </Space>
                    ) },
                    { title: "数量", dataIndex: "qtyText", width: 80 },
                    { title: "返还类型", dataIndex: "returnType", width: 148, render: returnTypeLabel },
                    { title: "件况", dataIndex: "condition", width: 90, render: (v: string | null) => v ?? "未填写" },
                    { title: "备注", dataIndex: "note", render: (v: string) => v || "—" },
                  ]}
                />
              ) : (
                <Table<EditRow>
                  size="small"
                  rowKey="receiptId"
                  pagination={false}
                  dataSource={rows}
                  columns={editColumns}
                  scroll={{ x: 1426, y: 380 }}
                />
              )}
              <Alert
                type="info"
                showIcon
                message={isVoid ? "作废原因（必填，应用于全部选中行）" : "修改原因（必填，应用于全部实际提交的行）"}
                description={(
                  <Input.TextArea
                    rows={2}
                    maxLength={256}
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                    placeholder={isVoid ? "如：批量重复登记 / 录入错误" : "如：实物清点批量修正"}
                  />
                )}
              />
            </>
          ) : (
            <>
              {counts.conflict || counts.unknown ? (
                <Alert
                  type="warning"
                  showIcon
                  message={counts.conflict ? "存在版本冲突：请刷新核对后再操作，系统不会自动用新版本覆盖" : "存在结果未知的行：请刷新核对，或原样重试"}
                  action={<Button size="small" onClick={refresh}>刷新列表</Button>}
                />
              ) : counts.ok === results.length ? (
                <Alert type="success" showIcon message={`全部 ${counts.ok} 条已提交`} />
              ) : (
                <Alert type="warning" showIcon message="部分行未提交，请按行核对结果" />
              )}
              <Table<ResultRow>
                size="small"
                rowKey="receiptId"
                pagination={false}
                dataSource={results}
                columns={resultColumns}
                scroll={{ y: 360 }}
              />
            </>
          )}
        </Space>
      </Modal>
    </>
  );
}
