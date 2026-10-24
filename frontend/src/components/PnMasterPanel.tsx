import { useCallback, useEffect, useState } from "react";
import { Alert, Button, Card, Descriptions, Form, Input, List, Modal, Popconfirm, Space, Spin, Tag, Typography } from "antd";
import {
  addPnMasterAlias,
  ApiError,
  deletePnMasterAlias,
  getPnMaster,
  renamePnMaster,
  type MasterPart,
} from "../api";

interface RenameValues {
  new_pn_std: string;
  reason: string;
}

const SOURCE_LABELS: Record<string, string> = {
  import: "itsp 导入",
  shop: "shop 建档",
  manual: "人工",
};

export default function PnMasterPanel({ pnId }: { pnId: string }) {
  const [master, setMaster] = useState<MasterPart | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [alias, setAlias] = useState("");
  const [busy, setBusy] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const [renameSaving, setRenameSaving] = useState(false);
  const [form] = Form.useForm<RenameValues>();

  const load = useCallback(async (signal?: AbortSignal) => {
    setError(null);
    try {
      const value = await getPnMaster(pnId, signal);
      if (!signal?.aborted) setMaster(value);
      return value;
    } catch (reason) {
      if (signal?.aborted) return null;
      // 开关关闭或无 link 都是 404：不显示主数据区块，不影响商品页其他功能。
      if (reason instanceof ApiError && reason.status === 404) { setMaster(null); return null; }
      setError(reason instanceof Error ? reason.message : "主数据读取失败");
      return null;
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [pnId]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setMaster(null);
    setNotice(null);
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  async function submitAlias() {
    const value = alias.trim();
    if (!value) { setError("请输入要登记的别名"); return; }
    setBusy(true); setError(null); setNotice(null);
    try {
      await addPnMasterAlias(pnId, value);
      setAlias("");
      await load();
      setNotice(`别名「${value}」已登记`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "别名登记失败");
    } finally { setBusy(false); }
  }

  async function removeAlias(aliasId: number) {
    setBusy(true); setError(null); setNotice(null);
    try {
      await deletePnMasterAlias(pnId, aliasId);
      await load();
      setNotice("别名已停用");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "别名停用失败");
    } finally { setBusy(false); }
  }

  async function submitRename(values: RenameValues) {
    setRenameSaving(true); setError(null); setNotice(null);
    try {
      await renamePnMaster(pnId, { new_pn_std: values.new_pn_std.trim(), reason: values.reason.trim() });
      setRenameOpen(false);
      form.resetFields();
      await load();
      setNotice("主档 PN 已修改，shop 实收 PN 不变");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "主数据改名失败");
    } finally { setRenameSaving(false); }
  }

  if (loading) return <Card title="主数据" className="form-alert"><Spin size="small" /> <Typography.Text type="secondary">正在读取主数据…</Typography.Text></Card>;
  if (!master) return error ? <Alert type="error" showIcon className="form-alert" message={error} /> : null;
  const aliases = master.aliases || [];
  return (
    <Card
      title="主数据"
      className="form-alert"
      extra={<Button onClick={() => setRenameOpen(true)}>主档改名</Button>}
    >
      {error && <Alert type="error" showIcon className="form-alert" message={error} />}
      {notice && <Alert type="success" showIcon className="form-alert" message={notice} closable onClose={() => setNotice(null)} />}
      <Descriptions column={1} size="small" items={[
        { key: "pn", label: "主档 PN", children: <span className="pn-text">{master.pn_std}</span> },
        { key: "source", label: "主数据来源", children: SOURCE_LABELS[master.master_source || ""] || master.master_source || "未知" },
        { key: "status", label: "状态", children: master.status === "merged" ? `已并入 #${master.merged_into_id}` : "有效" },
        { key: "part", label: "part ID", children: String(master.part_id) },
      ]} />
      <Typography.Title level={2} className="section-title">别名</Typography.Title>
      {aliases.length ? (
        <List
          size="small"
          dataSource={aliases}
          renderItem={(item) => (
            <List.Item
              actions={item.source === "shop" && item.status === "active" ? [
                <Popconfirm key="delete" title="停用这个别名？" okText="停用" cancelText="取消" onConfirm={() => void removeAlias(item.alias_id)}>
                  <Button size="small" danger disabled={busy}>停用</Button>
                </Popconfirm>,
              ] : [<Tag key="readonly">{item.status === "active" ? "不可在此停用" : "已停用"}</Tag>]}
            >
              <Space><span className="pn-text">{item.pn_raw}</span><Tag>{item.source}</Tag><Tag>{item.status}</Tag></Space>
            </List.Item>
          )}
        />
      ) : <Typography.Text type="secondary">暂无别名</Typography.Text>}
      <Space.Compact style={{ width: "100%", marginTop: 12 }}>
        <Input aria-label="新别名" placeholder="登记 shop 写法作为 itsp 别名" value={alias} maxLength={256} onChange={(event) => setAlias(event.target.value)} onPressEnter={() => void submitAlias()} />
        <Button type="primary" loading={busy} onClick={() => void submitAlias()}>新增别名</Button>
      </Space.Compact>
      <Modal
        title="修改 itsp 主档 PN"
        open={renameOpen}
        okText="保存"
        cancelText="取消"
        confirmLoading={renameSaving}
        onCancel={() => { if (!renameSaving) setRenameOpen(false); }}
        onOk={() => form.submit()}
        destroyOnHidden
      >
        <Alert type="info" showIcon className="form-alert" message="只修改 itsp 主档 PN，shop 实收 PN 不变。" />
        <Form form={form} layout="vertical" preserve={false} onFinish={submitRename} initialValues={{ new_pn_std: master.pn_std, reason: "" }}>
          <Form.Item name="new_pn_std" label="新主档 PN" rules={[{ required: true, whitespace: true, message: "请输入新 PN" }]}>
            <Input maxLength={256} />
          </Form.Item>
          <Form.Item name="reason" label="修改原因" rules={[{ required: true, whitespace: true, message: "请填写原因" }]}>
            <Input.TextArea rows={2} maxLength={500} />
          </Form.Item>
        </Form>
      </Modal>
    </Card>
  );
}
