import { Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import type { PurchaseRow, SalesRow, InventoryRow } from "../../api";
import { completeTaxPair, money, splitByFlag, splitFixed } from "../../utils/format";
import type { TaxSplit } from "../../utils/format";
import { useTaxBasis } from "../../context/TaxBasis";

function purchasePricePair(row: PurchaseRow): TaxSplit {
  // 甲方明确：未标注税口径统一按未税。旧/新后端若错误地把 None 归到含税，
  // 这里仍以该业务规则为准；已明确口径时优先使用后端双值。
  if (row.is_tax_inclusive == null) return splitByFlag(row.unit_price, null);
  const explicit = completeTaxPair(row.price_inc, row.price_ex);
  return explicit.inc != null || explicit.ex != null
    ? explicit
    : splitByFlag(row.unit_price, row.is_tax_inclusive);
}

function salesPricePair(row: SalesRow): TaxSplit {
  const explicit = completeTaxPair(row.price_inc, row.price_ex);
  return explicit.inc != null || explicit.ex != null
    ? explicit
    : splitFixed(row.unit_price, "inc");
}

export function usePartOverviewColumns() {
  const purchaseBasis = useTaxBasis("purchase");
  const salesBasis = useTaxBasis("sales");
  const purCols: ColumnsType<PurchaseRow> = [
    { title: "采购单号", dataIndex: "order_no", width: 170, ellipsis: true },
    { title: "日期", dataIndex: "order_date", width: 110 },
    { title: "类型", dataIndex: "source_type", width: 90,
      render: (v: string | null) => v === "维保需求"
        ? <Tag color="orange" title="不计入成本">维保</Tag>
        : v === "回收" ? <Tag>回收</Tag>
        : v },
    { title: "供应商", dataIndex: "supplier", width: 160, ellipsis: true },
    { title: "数量", dataIndex: "qty", width: 70 },
    // 单价按订单税口径解释原值，缺失侧统一按 13% 补齐；未标注按未税原值。
    ...(purchaseBasis !== "ex" ? [{ title: "单价(含税)", key: "up_inc", width: 90, align: "right" as const,
      render: (_: unknown, r: PurchaseRow) => money(purchasePricePair(r).inc) }] as ColumnsType<PurchaseRow> : []),
    ...(purchaseBasis !== "inc" ? [{ title: "单价(不含税)", key: "up_ex", width: 90, align: "right" as const,
      render: (_: unknown, r: PurchaseRow) => money(purchasePricePair(r).ex) }] as ColumnsType<PurchaseRow> : []),
  ];
  const salCols: ColumnsType<SalesRow> = [
    { title: "销售单号", dataIndex: "order_no", width: 170, ellipsis: true },
    { title: "日期", dataIndex: "order_date", width: 110 },
    { title: "客户", dataIndex: "customer", width: 160, ellipsis: true },
    { title: "数量", dataIndex: "qty", width: 70 },
    // 销售价原值为含税，未税侧统一按 13% 换算。
    ...(salesBasis !== "ex" ? [{ title: "单价(含税)", key: "sp_inc", width: 100, align: "right" as const,
      render: (_: unknown, r: SalesRow) => money(salesPricePair(r).inc) }] as ColumnsType<SalesRow> : []),
    ...(salesBasis !== "inc" ? [{ title: "单价(不含税)", key: "sp_ex", width: 100, align: "right" as const,
      render: (_: unknown, r: SalesRow) => money(salesPricePair(r).ex) }] as ColumnsType<SalesRow> : []),
  ];
  const invCols: ColumnsType<InventoryRow> = [
    { title: "仓库", dataIndex: "warehouse" },
    { title: "可用数量", dataIndex: "display_qty", width: 100 },
    { title: "源系统数量", dataIndex: "source_qty", width: 110 },
    // 成本/库存估值原值为未税，含税侧统一按 13% 换算。
    ...(purchaseBasis !== "ex" ? [{ title: "单位成本(含税)", key: "uc_inc", width: 110, align: "right" as const,
      render: (_: unknown, r: InventoryRow) => money(splitFixed(r.unit_cost, "ex").inc) }] as ColumnsType<InventoryRow> : []),
    ...(purchaseBasis !== "inc" ? [{ title: "单位成本(不含税)", key: "uc_ex", width: 110, align: "right" as const,
      render: (_: unknown, r: InventoryRow) => money(splitFixed(r.unit_cost, "ex").ex) }] as ColumnsType<InventoryRow> : []),
    ...(purchaseBasis !== "ex" ? [{ title: "库存金额(含税)", key: "iv_inc", width: 120, align: "right" as const,
      render: (_: unknown, r: InventoryRow) => money(splitFixed(r.inventory_value, "ex").inc) }] as ColumnsType<InventoryRow> : []),
    ...(purchaseBasis !== "inc" ? [{ title: "库存金额(不含税)", key: "iv_ex", width: 120, align: "right" as const,
      render: (_: unknown, r: InventoryRow) => money(splitFixed(r.inventory_value, "ex").ex) }] as ColumnsType<InventoryRow> : []),
  ];

  return { purCols, salCols, invCols };
}
