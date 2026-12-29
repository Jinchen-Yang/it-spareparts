import { api } from "../../api";
import { projectBase } from "./projectPath";

// ===== 前置库 / 官方返还率 / 收回清单 / 坏件变卖 / 工作簿 v3 / 回款凭证 / 报销对账 =====
// 全部挂在项目稳定路径下：登录 + page_maintenance + 项目范围；
// 金额字段按 data_purchase_cost / data_profit 脱敏，缺数据一律 null，前端不得伪造。

export interface MaintenanceFrontStockRow {
  stock_id: string;
  part_id: number;
  pn: string;
  description: string | null;
  warehouse_name: string;
  qty: number;
  unit_cost_ex_tax: number | null;
  unit_cost_inc_tax: number | null;
  value_ex_tax: number | null;
  value_inc_tax: number | null;
  last_inbound_at: string | null;
  age_days: number | null;
  last_consumed_at: string | null;
  days_since_last_consumption: number | null;
  /** 入库超 90 天且（从未领用或最近领用也超 90 天）；新入库未领用件不算超期。 */
  stale_90d: boolean;
}

export type MaintenanceFrontStockCompleteness =
  | "complete"
  | "incomplete"
  | "not_visible";

export interface MaintenanceFrontStockSummary {
  project_id: string;
  rows: MaintenanceFrontStockRow[];
  total_qty: number;
  total_value_ex_tax: number | null;
  total_value_inc_tax: number | null;
  value_completeness: MaintenanceFrontStockCompleteness;
  /** 当前账号是否可见成本/估值；false 时金额字段恒为 null。 */
  cost_visible: boolean;
  stale_90d_count: number;
}

export const getMaintenanceProjectFrontStock = (projectId: string) =>
  api.get<MaintenanceFrontStockSummary>(`${projectBase(projectId)}/front-stock`);

export interface MaintenanceRecoveryGoodReturnedRow {
  source_ref: string;
  qty: number;
  occurred_at: string | null;
  reason: string | null;
}

export interface MaintenanceRecoveryBadReturnedRow {
  head_no: string;
  pn: string;
  part_id: number;
  qty: number;
  test_result: string | null;
  occurred_at: string | null;
}

export interface MaintenanceRecoverySummary {
  project_id: string;
  good_returned: MaintenanceRecoveryGoodReturnedRow[];
  good_returned_total_qty: number;
  bad_returned: MaintenanceRecoveryBadReturnedRow[];
  bad_returned_total_qty: number;
  remaining_stock: MaintenanceFrontStockRow[];
  remaining_total_qty: number;
}

export const getMaintenanceProjectRecoverySummary = (projectId: string) =>
  api.get<MaintenanceRecoverySummary>(`${projectBase(projectId)}/recovery-summary`);

export interface MaintenanceSalvageRow {
  salvage_id: string;
  pn: string;
  part_id: number | null;
  qty: number;
  /** 变卖收入（含税，登记原值）。 */
  revenue: number;
  salvage_date: string;
  buyer_note: string | null;
  reason: string | null;
  operated_by: string;
  is_active: boolean;
  version: number;
  stock_deducted: boolean;
  /** 登记时冻结的成本证据（含税）；缺成本不按 0。 */
  cost_basis_inc_tax: number | null;
  cost_source_ref: string | null;
  cost_algorithm_version: string | null;
  /** 贡献毛利（含税）= 收入 − 冻结成本 × 数量；缺成本为 null。 */
  margin: number | null;
}

export interface MaintenanceSalvageDirectory {
  project_id: string;
  rows: MaintenanceSalvageRow[];
  active_count: number;
  total_revenue: number;
  total_margin: number | null;
  margin_completeness: "complete" | "incomplete";
}

/** 坏件变卖清单：读端要求 data_profit（含成本与毛利），无权限 403。 */
export const listMaintenanceSalvages = (projectId: string) =>
  api.get<MaintenanceSalvageDirectory>(`${projectBase(projectId)}/salvages`);
