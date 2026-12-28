import { useEffect, useState } from "react";
import { Alert, Button, Card, Descriptions, Table, Typography } from "antd";
import { getPnReceipts, getPnSources, type FieldSource, type PnReceipt, type PnReceipts, type PnSources } from "../api";
import { categoryLabel, displayValue, parameterLabel, parameterValue, unitLabel } from "./productValues";

const fieldLabels: Record<string, string> = { brand: "品牌", manufacturer: "制造商", category_major: "品类大类", category_minor: "品类小类", summary: "简介", specs: "参数" };
const sourceLabels: Record<string, string> = { manual: "人工", human: "人工", itsp: "it-spareparts", excel: "Excel", ai: "AI" };
const labelField = (key: string) => key.startsWith("specs.") ? `参数 · ${parameterLabel(key.slice(6))}` : fieldLabels[key] || (key === "itsp_match" ? "上游 PN 匹配" : key);
const fieldValue = (key: string, value: unknown) => key.startsWith("specs.") ? parameterValue(key.slice(6), value) : key.startsWith("category_") ? categoryLabel(displayValue(value)) : displayValue(value);
const matchLabels: Record<string, string> = { exact: "精确匹配", not_found: "未找到相同 PN", ambiguous: "匹配存在歧义", alias: "仅别名匹配，待确认", merged: "上游已合并，待确认", mismatch: "编号不一致", needs_review: "上游待复核", inactive: "上游资料已停用" };
function sourceValue(value: FieldSource): string {
  const source = sourceLabels[value.source] || (value.source === "legacy" ? "历史资料" : value.source);
  return [source, value.unit ? `单位：${unitLabel(value.unit)}` : "", value.upstream_source ? `上游来源：${value.upstream_source}` : ""].filter(Boolean).join(" · ");
}

export default function ProductProvenance({ pnId, revision }: { pnId: string; revision: string }) {
  const [sources, setSources] = useState<PnSources | null>(null);
  const [receipts, setReceipts] = useState<PnReceipts | null>(null);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!expanded) return;
    const controller = new AbortController(); setError(false); setLoading(true);
    Promise.allSettled([getPnSources(pnId, controller.signal), getPnReceipts(pnId, controller.signal)]).then(([sourceResult, receiptResult]) => {
      if (controller.signal.aborted) return;
      if (sourceResult.status === "fulfilled") setSources(sourceResult.value);
      if (receiptResult.status === "fulfilled") setReceipts(receiptResult.value);
      setError(sourceResult.status === "rejected" || receiptResult.status === "rejected"); setLoading(false);
    });
    return () => controller.abort();
  }, [pnId, revision, attempt, expanded]);
  return <Card title="资料来源与下单／实收明细" className="form-alert" extra={<Button loading={loading} onClick={() => expanded ? setAttempt((value) => value + 1) : setExpanded(true)}>{expanded ? "刷新来源明细" : "查看来源明细"}</Button>}>
    <Typography.Paragraph type="secondary">资料优先采用人工修正、it-spareparts、Excel，最后由 AI 补缺。下单 PN 可用于查找同一实收商品。</Typography.Paragraph>
    {error && <Alert type="warning" showIcon message="部分来源明细未加载，请刷新重试。" />}
    {sources && <>
      <Descriptions title="字段来源" size="small" column={2} items={Object.entries(sources.field_sources || {}).map(([key, value]) => ({ key, label: labelField(key), children: sourceValue(value) }))} />
      {!!Object.keys(sources.source_conflicts || {}).length && <Alert className="form-alert" type="warning" showIcon message="部分资料存在冲突，待人工核对" description={<ul>{Object.entries(sources.source_conflicts).map(([key, value]) => <li key={key}>{labelField(key)}：{value.map((item) => item.status ? matchLabels[item.status] || "待确认" : `${fieldValue(key, item.value)}${item.count ? `（${item.count} 行）` : ""}`).join("；")}</li>)}</ul>} />}
      {sources.itsp_snapshot?.status && <Typography.Paragraph type="secondary">it-spareparts：{matchLabels[sources.itsp_snapshot.status] || "待确认"}{sources.itsp_snapshot.checked_at ? ` · 核对时间 ${new Date(sources.itsp_snapshot.checked_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}（北京）` : ""}</Typography.Paragraph>}
      <Typography.Title level={3} className="section-title">Excel 辅助描述</Typography.Title>
      {sources.excel_descriptions?.length ? <ul className="excel-descriptions">{sources.excel_descriptions.map((value, index) => <li key={index}>
        <div>{value.description}</div>
        {!!value.parsed?.unparsed?.length && <Typography.Text type="secondary">未识别片段：{value.parsed.unparsed.join("；")}</Typography.Text>}
        {!!value.sources?.length && <details><summary>查看 {value.sources.length} 条来源位置</summary><ul>{value.sources.map((source, sourceIndex) => <li key={sourceIndex}>{source.sheet} · 第 {source.row_number} 行 · 批次 {source.batch_id} · {source.ordered_pn || "下单未填"} → {source.received_pn || "实收 PN 未填写"}</li>)}</ul></details>}
      </li>)}</ul> : <Typography.Paragraph type="secondary">暂无 Excel 描述记录</Typography.Paragraph>}
    </>}
    {receipts && <>
      <Typography.Title level={3} className="section-title">下单／实收明细 · 有效入库 {receipts.total_quantity} 件</Typography.Title>
      <Table<PnReceipt> rowKey={(row) => `${row.batch_id}:${row.ordered_pn}:${row.received_pn}:${row.grade}`} size="small" dataSource={receipts.items} pagination={{ pageSize: 10, hideOnSinglePage: true }} scroll={{ x: 580 }} columns={[
        { title: "下单 PN", dataIndex: "ordered_pn", render: (value) => value || "未填写" },
        { title: "实收 PN", dataIndex: "received_pn", render: (value) => value || "实收 PN 未填写" },
        { title: "好坏件", dataIndex: "grade", render: (value) => value === "good" ? "好件" : "坏件" },
        { title: "入库数量", dataIndex: "quantity" }, { title: "批次", dataIndex: "batch_name" },
      ]} />
      <Typography.Title level={3} className="section-title">盘点调整</Typography.Title>
      <Typography.Paragraph type="secondary">盘点数量单独记录，不归入某个下单 PN。</Typography.Paragraph>
      <Table<PnReceipts["adjustments"][number]> rowKey={(row) => row.id || `${row.grade}:${row.created_at}:${row.qty ?? row.quantity}:${row.reason}`} size="small" dataSource={receipts.adjustments} pagination={{ pageSize: 10, hideOnSinglePage: true }} locale={{ emptyText: "暂无盘点调整" }} columns={[
        { title: "好坏件", dataIndex: "grade", render: (value) => value === "good" ? "好件" : "坏件" },
        { title: "数量变动", render: (_, row) => { const quantity = row.qty ?? row.quantity ?? 0; return quantity > 0 ? `+${quantity}` : quantity; } },
        { title: "原因", dataIndex: "reason" },
      ]} />
    </>}
  </Card>;
}
