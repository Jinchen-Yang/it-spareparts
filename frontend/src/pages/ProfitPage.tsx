import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Alert, App, Card, Segmented, DatePicker, Switch, Button, Space, Tag, Statistic, Row, Col } from "antd";
import type { ColumnsType } from "antd/es/table";
import ResizableTable from "../components/ResizableTable";
import PageHeader from "../components/PageHeader";
import dayjs, { type Dayjs } from "dayjs";
import { useUrlState } from "../hooks/useUrlState";
import { isStrictIsoDate, strictIsoDateRange } from "../utils/date";
import api from "../api";
import { completeTaxPair, pct, splitFixed, money } from "../utils/format";
import type { TaxSplit } from "../utils/format";
import { useTaxBasis, TaxMoney } from "../context/TaxBasis";
import { isCurrentProfitRevision, recomputeProfit, useProfitRecompute } from "./profitRecompute";

interface ProfitRow {
  dimension: string;
  revenue: number | null;
  revenue_inc?: number | null;
  revenue_ex?: number | null;
  revenue_costed: number | null;
  revenue_costed_inc?: number | null;
  revenue_costed_ex?: number | null;
  cost_moving_avg: number | null;
  cost_moving_avg_inc?: number | null;
  cost_moving_avg_ex?: number | null;
  gross_profit_moving: number | null;
  gross_profit_moving_inc?: number | null;
  gross_profit_moving_ex?: number | null;
  gross_margin_moving: number | null;
  cost_fifo: number | null;
  cost_fifo_inc?: number | null;
  cost_fifo_ex?: number | null;
  gross_profit_fifo: number | null;
  gross_profit_fifo_inc?: number | null;
  gross_profit_fifo_ex?: number | null;
  gross_margin_fifo: number | null;
  lines: number;
  no_cost: number | null;
  excluded_revenue: number | null;
}

type ProfitMoneyField =
  | "revenue"
  | "revenue_costed"
  | "cost_moving_avg"
  | "gross_profit_moving"
  | "cost_fifo"
  | "gross_profit_fifo";

function profitMoneyPair(row: ProfitRow, field: ProfitMoneyField): TaxSplit {
  const explicit = completeTaxPair(
    row[`${field}_inc` as keyof ProfitRow] as number | null | undefined,
    row[`${field}_ex` as keyof ProfitRow] as number | null | undefined,
  );
  return explicit.inc != null || explicit.ex != null
    ? explicit
    : splitFixed(row[field], "ex");
}

const DIM_LABEL: Record<string, string> = { part: "型号", salesperson: "销售员", customer: "客户" };

