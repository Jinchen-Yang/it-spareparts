import { useMemo } from "react";
import { Link } from "react-router-dom";
import { Alert, Card, Space, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { getStats, listDossiers, type Stats } from "../api";
import { useQuery } from "../api/useStore";
import { fmtMoney, PageHeader, StageTag } from "../components/common";

type SellerRow = Stats["bySeller"][number];
type PartRow = Stats["byPart"][number];
type LongRow = Stats["longClaimed"][number];

function discountOf(r: PartRow): string {
  if (r.avgSold === null || r.refSale === null || r.refSale <= 0) return "—";
  return `${Math.round((r.avgSold / r.refSale) * 100)}%`;
}

export default function StatsPage() {
  const stats = useQuery(() => getStats(), []);
  // 只为把长期未售的档案号变成链接：取已领档案的 dossierNo → dossierId 映射
  const claimed = useQuery(() => listDossiers({ status: ["claimed"] }), []);
  const idByNo = useMemo(() => new Map((claimed.data ?? []).map((d) => [d.dossierNo, d.dossierId])), [claimed.data]);

  const s = stats.data;
  const inStock = s ? s.byStatus.enrich + s.byStatus.ready + s.byStatus.claimed : 0;

  const sellerCols: ColumnsType<SellerRow> = [
    { title: "卖出人", dataIndex: "name" },
    { title: "已售出件数", dataIndex: "count", width: 120, align: "right" },
    { title: "已售出金额", dataIndex: "revenue", width: 140, align: "right", render: (v: number) => fmtMoney(v) },
  ];

  const partCols: ColumnsType<PartRow> = [
    { title: "型号（PN）", dataIndex: "pnStd", render: (v: string) => <span className="mono">{v || "—"}</span> },
    { title: "品牌", dataIndex: "brand", render: (v: string) => v || <span className="muted">—</span> },
    { title: "在册", dataIndex: "inStock", width: 80, align: "right" },
    { title: "已售", dataIndex: "sold", width: 80, align: "right" },
    { title: "平均成交价", dataIndex: "avgSold", width: 120, align: "right", render: (v: number | null) => fmtMoney(v) },
    { title: "参考成交价", dataIndex: "refSale", width: 120, align: "right", render: (v: number | null) => fmtMoney(v) },
    {
      title: "成交价 / 参考价",
      key: "discount",
      width: 140,
      align: "right",
      render: (_, r) => {
        const t = discountOf(r);
        return t === "—" ? <span className="muted">—</span> : <Tag color="blue" style={{ marginRight: 0 }}>{t}</Tag>;
      },
    },
  ];

  const longCols: ColumnsType<LongRow> = [
    {
      title: "档案号",
      dataIndex: "dossierNo",
      render: (v: string) => {
        const id = idByNo.get(v);
        return id ? <Link to={`/dossiers/${id}`}>{v}</Link> : <span className="mono">{v}</span>;
      },
    },
    { title: "领单人", dataIndex: "claimant" },
    { title: "已领天数", dataIndex: "days", width: 100, align: "right", render: (v: number) => <span style={{ color: "var(--c-warning)", fontWeight: 600 }}>{v} 天</span> },
  ];

  return (
    <div className="page">
      <PageHeader
        title="统计"
        sub={
          <>
            只展示件数与金额，不算财务毛利
            <StageTag stage="M1" />
          </>
        }
      />
      {stats.error && <Alert type="error" showIcon message={stats.error} style={{ marginBottom: 12 }} />}
      <div className="kpi-row">
        <div className="kpi">
          <div className="n">{inStock}</div>
          <div className="l">在册（待补全 + 可领 + 已领）</div>
        </div>
        <div className="kpi">
          <div className="n">{s?.byStatus.ready ?? 0}</div>
          <div className="l">可领</div>
        </div>
        <div className="kpi">
          <div className="n">{s?.byStatus.claimed ?? 0}</div>
          <div className="l">已领</div>
        </div>
        <div className="kpi">
          <div className="n">{s?.soldThisMonth ?? 0}</div>
          <div className="l">已售出（本月）</div>
        </div>
        <div className="kpi">
          <div className="n">{s ? fmtMoney(s.revenueThisMonth) : "—"}</div>
          <div className="l">已售出金额（本月）</div>
        </div>
      </div>

      <Space direction="vertical" style={{ width: "100%" }} size={16}>
        <Card size="small" title="按人" extra={<span className="muted" style={{ fontSize: 12 }}>按回填时登记的「实际卖出人」计</span>}>
          <Table<SellerRow> size="small" rowKey="name" loading={stats.loading} columns={sellerCols} dataSource={s?.bySeller ?? []} pagination={false} />
        </Card>

        <Card
          size="small"
          title="按型号"
          extra={<span className="muted" style={{ fontSize: 12 }}>「成交价 / 参考价」= 平均成交价 ÷ 公司销售订单价格库同 PN 成交中位价；参考价缺失（候选池 50.4% 未命中）则不算</span>}
        >
          <Table<PartRow> size="small" rowKey="pnStd" loading={stats.loading} columns={partCols} dataSource={s?.byPart ?? []} pagination={{ pageSize: 15, showSizeChanger: false }} />
        </Card>

        <Card size="small" title="已领超过 N 天（长期未售提示）" extra={<span className="muted" style={{ fontSize: 12 }}>N 在系统设置里配置；只提示，不自动释放领单</span>}>
          <Table<LongRow> size="small" rowKey="dossierNo" loading={stats.loading} columns={longCols} dataSource={s?.longClaimed ?? []} pagination={false} locale={{ emptyText: "没有超期的已领件" }} />
        </Card>

        <Typography.Paragraph className="muted" style={{ fontSize: 12, marginBottom: 0 }}>
          更多看板（按人 / 型号下钻、月度趋势、渠道账号红线、出清参考毛利）属 M2 可选扩展，待 03 P1-12 裁决后再做。
        </Typography.Paragraph>
      </Space>
    </div>
  );
}
