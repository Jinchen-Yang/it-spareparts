import { useState } from "react";
import { Alert, Card, DatePicker, Table } from "antd";
import {
  fetchPurchaseReturnCosts,
  type PurchaseReturnCostMonth,
} from "../../../api/purchaseAnalytics";
import { businessToday } from "../../../utils/date";
import { useDashboardRead } from "./useDashboardRead";

type Props = {
  owner: string | null;
  onStale: () => void;
  revision: number;
  costRestricted: boolean;
};

export default function PurchaseReturnCosts({ owner, onStale, revision, costRestricted }: Props) {
  const [year, setYear] = useState(() => businessToday().year());
  const result = useDashboardRead(
    costRestricted ? null : JSON.stringify([year, revision]),
    async () => (await fetchPurchaseReturnCosts(year)).data.items,
    owner,
    onStale,
  );
  if (costRestricted) return <Alert type="warning" showIcon message="当前账号无采购成本权限" />;

  const byMonth = new Map(result?.data?.map((item) => [item.month, item]));
  const rows: PurchaseReturnCostMonth[] = result?.data
    ? Array.from({ length: 12 }, (_, i) => {
        const month = String(year) + "-" + String(i + 1).padStart(2, "0");
        return byMonth.get(month) ?? { month, cost_amount: null, orders: 0, missing_amount_orders: 0 };
      })
    : [];
  return (
    <Card
      title="直采直退月度成本"
      extra={
        <DatePicker
          aria-label="退货年份"
          picker="year"
          allowClear={false}
          value={businessToday().startOf("year").year(year)}
          disabledDate={(value) => value.year() < 2000 || value.year() > 2100}
          onChange={(value) => { if (value) setYear(value.year()); }}
        />
      }
    >
      <p>按退货日期统计已生效的直采直退单。原件请在「数据导入」选择仓单上传。</p>
      {result?.error ? <Alert type="error" showIcon message={result.error} /> : (
        <Table<PurchaseReturnCostMonth>
          size="small"
          rowKey="month"
          dataSource={rows}
          loading={!result}
          pagination={false}
          scroll={{ x: 470 }}
          columns={[
            { title: "月份", dataIndex: "month" },
            { title: "已知退货成本（元）", dataIndex: "cost_amount", align: "right",
              render: (amount: string | null, row) => amount ?? (row.orders ? "未知" : "无数据") },
            { title: "退货单数", dataIndex: "orders", align: "right",
              render: (orders: number) => orders || "—" },
            { title: "缺金额单数", dataIndex: "missing_amount_orders", align: "right",
              render: (missing: number, row) => row.orders ? missing : "—" },
          ]}
        />
      )}
    </Card>
  );
}
