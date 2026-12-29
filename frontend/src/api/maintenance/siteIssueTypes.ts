export type SiteIssueWorkflowStatus = "draft" | "confirmed" | "corrected" | "void";

export interface SiteIssueAdapterState {
  key: string;
  state?: "unavailable" | "synthetic_ready" | string;
  production_ready: boolean;
  detail?: string;
}

export interface SiteIssueCandidate {
  delivery_line_id: string;
  source_order_id: string;
  source_line_id: string;
  delivery_no: string;
  delivery_date: string;
  part_id: number;
  pn: string;
  serial_number: string | null;
  delivered_quantity: string;
  confirmed_quantity: string;
  available_quantity: string;
  mapping_state: string;
  mapping_version: string;
}

export interface SiteIssueCandidateDirectory {
  adapter: SiteIssueAdapterState;
  rows: SiteIssueCandidate[];
  total: number;
  page: number;
  page_size: number;
}

export interface SiteIssueDemandComparison {
  status: "matched" | "not_actual" | "missing_order_reference" | "ambiguous_order_reference"
    | "demand_not_found" | "conflicting_reference" | "order_voided" | "line_voided" | "part_not_found"
    | "demand_not_effective" | "invalid_demand_quantity" | "group_has_unresolved_issues";
  match_basis: "wbdd_line" | "order_and_part" | null;
  demand_order_no: string | null;
  demand_quantity: string | null;
  issued_quantity: string | null;
  difference: string | null;
}

export interface SiteIssueLine {
  issue_line_id: string;
  line_no: number;
  part_id: number;
  pn: string;
  quantity: string;
  delivery_line_id: string | null;
  source_order_id: string | null;
  source_line_id: string | null;
  serial_number: string | null;
  description?: string | null;
  description_source?: "current_master_data";
  brand?: string | null;
  category_major?: string | null;
  category_minor?: string | null;
  unit?: string | null;
  remark?: string | null;
  demand_order_no?: string | null;
  demand_comparison?: SiteIssueDemandComparison;
  demand_link_pending?: boolean;
  pending_obligation?: { obligation_id: string; version: number };
  needs_obligation_projection?: boolean;
  warehouse_demand_order_id?: string | null;
  obligation_mismatch?: { source_quantity: string; version: number };
  return_requirement?: {
    requirement_status: "required" | "exempt" | "pending_category";
    required_quantity: string;
    exempt_quantity: string;
    pending_quantity: string;
    basis: Record<string, unknown>;
  };
  /** 行级返还规则：true=免返，false=明确应返，null=按现行规则判断。 */
  no_return: boolean | null;
  cost_source: string | null;
  cost_source_label: string | null;
  cost_is_estimate: boolean;
  cost_amount_ex_tax: string | null;
  cost_amount_inc_tax: string | null;
  available_quantity?: string;
  requested_quantity?: string;
  cost_gap?: boolean;
  version: number;
}

export interface SiteIssueDocument {
  issue_id: string;
  project_id: string;
  issue_no: string;
  /** 展示号（LY-YYYYMMDD-NNNN）：LY-AUTO 自动单给可读号，其余等于 issue_no。 */
  display_no?: string | null;
  issue_date: string;
  workflow_status: SiteIssueWorkflowStatus;
  /** 单据来源：如 direct_api / workbook / page_manual。 */
  source?: string;
  receiver: string;
  issued_by: string;
  /** 实际领用地址；历史工作簿可能未填写。 */
  site_location: string | null;
  version: number;
  /** 整单作废时间（ISO）；面板作废后的单靠它给出「已作废」摘要行。 */
  voided_at?: string | null;
  /** 只含活行：整单作废后为空数组（明细已软作废）。 */
  lines: SiteIssueLine[];
  /** 品类筛选只回命中行；整单作废仍影响本单全部有效明细。 */
  total_line_count?: number;
  inventory_effect?: "none";
  idempotent_replay?: boolean;
  return_obligation_event?: {
    event_id: string;
    event_type: string;
    issue_version: number;
  } | null;
}

export interface SiteIssuePreview extends SiteIssueDocument {
  can_confirm: boolean;
  blockers: string[];
  inventory_effect: "none";
}

export interface SiteIssueDirectory {
  project_id: string;
  rows: SiteIssueDocument[];
  total: number;
  page: number;
  page_size: number;
  adapter: SiteIssueAdapterState;
}

export interface SiteIssueLineInput {
  delivery_line_id: string;
  quantity: number;
}

export interface SiteIssueDraftInput {
  idempotency_key: string;
  issue_date: string;
  receiver: string;
  issued_by: string;
  site_location: string;
  lines: SiteIssueLineInput[];
  reason: string;
}

export interface SiteIssuePatchInput {
  project_id: string;
  version: number;
  idempotency_key: string;
  issue_date?: string;
  receiver?: string;
  issued_by?: string;
  site_location?: string;
  lines?: SiteIssueLineInput[];
  reason: string;
}

export interface SiteIssueCommandInput {
  project_id: string;
  version: number;
  idempotency_key: string;
  reason: string;
}

/** 页面人工登记领用行：PN 身份用 part_id（PartPicker），不传展示文本。 */
export interface ManualSiteIssueLineInput {
  /** 更正时显式保留原行身份；新增行不传。 */
  issue_line_id?: string;
  part_id: number;
  quantity: number;
  serial_number?: string | null;
  no_return?: boolean | null;
  demand_order_no?: string | null;
  demand_order_id?: string;
  remark?: string | null;
}

export interface ManualSiteIssueBaseInput {
  idempotency_key: string;
  issue_date: string;
  receiver: string;
  issued_by: string;
  site_location: string;
  lines: ManualSiteIssueLineInput[];
  reason: string;
}

export interface ManualSiteIssueCreateInput extends ManualSiteIssueBaseInput {
  issue_no?: string | null;
}

/** 预览返回：每行带成本证据（缺价时金额为 null，绝不编造）。 */
export interface ManualSiteIssuePreviewLine {
  source_order_id?: string | null;
  part_id: number;
  pn: string;
  quantity: string;
  serial_number: string | null;
  no_return: boolean | null;
  demand_order_no: string | null;
  remark: string | null;
  cost_source: string | null;
  cost_source_label: string | null;
  cost_is_estimate: boolean;
  unit_cost_ex_tax: string | null;
  cost_amount_ex_tax: string | null;
  cost_amount_inc_tax: string | null;
  cost_gap: boolean;
}

export interface ManualSiteIssuePreview {
  project_id: string;
  issue_date: string;
  receiver: string;
  issued_by: string;
  site_location: string;
  lines: ManualSiteIssuePreviewLine[];
  inventory_effect: "none";
  total_cost_ex_tax: string | null;
  total_cost_inc_tax: string | null;
}

export interface ManualSiteIssuePatchInput {
  project_id: string;
  version: number;
  idempotency_key: string;
  issue_date?: string;
  issue_no?: string | null;
  receiver?: string;
  issued_by?: string;
  site_location?: string;
  lines?: ManualSiteIssueLineInput[];
  reason: string;
}
