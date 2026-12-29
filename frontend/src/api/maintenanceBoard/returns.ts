export type ReturnSheetStatus = "none" | "partial" | "complete" | "exempt" | "not_issued" | "review";

export interface ReturnSheetRow {
  order_id: string | null;
  order_no: string | null;
  duplicate_order_no: boolean;
  order_date: string | null;
  linked_sales_order_no: string | null;
  demand_type: string | null;
  warehouse: string | null;
  salesperson: string | null;
  business_type: string | null;
  part_id: number | null;
  pn: string | null;
  description: string | null;
  matched_demand: boolean;
  can_review_order: boolean;
  demand_qty: string | null;
  issued_qty: string | null;
  returned_qty: string | null;
  replaced_qty: string | null;
  unused_qty: string | null;
  required_qty: string | null;
  pending_return_qty: string | null;
  exempt_qty: string | null;
  unclassified_qty: string | null;
  pending_requirement_qty: string | null;
  status: ReturnSheetStatus;
  status_label: string;
  review_reason: string | null;
}

export interface ReturnSheet {
  rows: ReturnSheetRow[];
  total: number;
  counts: { all: number; pending: number; review: number; complete: number };
  page: number;
  page_size: number;
}

export interface ReturnSheetFilters {
  q: string;
  status: "all" | "pending" | ReturnSheetStatus;
}

export type QuantityReviewRow = {
  warehouse?: boolean;
  duplicate_order_no?: boolean;
  kind: "issue" | "receipt" | "demand" | "sync" | "restricted";
  id: string;
  number: string | null;
  project_id: string | null;
  order_id: string | null;
  order_no: string | null;
  pn: string | null;
  qty: string | null;
  reasons: string[];
};
