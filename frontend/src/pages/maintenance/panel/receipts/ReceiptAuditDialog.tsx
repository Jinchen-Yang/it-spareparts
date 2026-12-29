import { useEffect, useState } from "react";
import { Alert, Button, Descriptions, Modal, Table, Timeline, Typography } from "antd";
import { getReturnReceiptAudit, type ReturnReceipt, type ReturnReceiptAuditEntry } from "../../../../api/maintenanceOperations";
import { formatBusinessDateTime } from "../../../../utils/date";
import { isPanelAccessError } from "../panelAccess";
import { readError } from "../panelUtils";
import { returnTypeLabel } from "../returnReceiptType";
import { fmtQty } from "./receiptFormat";

const { Text } = Typography;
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

interface AuditProps {
  receipt: ReturnReceipt;
  canContinue: () => boolean;
  denyProject: () => void;
  onClose: () => void;
}

export function ReceiptAuditDialog({ receipt, canContinue, denyProject, onClose }: AuditProps) {
  const [auditItems, setAuditItems] = useState<ReturnReceiptAuditEntry[] | null>(null);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    if (!canContinue()) return;
    let current = true;
    setAuditError(null);
    setAuditItems(null);
    void getReturnReceiptAudit(receipt.receipt_id).then((response) => {
      if (current && canContinue()) setAuditItems(response.data.items ?? []);
    }).catch((err: unknown) => {
      if (!current || !canContinue()) return;
      if (isPanelAccessError(err)) denyProject();
      else setAuditError(readError(err, "历史加载失败，请重试"));
    });
    return () => { current = false; };
  }, [receipt.receipt_id, canContinue, denyProject, reload]);

  return (
    <Modal open title={`操作历史（${receipt.pn} × ${fmtQty(receipt.qty)}）`}
      footer={null} onCancel={onClose} width={640}>
      {auditError ? <Alert type="error" message={auditError} action={<Button onClick={() => setReload((value) => value + 1)}>重新加载历史</Button>} /> : auditItems === null ? (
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
  );
}