export default function ProfitPage() {
  const { message } = App.useApp();
  const basis = useTaxBasis("sales");
  const role = localStorage.getItem("role") || "";
  const isAdmin = role === "admin";
  let localPerms: Record<string, boolean> = {};
  try { localPerms = JSON.parse(localStorage.getItem("permissions") || "{}"); }
  catch { localPerms = {}; }
  // own_customers_only 用户按销售员/客户聚合会泄露同事经营信息；后端硬拦，前端同步
  // 收起这些必然 403 的选项。旧权限快照缺键时按 sales 角色模板回退为受限。
  const scopedSales = !isAdmin && (localPerms.own_customers_only === true
    || (localPerms.own_customers_only == null && role === "sales"));
  const canCustomerDimension = !scopedSales && (isAdmin || localPerms.data_customer !== false);
  const canUseFinancialAnomalies = isAdmin
    || (localPerms.data_purchase_cost !== false && localPerms.data_profit !== false);
  const [urlState, patchUrl] = useUrlState({
    dimension: {
      defaultValue: scopedSales ? "part" : "salesperson",
      isValid: (value) => value === "part" || (value === "salesperson" && !scopedSales)
        || (value === "customer" && canCustomerDimension),
    },
    only_anomaly: {
      defaultValue: "false",
      isValid: (value) => value === "false" || (value === "true" && canUseFinancialAnomalies),
    },
    date_from: { defaultValue: "", isValid: isStrictIsoDate },
    date_to: { defaultValue: "", isValid: isStrictIsoDate },
  });
  const dimension = urlState.dimension;
  const onlyAnomaly = urlState.only_anomaly === "true";
  // 完整且有序的日期对才应用；不允许 URL 制造 UI 无法表达的单边范围。
  const dates = strictIsoDateRange(urlState.date_from, urlState.date_to);
  const dateFrom = dates?.from;
  const dateTo = dates?.to;
  const range = useMemo<[Dayjs, Dayjs] | null>(() => (
    dateFrom && dateTo ? [dayjs(dateFrom), dayjs(dateTo)] : null
  ), [dateFrom, dateTo]);
  const { recomputing, revision } = useProfitRecompute();
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const params = useMemo(() => ({
    dimension,
    only_anomaly: onlyAnomaly,
    date_from: dateFrom,
    date_to: dateTo,
  }), [dimension, onlyAnomaly, dateFrom, dateTo]);

  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{
    params: typeof params;
    revision: number;
    attempt: number;
    rows: ProfitRow[] | null;
  } | null>(null);
  // 切换条件或重算后，首帧就让表格、合计和导出同时失效。
  const current = !recomputing && result?.params === params && result.revision === revision
    && result.attempt === attempt ? result : null;
  const loading = current === null;
  const loadFailed = current?.rows === null;
  const rows = current?.rows ?? [];
  const [exporting, setExporting] = useState(false);
  const exportRequest = useRef<AbortController | null>(null);
  const canExport = !exporting && rows.length > 0;

  // 导出仅属于发起时的查询结果。换条件、重算或离页时同步取消，避免迟到的下载和提示。
  useLayoutEffect(() => {
    setExporting(false);
    return () => {
      exportRequest.current?.abort();
      exportRequest.current = null;
    };
  }, [current]);

  useEffect(() => {
    if (recomputing) return;
    let active = true;
    const load = async () => {
      try {
        const { data } = await api.get("/profit", { params });
        if (active && isCurrentProfitRevision(revision)) setResult({ params, revision, attempt, rows: data.rows });
      } catch {
        if (!active || !isCurrentProfitRevision(revision)) return;
        setResult({ params, revision, attempt, rows: null });
      }
    };
    void load();
    return () => { active = false; };
  }, [params, recomputing, revision, attempt]);

  const recompute = async () => {
    try {
      const data = await recomputeProfit();
      if (!data || !mounted.current) return;
      message.success(`重算完成：${data.sales_lines} 行，无成本 ${data.no_cost}，负毛利 ${data.neg_margin}`);
    } catch {
      if (mounted.current) message.error("重算失败（需要管理员权限）");
    }
  };

  const exportCsv = async () => {
    if (!canExport || exportRequest.current || !isCurrentProfitRevision(revision)) return;
    const controller = new AbortController();
    exportRequest.current = controller;
    setExporting(true);
    try {
      const { data } = await api.get("/profit/export", { params, responseType: "blob", signal: controller.signal });
      if (controller.signal.aborted || !isCurrentProfitRevision(revision)) return;
      const url = URL.createObjectURL(data);
      try {
        const a = document.createElement("a");
        a.href = url;
        a.download = `profit_${dimension}.csv`;
        a.click();
      } finally {
        URL.revokeObjectURL(url);
      }
    } catch {
      if (!controller.signal.aborted && isCurrentProfitRevision(revision)) message.error("导出失败，请稍后重试");
    } finally {
      if (exportRequest.current === controller) {
        exportRequest.current = null;
        setExporting(false);
      }
    }
  };

  const pctCol = (v: number | null) => (
    <span style={{ color: v != null && v < 0 ? "var(--mb-danger)" : undefined }}>{pct(v, 2)}</span>
  );

  // 利润 API 的既有金额字段均为未税口径；展示含税侧时统一按 13% 补齐。
  // 新 API 双值优先；仅兼容旧响应时才由未税原值按 13% 补齐。
  const moneyTwoCols = (
    field: ProfitMoneyField, incTitle: string, exTitle: string, width: number,
    opts?: { sorter?: boolean },
  ): ColumnsType<ProfitRow> => {
    // 列已拆成含税/不含税两列，单元格只渲染本列单值（表格里不套内联双值 TaxMoney）。
    const cell = (row: ProfitRow, side: "inc" | "ex") => {
      const val = profitMoneyPair(row, field)[side];
      return <span style={{ color: val != null && val < 0 ? "var(--mb-danger)" : undefined }}>{money(val)}</span>;
    };
    return [
      ...(basis !== "ex" ? [{ title: incTitle, key: `${String(field)}_inc`, width, align: "right" as const,
        render: (_: unknown, r: ProfitRow) => cell(r, "inc"),
        sorter: opts?.sorter
          ? (a: ProfitRow, b: ProfitRow) =>
            (profitMoneyPair(a, field).inc ?? 0) - (profitMoneyPair(b, field).inc ?? 0)
          : undefined }] as ColumnsType<ProfitRow> : []),
      ...(basis !== "inc" ? [{ title: exTitle, key: `${String(field)}_ex`, width, align: "right" as const,
        render: (_: unknown, r: ProfitRow) => cell(r, "ex"),
        sorter: opts?.sorter
          ? (a: ProfitRow, b: ProfitRow) =>
            (profitMoneyPair(a, field).ex ?? 0) - (profitMoneyPair(b, field).ex ?? 0)
          : undefined }] as ColumnsType<ProfitRow> : []),
    ];
  };

  const cols: ColumnsType<ProfitRow> = [
    { title: DIM_LABEL[dimension], dataIndex: "dimension", width: 180, fixed: "left", ellipsis: true },
    ...moneyTwoCols("revenue", "营收总(含税)", "营收总(不含税)", 130, { sorter: true }),
    ...moneyTwoCols("revenue_costed", "可比营收(含税)", "可比营收(不含税)", 120),
    {
      title: "移动加权",
      children: [
        ...moneyTwoCols("cost_moving_avg", "成本(含税)", "成本(不含税)", 120),
        ...moneyTwoCols("gross_profit_moving", "毛利(含税)", "毛利(不含税)", 120, { sorter: true }),
        { title: "毛利率", dataIndex: "gross_margin_moving", width: 90, align: "right", render: pctCol },
      ],
    },
    {
      title: "先进先出 FIFO",
      children: [
        ...moneyTwoCols("cost_fifo", "成本(含税)", "成本(不含税)", 120),
        ...moneyTwoCols("gross_profit_fifo", "毛利(含税)", "毛利(不含税)", 120, { sorter: true }),
        { title: "毛利率", dataIndex: "gross_margin_fifo", width: 90, align: "right", render: pctCol },
      ],
    },
    { title: "行数", dataIndex: "lines", width: 70, align: "right" },
    { title: "无成本", dataIndex: "no_cost", width: 80, align: "right",
      render: (v: number | null) => (v ? <Tag color="orange">{v}</Tag> : v) },
  ];

  const sumMoney = (field: ProfitMoneyField, side: keyof TaxSplit): number | null => {
    const values = rows
      .map((row) => profitMoneyPair(row, field)[side])
      .filter((value): value is number => typeof value === "number");
    return values.length ? values.reduce((total, value) => total + value, 0) : null;
  };
  const totalPair = (field: ProfitMoneyField): TaxSplit => ({
    inc: sumMoney(field, "inc"),
    ex: sumMoney(field, "ex"),
  });
  const totalRevPair = totalPair("revenue");
  const totalRevCosted = sumMoney("revenue_costed", "ex");
  const totalGpMaPair = totalPair("gross_profit_moving");
  const totalGpFifoPair = totalPair("gross_profit_fifo");
  const marginText = (profit: number | null, revenue: number | null) => (
    profit != null && revenue != null && revenue !== 0
      ? `${((profit / revenue) * 100).toFixed(2)}%`
      : "-"
  );

  return (
    <Space direction="vertical" size="large" style={{ width: "100%" }}>
      <PageHeader
        title="利润分析"
        subtitle="按型号 / 销售员 / 客户维度聚合营收与毛利（移动加权 + FIFO 两种成本法并列）"
      />
      <Card>
        <Space wrap size="large">
          <Segmented
            value={dimension}
            onChange={(v) => patchUrl({ dimension: String(v) })}
            options={[
              { label: "按型号", value: "part" },
              ...(!scopedSales ? [{ label: "按销售员", value: "salesperson" }] : []),
              ...(canCustomerDimension ? [{ label: "按客户", value: "customer" }] : []),
            ]}
          />
          <DatePicker.RangePicker value={range} onChange={(value) => patchUrl({
            date_from: value?.[0]?.format("YYYY-MM-DD"),
            date_to: value?.[1]?.format("YYYY-MM-DD"),
          })} />
          {canUseFinancialAnomalies && (
            <Space>
              仅看异常
              <Switch checked={onlyAnomaly} onChange={(value) => patchUrl({ only_anomaly: String(value) })} />
            </Space>
          )}
          <Tag color="blue">移动加权 + FIFO 并排</Tag>
          {isAdmin && (
            <Button type="primary" loading={recomputing} disabled={recomputing} onClick={recompute}>重算</Button>
          )}
          <Button aria-label="导出 CSV" aria-busy={exporting} onClick={exportCsv}
            loading={exporting} disabled={!canExport}>导出 CSV</Button>
        </Space>
      </Card>

      <Row gutter={16}>
        <Col span={8}><Card size="small">
          <Statistic title="合计营收" value={0}
            formatter={() => <TaxMoney scope="sales" inc={totalRevPair.inc} ex={totalRevPair.ex} />} />
        </Card></Col>
        <Col span={8}><Card size="small">
          <Statistic title="移动加权 · 毛利" value={0}
            valueStyle={{ color: totalGpMaPair.ex != null && totalGpMaPair.ex < 0 ? "var(--mb-danger)" : undefined }}
            formatter={() => <TaxMoney scope="sales" inc={totalGpMaPair.inc} ex={totalGpMaPair.ex} />} />
          <span style={{ color: "var(--mb-text-3)" }}>毛利率 {marginText(totalGpMaPair.ex, totalRevCosted)}</span>
        </Card></Col>
        <Col span={8}><Card size="small">
          <Statistic title="先进先出 FIFO · 毛利" value={0}
            valueStyle={{ color: totalGpFifoPair.ex != null && totalGpFifoPair.ex < 0 ? "var(--mb-danger)" : undefined }}
            formatter={() => <TaxMoney scope="sales" inc={totalGpFifoPair.inc} ex={totalGpFifoPair.ex} />} />
          <span style={{ color: "var(--mb-text-3)" }}>毛利率 {marginText(totalGpFifoPair.ex, totalRevCosted)}</span>
        </Card></Col>
      </Row>

      <Card title={`利润 · ${DIM_LABEL[dimension]}维度`}>
        {loadFailed ? (
          <Alert
            type="error"
            showIcon
            message="利润数据加载失败，请稍后重试或检查网络/权限"
            action={<Button onClick={() => setAttempt((value) => value + 1)}>重试</Button>}
          />
        ) : (
          <ResizableTable
            storageKey="profit"
            rowKey="dimension"
            size="small"
            loading={loading}
            columns={cols}
            dataSource={rows}
            scroll={{ x: basis === "both" ? 2100 : 1320 }}
            pagination={{ pageSize: 20, showSizeChanger: true }}
          />
        )}
      </Card>
    </Space>
  );
}
