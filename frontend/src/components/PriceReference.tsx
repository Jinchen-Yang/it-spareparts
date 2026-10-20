import { useEffect, useState } from "react";
import { Alert, Button, Card, Table, Typography } from "antd";
import {
  ApiError,
  getPriceReference,
  type PriceReference as PriceResult,
  type ReferencePrice,
  type SalesAverageCalculation,
} from "../api";

const METHOD_LABELS: Record<SalesAverageCalculation["method"], string> = {
  time_decay_qty_weighted: "时间衰减数量加权",
  time_decay_line_weighted: "时间衰减逐行等权",
};

function percent(value: string): string {
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return value;
  return `${(numeric * 100).toFixed(4).replace(/\.?0+$/, "")}%`;
}

function nominalSampleNote(
  row: ReferencePrice,
  calculation?: SalesAverageCalculation | null,
): string | null {
  if (!row.tax_basis || row.nominal_sample_count == null || row.nominal_sample_count <= 0) return null;
  if (row.kind === "sale" && !calculation) return null;
  const rate = row.kind === "sale" && calculation ? percent(calculation.fallback_tax_rate) : "13%";
  const basis = row.tax_basis === "inc_tax" ? "含税" : "未税";
  return `其中 ${row.nominal_sample_count} 行按名义 ${rate} 推算${basis}，不代表实际票面税率`;
}

function rowType(row: ReferencePrice): string {
  if (row.kind === "purchase") {
    if (!row.tax_basis || !row.window) return "采购";
    const days = (Date.parse(row.window.end) - Date.parse(row.window.start)) / 86_400_000 + 1;
    const basis = row.tax_basis === "inc_tax" ? "含税" : "不含税";
    return `采购均价（近 ${days} 天，时间衰减）${basis}`;
  }
  if (row.tax_basis === "inc_tax") return "销售均价（含税）";
  if (row.tax_basis === "ex_tax") return "销售均价（不含税）";
  return "销售";
}

function calculationSummary(calculation: SalesAverageCalculation): string {
  const filters = [
    `仅「${calculation.order_statuses.join("、")}」订单`,
    calculation.counts_revenue_only ? "仅计营收" : "含未计营收行",
    calculation.positive_qty_only ? "仅正数量" : "不限制数量",
    calculation.include_zero_prices ? "含零价" : "排除零价",
    calculation.exclude_confirmed_source_error ? "排除已确认源错误" : "不排除源错误",
  ];
  const method = METHOD_LABELS[calculation.method];
  const taxPolicy =
    calculation.tax_policy === "order_rate_or_13pct"
      ? `票面税率，缺失按 ${percent(calculation.fallback_tax_rate)}`
      : calculation.tax_policy;
  return [
    `销售均价口径：近 ${calculation.window_days} 天`,
    `半衰期 ${calculation.half_life_days} 天`,
    method,
    calculation.date_basis === "order_date" ? "按订单日期" : calculation.date_basis,
    ...filters,
    "销售单价含税",
    taxPolicy,
    `窗口 ${calculation.window.start} 至 ${calculation.window.end}`,
    calculation.currency,
  ].join(" · ");
}

function Secondary({ children }: { children: React.ReactNode }) {
  return (
    <Typography.Text type="secondary" style={{ display: "block", fontSize: 12 }}>
      {children}
    </Typography.Text>
  );
}

export default function PriceReference({ pnId }: { pnId: string }) {
  const [opened, setOpened] = useState(false);
  const [result, setResult] = useState<PriceResult | null>(null);
  const [error, setError] = useState<{ message: string; ambiguous: boolean } | null>(null);
  const [loading, setLoading] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!opened) return;
    const controller = new AbortController();
    setResult(null);
    setError(null);
    setLoading(true);
    getPriceReference(pnId, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setResult(value);
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) {
          setError({
            message: reason instanceof Error ? reason.message : "参考价暂不可用",
            ambiguous: reason instanceof ApiError && reason.status === 409,
          });
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [pnId, opened, attempt]);
  return (
    <Card
      title="历史参考价"
      className="form-alert"
      extra={error?.ambiguous ? null : (
        <Button
          loading={loading}
          onClick={() => {
            setOpened(true);
            setAttempt((value) => value + 1);
          }}
        >
          {opened ? "刷新" : "查看参考价"}
        </Button>
      )}
    >
      <Typography.Paragraph type="secondary">
        历史采购价和售价仅供参考，不是本商品的定价。
      </Typography.Paragraph>
      {error && (
        <Alert
          type="info"
          showIcon
          message={error.message}
          description={error.ambiguous ? "请在主数据库处理别名或合并后再查询。" : undefined}
        />
      )}
      {result?.calculation && (
        <Typography.Paragraph type="secondary">
          {calculationSummary(result.calculation)}
        </Typography.Paragraph>
      )}
      {result?.purchase_restricted && (
        <Typography.Paragraph type="secondary">采购价：无权查看</Typography.Paragraph>
      )}
      {result &&
        !result.purchase_restricted &&
        !result.prices.some((price) => price.kind === "purchase") && (
          <Typography.Paragraph type="secondary">采购价：暂无数据</Typography.Paragraph>
        )}
      {result && !result.prices.some((price) => price.kind === "sale") && (
        <Typography.Paragraph type="secondary">售价：暂无数据</Typography.Paragraph>
      )}
      {result && result.prices.length > 0 && (
        <Table<ReferencePrice>
          size="small"
          rowKey={(row, index) => `${row.kind}:${row.occurred_at}:${index}`}
          dataSource={result.prices}
          scroll={{ x: 520 }}
          pagination={{ pageSize: 10, hideOnSinglePage: true }}
          locale={{ emptyText: "暂无历史价格" }}
          columns={[
            { title: "类型", dataIndex: "kind", render: (_, row) => rowType(row) },
            {
              title: "金额",
              render: (_, row) => {
                const nominalNote = nominalSampleNote(row, result.calculation);
                return (
                  <div>
                    <div>
                      {row.amount} {row.currency}
                    </div>
                    {row.sample_count != null && row.order_count != null && (
                      <Secondary>
                        样本 {row.sample_count} 行 / {row.order_count} 单
                      </Secondary>
                    )}
                    {nominalNote && <Secondary>{nominalNote}</Secondary>}
                  </div>
                );
              },
            },
            {
              title: "时间（北京时间）",
              dataIndex: "occurred_at",
              render: (value: string, row) => (
                <div>
                  <div>
                    {row.tax_basis && row.latest_sale_date
                      ? `最近${row.kind === "purchase" ? "采购" : "销售"}日 ${row.latest_sale_date}`
                      : new Date(value).toLocaleString("zh-CN", {
                          timeZone: "Asia/Shanghai",
                          hour12: false,
                        })}
                  </div>
                  {row.oldest_sale_date && (
                    <Secondary>最旧{row.kind === "purchase" ? "采购" : "销售"}日 {row.oldest_sale_date}</Secondary>
                  )}
                  {row.window && (
                    <Secondary>
                      窗口 {row.window.start} 至 {row.window.end}
                    </Secondary>
                  )}
                </div>
              ),
            },
            { title: "来源", dataIndex: "source" },
          ]}
        />
      )}
    </Card>
  );
}
