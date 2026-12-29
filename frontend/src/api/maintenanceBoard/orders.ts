import type { MaintenanceOrderContact } from "../maintenanceOrderContact";
import type { DemandReturnSummary, DemandReturnSummaryError } from "../maintenanceReturnRequestSummary";
import type { KnownCostStat, Stat } from "./overview";

export interface BoardOrderRow extends MaintenanceOrderContact {
  /** 按当前合同筛选后的所有可见单据判定，旧后端未提供。 */
  duplicate_order_no?: boolean;
  return_summary?: DemandReturnSummary | null;
  return_summary_error?: DemandReturnSummaryError;
  source_order_id: string;
  order_no: string;
  order_date: string | null;
  data_status: string | null;
  /** 合同筛选只使用挂靠的销售订单号（XSDD，issue 259）。WBDD 单号本身不含合同号。 */
  linked_sales_order_no: string | null;
  project_raw: string | null;
  is_pre_delivery: boolean;
  line_count: number;
  known_apply_cost_inc_tax: KnownCostStat;
  /** 自报四列：与 facts **纯并排**，服务端不产出任何差异判定（铁律 3 / M4-4）。 */
  self_report: {
    head_demand_qty: string | number | null;
    head_purchase_qty: string | number | null;
    head_shipped_qty: string | number | null;
    head_returned_qty: string | number | null;
  };
  facts: {
    shipped_qty: Stat<string | number>;
    returned_good_qty: Stat<string | number>;
    returned_bad_qty: Stat<string | number>;
  };
  /** facts 的口径：'project' = 项目级卷积（非本单数量）；null = 无项目口径（未归属桶）。 */
  facts_scope: "project" | null;
}

export type BoardOrderIdentity = Pick<BoardOrderRow, "source_order_id" | "order_no" | "duplicate_order_no">;

export interface BoardOrders {
  /** null 表示选中单已不在当前范围，缺失表示未请求复核或连接旧后端。 */
  selected_order?: BoardOrderIdentity | null;
  rows: BoardOrderRow[];
  total: number;
  page: number;
  page_size: number;
}

/** 互通池归属：in_pool=null 表示 PN 未标准化、无法判断（不等于「不在池」）。 */
export interface PoolMembership {
  in_pool: boolean | null;
  pool_name: string | null;
  pool_status: "active" | "archived" | null;
}

/** PN 证据行：14 个流转状态列**原样**展示，不参与任何计算（铁律 3）。 */
export interface BoardLineRow {
  raw_line_id: string;
  pn_std: string | null;
  pn_raw: string | null;
  pool: PoolMembership;
  description: string | null;
  qty: string | number | null;
  return_qty: string | number | null;
  purchase_qty: string | number | null;
  purchased_qty: string | number | null;
  pending_purchase_qty: string | number | null;
  direct_ship_qty: string | number | null;
  warehouse_need_qty: string | number | null;
  warehouse_shipped_qty: string | number | null;
  supplied_qty: string | number | null;
  pending_supply_qty: string | number | null;
  returned_qty: string | number | null;
  pending_return_qty: string | number | null;
  consumed_qty: string | number | null;
  demand_pending_return_qty: string | number | null;
  change_warehouse_purchase_qty: string | number | null;
  return_old_part: string | null;
  serial_numbers: string | null;
  known_apply_cost_inc_tax: Stat<string | number>;
  unit_cost_ex_tax: Stat<string | number>;
  unit_cost_inc_tax: Stat<string | number>;
  cost_source: Stat<string>;
  confidence: Stat<string>;
}

export interface BoardLines {
  rows: BoardLineRow[];
  total: number;
  page: number;
  page_size: number;
}
