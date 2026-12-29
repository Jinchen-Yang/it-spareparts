import { useRef, useState } from "react";
import { Alert, Button, Card, Input, Modal, Space, Spin, Tag, Typography } from "antd";
import type { ReturnReceipt } from "../../../api/maintenanceOperations";
import {
  createHandoff, getReceiptHandoffs, withdrawHandoff, type ReceiptHandoffs, type ReturnHandoff,
} from "../../../api/returnHandoffs";
import { formatBusinessDateTime } from "../../../utils/date";
import { readError } from "./panelUtils";
import { isPanelAccessError, usePanelOwner } from "./panelAccess";

type Receipt = Pick<ReturnReceipt, "receipt_id" | "head_no" | "pn" | "condition" | "version" | "return_type" | "line_status">;
type Action = { key: string; version: number; qty: number; handoffId?: string };
const labels = { pending: "待收", partial: "部分核收", received: "已收齐", rejected: "已拒收", withdrawn: "已撤回" };

export function handoffsEnabled() {
  return import.meta.env.VITE_UNIFIED_MODE === "true" && import.meta.env.VITE_RETURN_HANDOFFS_ENABLED === "true";
}

export function ReturnHandoffs({ receipt, canManage, onAccessDenied, canContinue }: {
  receipt: Receipt;
  canManage: boolean;
  onAccessDenied?: () => void;
  canContinue?: () => boolean;
}) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<ReceiptHandoffs>();
  const [loadError, setLoadError] = useState("");
  const [notice, setNotice] = useState<{ type: "error" | "success"; text: string }>();
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [qty, setQty] = useState("");
  const [action, setAction] = useState<Action>();
  const [uncertain, setUncertain] = useState(false);
  const writing = useRef(false);
  const sequence = useRef(0);
  const { checkOwner, sessionChanged, invalidate } = usePanelOwner(onAccessDenied, open || uncertain, canContinue);
  if (sessionChanged || !handoffsEnabled() || receipt.line_status !== "active" || receipt.return_type !== "replaced") {
    return null;
  }

  async function reload() {
    if (!checkOwner()) return;
    const id = ++sequence.current;
    setLoading(true);
    setLoadError("");
    setData(undefined);
    try {
      const response = await getReceiptHandoffs(receipt.receipt_id);
      if (id === sequence.current && checkOwner()) setData(response.data);
    } catch (error) {
      if (id !== sequence.current || !checkOwner()) return;
      if (isPanelAccessError(error)) return invalidate();
      setLoadError(readError(error, "交接状态读取失败，请刷新核对。"));
    } finally {
      if (id === sequence.current && checkOwner()) setLoading(false);
    }
  }

  function review(row?: ReturnHandoff) {
    if (!checkOwner()) return;
    setNotice(undefined);
    setAction({
      key: globalThis.crypto?.randomUUID?.() ?? `handoff-${Date.now()}-${Math.random().toString(16).slice(2)}`,
      version: row?.version ?? receipt.version, qty: row?.qty ?? Number(qty), handoffId: row?.handoff_id,
    });
  }

  async function submit() {
    if (!action || !canManage || writing.current || loading || !data || data.receipt_version !== receipt.version || !checkOwner()) return;
    writing.current = true;
    setSaving(true);
    setNotice(undefined);
    const body = { idempotency_key: action.key, version: action.version };
    try {
      const result = action.handoffId
        ? await withdrawHandoff(receipt.receipt_id, action.handoffId, body)
        : await createHandoff(receipt.receipt_id, { ...body, qty: action.qty });
      if (!checkOwner()) return;
      setNotice({ type: "success", text: `已确认${action.handoffId ? "撤回" : "交接"} · 交接单 ${result.data.handoff_id}` });
      setAction(undefined);
      setUncertain(false);
      setQty("");
    } catch (error) {
      if (!checkOwner()) return;
      if (isPanelAccessError(error)) return invalidate();
      const status = (error as { response?: { status?: number } })?.response?.status;
      if (status && status >= 400 && status < 500 && status !== 408) {
        setAction(undefined);
        setUncertain(false);
        setNotice({ type: "error", text: readError(error, "提交失败，请核对最新状态后再操作。") });
      } else {
        // 结果未知时锁定原动作和请求号，先回查，禁止自动重发。
        setUncertain(true);
      }
    }
    await reload();
    if (!checkOwner()) return;
    writing.current = false;
    setSaving(false);
  }

  const stale = data && data.receipt_version !== receipt.version;
  const editable = canManage && !stale && !action && !saving;
  const valid = data && /^\d+$/.test(qty) && Number.isSafeInteger(Number(qty)) && Number(qty) > 0 && Number(qty) <= data.available_qty;
  return <>
    <Button size="small" type="link" onClick={() => {
      if (!checkOwner()) return;
      setOpen(true);
      setNotice(undefined);
      setQty("");
      void reload();
    }}>{uncertain ? "交接待核对" : "返件交接"}</Button>
    {open && <Modal open title="返件交接 · 电商库房" width={560} footer={null} closable={!saving}
      maskClosable={false} keyboard={!saving} onCancel={() => {
        ++sequence.current;
        if (!uncertain) setAction(undefined);
        setOpen(false);
      }}>
      <Space direction="vertical" size={12} style={{ width: "100%", overflowWrap: "anywhere" }}>
        <Space wrap>
          <strong>{receipt.pn}</strong><Tag>{receipt.condition || "件况待核"}</Tag>
          <Typography.Text type="secondary">来源单号 {receipt.head_no || "未登记"}</Typography.Text>
          <Button size="small" loading={loading} disabled={saving || (!!action && !uncertain)} onClick={() => void reload()}>刷新状态</Button>
        </Space>
        {notice && <Alert showIcon type={notice.type} message={notice.text} />}
        {loadError && <Alert showIcon type="error" message={loadError} />}
        {loading && <Spin />}
        {stale && <Alert showIcon type="warning" message="来源记录已变更，请关闭并刷新返还台账后核对。" />}
        {action && <Card size="small">
          <Space direction="vertical" style={{ width: "100%" }}>
            {action.handoffId ? `确认撤回交接单 ${action.handoffId}（${action.qty} 件）？`
              : `确认向电商库房交接 ${action.qty} 件？发起后由仓管按实物核收。`}
            {uncertain && <Alert type="warning" showIcon message="提交结果待核对，请查看下方最新记录，勿另建交接单。"
              description={`原请求号 ${action.key}。原请求未生效时，重试会执行该操作。`} />}
            <Space wrap>
              <Button type="primary" danger={!!action.handoffId} loading={saving}
                disabled={!data || !canManage || !!stale || loading} onClick={() => void submit()}>
                {uncertain ? "按原请求重试" : action.handoffId ? "确认撤回" : "确认交接"}
              </Button>
              <Button disabled={saving || (uncertain && !data)} onClick={() => { setAction(undefined); setUncertain(false); }}>
                {uncertain ? "已核对，结束本次操作" : "返回修改"}
              </Button>
            </Space>
          </Space>
        </Card>}
        {data && editable && (data.available_qty > 0 && !data.unavailable_reason ? <Space wrap>
          <span>可交接 {data.available_qty} 件</span>
          <Input aria-label="交接数量" inputMode="numeric" placeholder="交接数量" maxLength={12} value={qty}
            style={{ width: 112 }} onChange={(event) => setQty(event.target.value)} />
          <Button type="primary" disabled={!valid} onClick={() => review()}>发起交接</Button>
        </Space> : <Alert type="info" message={data.unavailable_reason || "本行暂无可交接数量"} />)}
        {data?.handoffs.length === 0 && <Typography.Text type="secondary">暂无交接记录</Typography.Text>}
        {data?.handoffs.map((row) => <Card size="small" key={row.handoff_id}>
          <Space direction="vertical" size={4}>
            <Space wrap>
              <Tag color={row.status === "received" ? "green" : row.status === "pending" ? "blue" : "default"}>{labels[row.status]}</Tag>
              <strong>{row.pn} · {row.condition || "件况待核"}</strong>
              {editable && row.status === "pending" && <Button type="link" danger size="small" onClick={() => review(row)}>撤回交接</Button>}
            </Space>
            <span>交接 {row.qty} 件 · 已收 {row.received_qty} 件 · {row.status === "rejected"
              ? `拒收 ${row.qty - row.received_qty} 件` : `待收 ${row.remaining_qty} 件`}</span>
            <Typography.Text type="secondary">交接单 {row.handoff_id} · {formatBusinessDateTime(row.updated_at)}</Typography.Text>
          </Space>
        </Card>)}
      </Space>
    </Modal>}
  </>;
}
