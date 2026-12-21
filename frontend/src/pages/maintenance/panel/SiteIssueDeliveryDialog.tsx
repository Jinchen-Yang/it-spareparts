import { useEffect, useRef, useState } from "react";
import { Alert, App, Checkbox, Input, Modal, Select, Space } from "antd";
import {
  getSiteIssueDemandCandidates,
  listSiteIssueReturnCategories,
  resolveSiteIssueReturnCategory,
  reviewSiteIssueDelivery,
  type MaintenanceReturnCategory,
  type SiteIssueDemandCandidate,
  type SiteIssueDocument,
  type SiteIssueLine,
} from "../../../api/maintenanceOperations";
import { siteIssueDemandOptions } from "../../../components/maintenance/siteIssueDemandOptions";
import { readError } from "./panelUtils";

export type DeliveryReview = {
  issue: SiteIssueDocument;
  line: SiteIssueLine;
  action: "category" | "link" | "sync_quantity";
};

const TITLES = { category: "补判仓库领用品类", link: "核对仓库领用需求单", sync_quantity: "同步冻结数量" };

export default function SiteIssueDeliveryDialog({ review, onClose, onChanged }: {
  review: DeliveryReview;
  onClose: () => void;
  onChanged: () => Promise<boolean>;
}) {
  const { issue, line, action } = review;
  const { message } = App.useApp();
  const [categories, setCategories] = useState<MaintenanceReturnCategory[]>([]);
  const [categoryId, setCategoryId] = useState<number>();
  const [demands, setDemands] = useState<SiteIssueDemandCandidate[]>([]);
  const [query, setQuery] = useState("");
  const [demand, setDemand] = useState<SiteIssueDemandCandidate>();
  const [restore, setRestore] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [loading, setLoading] = useState(action !== "sync_quantity");
  const attempt = useRef<{ content: string; key: string }>();
  const token = useRef(localStorage.getItem("token"));
  useEffect(() => {
    if (action === "sync_quantity") return;
    let current = true;
    setLoading(true);
    const timer = setTimeout(async () => {
      try {
        if (action === "category") {
          const { data } = await listSiteIssueReturnCategories();
          if (current) setCategories(data.categories);
        } else {
          const { data } = await getSiteIssueDemandCandidates(issue.project_id, { q: query, pageSize: 50 });
          if (current) setDemands(data.rows);
        }
      } catch (err) {
        if (current) setError(readError(err, "选项加载失败，请关闭后重试"));
      } finally {
        if (current) setLoading(false);
      }
    }, query ? 250 : 0);
    return () => { current = false; clearTimeout(timer); };
  }, [issue.project_id, action, query]);

  const disabled = loading || saving || !reason.trim() || (action === "category" && !categoryId)
    || (action === "link" && !restore && !demand);
  const submit = async () => {
    if (disabled) return;
    if (localStorage.getItem("token") !== token.current) {
      setError("登录会话已变化，请重新进入项目核对");
      return;
    }
    const content = JSON.stringify([action, categoryId, demand?.source_order_id, restore, reason.trim()]);
    if (attempt.current?.content !== content) {
      attempt.current = { content, key: `issue-review-${globalThis.crypto?.randomUUID?.() ?? Date.now()}` };
    }
    setSaving(true);
    setError("");
    const base = { project_id: issue.project_id, idempotency_key: attempt.current.key, reason: reason.trim() };
    try {
      if (action === "category" && line.needs_obligation_projection) {
        await reviewSiteIssueDelivery(issue.issue_id, line.issue_line_id, {
          ...base, action: "project_category", expected_issue_version: issue.version,
          expected_line_version: line.version, category_id: categoryId!,
        });
      } else if (action === "category") {
        const pending = line.pending_obligation!;
        await resolveSiteIssueReturnCategory(pending.obligation_id, {
          ...base, version: pending.version, category_id: categoryId!,
        });
      } else {
        await reviewSiteIssueDelivery(issue.issue_id, line.issue_line_id, {
          ...base, expected_issue_version: issue.version, expected_line_version: line.version,
          ...(action === "sync_quantity"
            ? { action, expected_obligation_version: line.obligation_mismatch!.version }
            : restore ? { action: "restore" as const }
              : { action, demand_order_id: demand!.source_order_id, demand_order_no: demand!.order_no?.trim() ?? "" }),
        });
      }
    } catch (err) {
      setError(readError(err, "核对失败，请刷新后重试"));
      setSaving(false);
      return;
    }
    onClose();
    if (await onChanged()) message.success("仓库领用核对已保存");
    else message.warning("核对已保存，请重新加载领用明细");
  };
  return <Modal open title={TITLES[action]} okText={action === "category" ? "确认补判" : "确认核对"}
    cancelText="取消" confirmLoading={saving} onCancel={() => { if (!saving) onClose(); }}
    onOk={() => void submit()} okButtonProps={{ disabled }}>
    <Space direction="vertical" style={{ width: "100%" }}>
      <span>{issue.display_no || issue.issue_no} · {line.pn} · 领用 {line.quantity}</span>
      {error && <Alert type="error" showIcon message={error} />}
      {action === "category" && <>
        {line.needs_obligation_projection
          ? <Alert type="warning" showIcon message="将按原发货记录补建本单缺失的返还义务，仅补判当前行品类。" />
          : <span>补判后按该行返还要求和品类规则计算，仅影响本行。</span>}
        <Select aria-label="标准品类" placeholder="选择标准品类" style={{ width: "100%" }}
          showSearch optionFilterProp="label" value={categoryId} onChange={setCategoryId}
          disabled={saving} loading={loading}
          options={categories.map((row) => ({
            value: row.category_id, label: [row.category_major, row.category_minor].filter(Boolean).join(" / "),
          }))} />
      </>}
      {action === "link" && <>
        <span>仅更正本行在需求单中的数量归属，保留原发货来源和成本。</span>
        {line.warehouse_demand_order_id && <Checkbox checked={restore} disabled={saving}
          onChange={(event) => setRestore(event.target.checked)}>撤销人工关联，恢复按原发货来源核对</Checkbox>}
        <Select aria-label="核对后关联需求单" placeholder="搜索本项目需求单号、PN 或完整 ID" style={{ width: "100%" }}
          showSearch filterOption={false} loading={loading} disabled={saving || restore}
          value={demand?.source_order_id} onSearch={setQuery} options={siteIssueDemandOptions(demands)}
          onChange={(id) => setDemand(demands.find((row) => row.source_order_id === id))} />
      </>}
      {action === "sync_quantity" && <Alert type="warning" showIcon
        message={`将本行返还义务的冻结数量从 ${line.obligation_mismatch?.source_quantity} 调整至 ${line.quantity}，保留已判定的品类、免返规则和实收记录。`} />}
      <Input.TextArea aria-label={action === "category" ? "补判原因" : "仓库核对原因"} placeholder="核对原因（必填）" rows={2}
        maxLength={1000} value={reason} disabled={saving} onChange={(event) => setReason(event.target.value)} />
    </Space>
  </Modal>;
}
