import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { usePageCache } from "../cache/PageCache";
import { getCatalogAssignees } from "../api/catalogTasks";
import { Alert, Button, Form, Input, InputNumber, Modal, Space, Table, Typography } from "antd";
import { ApiError, adjustStock, getStockLedger, type PageResult, type Sku, type StockLedgerItem } from "../api";

const kinds: Record<StockLedgerItem["kind"], string> = { in: "入库", adjust: "盘点", revert: "撤销", opening: "期初", merge: "型号合并", reassign_out: "实收归属转出", reassign_in: "实收归属转入" };
const date = (value: string) => new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });

export default function StockPanel({ sku, onChanged, onReload, readOnly }: { readOnly?: boolean; sku: Sku; onChanged: (sku: Sku) => void; onReload: (signal?: AbortSignal) => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [ledgerOpen, setLedgerOpen] = useState(false);
  const cache = usePageCache();
  const staff = useQuery({ queryKey: ["catalog-assignees"], queryFn: ({ signal }) => getCatalogAssignees(signal), enabled: ledgerOpen, staleTime: 60_000 }, cache);
  const operatorNames = useMemo(() => new Map(staff.data?.items.map((person) => [person.id, person.display_name])), [staff.data]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ledgerError, setLedgerError] = useState<string | null>(null);
  const [ledger, setLedger] = useState<PageResult<StockLedgerItem> | null>(null);
  const [loading, setLoading] = useState(false);
  const [page, setPage] = useState(1);
  const [attempt, setAttempt] = useState(0);
  const [conflict, setConflict] = useState(false);
  const [editSnapshot, setEditSnapshot] = useState(sku);
  const mutation = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  const currentSku = useRef(sku.id);
  currentSku.current = sku.id;
  const [form] = Form.useForm<{ quantity: number; reason: string }>();

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; mutation.current?.abort(); };
  }, []);
  useEffect(() => {
    mutation.current?.abort(); mutation.current = null;
    setEditing(false); setLedgerOpen(false); setSaving(false); setConflict(false);
  }, [sku.id]);

  useEffect(() => {
    if (!ledgerOpen) return;
    const controller = new AbortController();
    setLoading(true); setLedgerError(null); setLedger(null);
    getStockLedger(sku.id, page, controller.signal).then((result) => { if (!controller.signal.aborted) setLedger(result); }).catch((reason: unknown) => { if (!controller.signal.aborted) setLedgerError(reason instanceof Error ? reason.message : "流水加载失败"); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [ledgerOpen, sku.id, page, attempt]);

  async function save(values: { quantity: number; reason: string }) {
    if (saving || conflict || mutation.current) return;
    const controller = new AbortController(); mutation.current = controller;
    const active = () => mounted.current && !controller.signal.aborted && currentSku.current === editSnapshot.id;
    setSaving(true); setError(null);
    try {
      const updated = await adjustStock(editSnapshot.id, { quantity: values.quantity, expected_revision: editSnapshot.stock_revision, reason: values.reason.trim() }, controller.signal);
      if (!active()) return;
      onChanged(updated); setEditing(false); setAttempt((value) => value + 1);
    } catch (reason) {
      if (!active()) return;
      if (reason instanceof ApiError && reason.status === 409) setConflict(true);
      setError(reason instanceof Error ? reason.message : "盘点未保存，请重试");
    } finally { if (active()) setSaving(false); if (mutation.current === controller) mutation.current = null; }
  }

  async function reload() {
    if (saving || mutation.current) return;
    const controller = new AbortController(); mutation.current = controller;
    const active = () => mounted.current && !controller.signal.aborted && currentSku.current === sku.id;
    setSaving(true);
    try { await onReload(controller.signal); if (active()) { setEditing(false); setConflict(false); } }
    catch (reason) { if (active()) setError(reason instanceof Error ? reason.message : "刷新失败，请重试"); }
    finally { if (active()) setSaving(false); if (mutation.current === controller) mutation.current = null; }
  }

  return <>
    <Space wrap>{!readOnly && <Button onClick={() => { setEditSnapshot(sku); form.setFieldsValue({ quantity: sku.qty_on_hand, reason: "" }); setError(null); setConflict(false); setEditing(true); }}>盘点改数</Button>}<Button onClick={() => { setPage(1); setLedgerOpen(true); }}>{readOnly ? "历史数量流水" : "数量流水"}</Button></Space>
    <Modal title={`盘点${sku.grade === "good" ? "好件" : "坏件"}数量`} open={editing && !readOnly} onCancel={() => setEditing(false)} footer={null} closable={!saving} maskClosable={!saving} keyboard={!saving} destroyOnHidden>
      <Typography.Paragraph>打开盘点时记录 {editSnapshot.qty_on_hand} 件。填写盘点后的实际数量和原因，系统会记录调整流水。</Typography.Paragraph>
      {error && <Alert className="form-alert" type="error" showIcon message={error} />}
      {conflict && <Alert className="form-alert" type="warning" showIcon message="数量已发生变化。请刷新并重新核对，系统不会自动覆盖。" action={<Button onClick={() => void reload()} loading={saving}>刷新数量</Button>} />}
      <Form form={form} layout="vertical" onFinish={save} disabled={saving || conflict}>
        <Form.Item name="quantity" label="实际数量" rules={[{ required: true, message: "请输入实际数量" }, { type: "integer", min: 0, max: 2_000_000_000, message: "请输入 0 至 20 亿之间的整数" }]}><InputNumber min={0} max={2_000_000_000} precision={0} style={{ width: "100%" }} /></Form.Item>
        <Form.Item name="reason" label="调整原因" rules={[{ required: true, whitespace: true, message: "请说明调整原因" }]}><Input.TextArea maxLength={1000} rows={3} /></Form.Item>
        <Button type="primary" htmlType="submit" loading={saving}>确认盘点数量</Button>
      </Form>
    </Modal>
    <Modal title={`${sku.grade === "good" ? "好件" : "坏件"}数量流水（北京时间）`} open={ledgerOpen} onCancel={() => setLedgerOpen(false)} footer={<Button onClick={() => setLedgerOpen(false)}>关闭</Button>} width={820}>
      {ledgerError && <Alert type="error" message={ledgerError} action={<Button onClick={() => setAttempt((value) => value + 1)}>重试</Button>} />}
      <Table<StockLedgerItem> rowKey="id" size="small" loading={loading} dataSource={ledger?.items || []} scroll={{ x: 620 }} pagination={{ current: page, pageSize: 20, total: ledger?.total || 0, showSizeChanger: false, onChange: setPage }} locale={{ emptyText: "暂无数量变动" }} columns={[
        { title: "时间", dataIndex: "created_at", render: date },
        { title: "类型", dataIndex: "kind", render: (kind: StockLedgerItem["kind"]) => kinds[kind] },
        { title: "变动", dataIndex: "qty", render: (qty: number) => qty > 0 ? `+${qty}` : qty },
        { title: "结余", dataIndex: "balance_after" },
        { title: "原因", dataIndex: "reason" },
        { title: "操作人", dataIndex: "operator_id", render: (value: string) => operatorNames.get(value) || `姓名未知（编号：${value}）` },
      ]} />
    </Modal>
  </>;
}
