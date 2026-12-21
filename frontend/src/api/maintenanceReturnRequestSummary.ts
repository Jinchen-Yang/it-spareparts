export type DemandReturnSummaryError = "summary_unavailable";

/** 项目或整单截至当前的有效数量。未知数值保留 null。 */
export interface MaintenanceQuantities {
  demand_qty: string | null;
  issued_qty: string | null;
  unused_qty: string | null;
  remaining_demand_qty: string | null;
  required_qty: string | null;
  exempt_qty: string | null;
  replaced_qty: string | null;
  pending_return_qty: string | null;
  unclassified_qty: string | null;
  pending_requirement_qty: string | null;
  unlinked_issue_qty: string | null;
  unlinked_receipt_qty: string | null;
  needs_review: boolean;
  review_required_count?: number;
  requirement_mismatch_count?: number;
  pending_order_count?: number;
  ownership_conflicts?: number;
}

/** 方案 A 数量摘要：当前累计整单数量，数量保持十进制字符串。 */
export interface DemandReturnSummary {
  quantity_summary?: MaintenanceQuantities | null;
  source_order_id: string;
  order_no: string | null;
  project_id: string | null;
  effective: boolean;
  demand_qty: string | null;
  received_qty: string | null;
  pending_qty: string | null;
  remaining_qty: string | null;
  over_received_qty: string | null;
  basis_state: "complete" | "incomplete" | "inactive" | "ownership_conflict";
  reason_codes: string[];
  undated_receipt_qty: string | null;
}
