import { useEffect, useState } from "react";
import { Alert, Button, Card, Table, Typography } from "antd";
import { getPriceReference, type PriceReference as PriceResult, type ReferencePrice } from "../api";

export default function PriceReference({ pnId }: { pnId: string }) {
  const [opened, setOpened] = useState(false);
  const [result, setResult] = useState<PriceResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!opened) return;
    const controller = new AbortController(); setResult(null); setError(null); setLoading(true);
    getPriceReference(pnId, controller.signal).then((value) => { if (!controller.signal.aborted) setResult(value); }).catch((reason: unknown) => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "参考价暂不可用"); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [pnId, opened, attempt]);
  return <Card title="历史参考价" className="form-alert" extra={<Button loading={loading} onClick={() => { setOpened(true); setAttempt((value) => value + 1); }}>{opened ? "刷新" : "查看参考价"}</Button>}>
    <Typography.Paragraph type="secondary">历史采购价和售价仅供参考，不是本商品的定价。</Typography.Paragraph>
    {error && <Alert type="info" showIcon message={error} />}
    {result?.purchase_restricted && <Typography.Paragraph type="secondary">采购价：无权查看</Typography.Paragraph>}
    {result && !result.purchase_restricted && !result.prices.some((price) => price.kind === "purchase") && <Typography.Paragraph type="secondary">采购价：暂无数据</Typography.Paragraph>}
    {result && !result.prices.some((price) => price.kind === "sale") && <Typography.Paragraph type="secondary">售价：暂无数据</Typography.Paragraph>}
    {result && result.prices.length > 0 && <Table<ReferencePrice> size="small" rowKey={(row, index) => `${row.kind}:${row.occurred_at}:${index}`} dataSource={result.prices} scroll={{ x: 520 }} pagination={{ pageSize: 10, hideOnSinglePage: true }} locale={{ emptyText: "暂无历史价格" }} columns={[
      { title: "类型", dataIndex: "kind", render: (kind: string) => kind === "purchase" ? "采购" : "销售" },
      { title: "金额", render: (_, row) => `${row.amount} ${row.currency}` },
      { title: "时间（北京时间）", dataIndex: "occurred_at", render: (value: string) => new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false }) },
      { title: "来源", dataIndex: "source" },
    ]} />}
  </Card>;
}
