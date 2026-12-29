import type { MaintenanceReturnRate } from "./returns";
import type { MaintenanceWorkbookPreview } from "./workbooks";

export type MaintenanceLifecycleStatus = "ongoing" | "ended" | "missing" | string;

export type ProjectReminderSeverity = "info" | "warning" | "critical";

export interface MaintenanceManagerAssignment {
  assignment_id: string;
  project_id: string;
  responsibility_type: "primary_manager";
  user_id: number;
  username: string;
  display_name: string | null;
  account_status: "active" | "inactive";
  source_manager_text: string | null;
  version: number;
  assigned_at: string;
  archived_at: string | null;
}

export interface MaintenanceProjectTask {
  task_id: string;
  project_id: string;
  rule_key: string;
  severity: ProjectReminderSeverity;
  title: string;
  detail: string | null;
  entity_id: string | null;
  task_type: string;
  due_date: string | null;
  due_state: "completed" | "overdue" | "due_today" | "upcoming" | "none";
  is_overdue: boolean;
  status: "open" | "pending" | "completed" | string;
  owner: string | null;
  generated_by: "system";
  close_basis: string;
}

export interface MaintenanceProjectTaskSummary {
  primary: MaintenanceProjectTask | null;
  open_count: number;
  overdue_count: number;
  rows: MaintenanceProjectTask[];
}

export interface MaintenanceContractSummary {
  project_contract_id: string;
  contract_id: string;
  contract_no: string;
  contract_amount: number | null;
  contract_amount_basis: "inc_tax" | null;
  contract_status: string | null;
  status_mapping_state: "mapped" | "unmapped";
  included_in_total: boolean;
  is_effective: boolean;
  amount_status: "available" | "missing" | "restricted" | string;
  received_amount: number | null;
}

export interface MaintenanceOperationsMetrics {
  total_contract_amount: number | null;
  known_contract_amount: number | null;
  contract_amount_basis: "inc_tax" | null;
  contract_amount_complete: boolean | null;
  received_amount: number | null;
  collection_progress_pct: number | null;
  site_requisition_known_cost: number | null;
  site_requisition_known_cost_ex_tax: number | null;
  site_requisition_known_cost_inc_tax: number | null;
  site_requisition_priced_cost_ex_tax?: number | null;
  site_requisition_priced_cost_inc_tax?: number | null;
  sales_estimate_cost_ex_tax?: number | null;
  sales_estimate_cost_inc_tax?: number | null;
  sales_estimate_lines?: number | null;
  cost_progress_includes_sales_estimate?: boolean | null;
  cost_progress_label?: "priced_cost_including_sales_estimate" | "priced_cost_without_sales_estimate" | string | null;
  approved_expense: number | null;
  approved_expense_ex_tax: number | null;
  approved_expense_inc_tax: number | null;
  actual_project_cost_known: number | null;
  actual_project_cost_known_ex_tax: number | null;
  actual_project_cost_known_inc_tax: number | null;
  cost_progress_basis: "inc_tax" | null;
  cost_rate_lower_bound_pct: number | null;
  cost_status: "normal" | "yellow" | "red" | "unknown" | null;
  cost_complete: boolean | null;
  missing_cost_lines: number | null;
}

export interface MaintenanceProjectOperationsSummary {
  project_id: string;
  project_code: string;
  display_name: string;
  project_manager_id: string | null;
  lifecycle_status: MaintenanceLifecycleStatus;
  is_active: boolean;
  version: number;
  manual_source_order_count: number;
  contracts: MaintenanceContractSummary[];
  metrics: MaintenanceOperationsMetrics;
  return_rate?: MaintenanceReturnRate | null;
  reminder_count: number;
  manager_assignment: MaintenanceManagerAssignment | null;
  task_summary: MaintenanceProjectTaskSummary;
  missing_data_labels: string[];
  attachment_status: "missing" | "available" | string;
  manager_tracking?: MaintenanceManagerTracking;
  as_of: string;
}

export interface MaintenanceManagerTracking {
  service_period: {
    service_start: string | null;
    service_end: string | null;
    completeness_state: "complete" | "start_only" | "end_only" | "empty" | string;
  };
  next_collection_milestone: {
    project_contract_id: string;
    contract_no: string | null;
    sequence: number;
    planned_date: string | null;
    planned_amount: number | null;
    overdue_days: number;
    is_overdue: boolean;
  } | null;
  acceptance: {
    deliverable_id: string | null;
    due_date: string | null;
    submission_status: "not_submitted" | "submitted" | string;
    approval_status: "not_reviewed" | "approved" | "rejected" | string;
    configuration_state: "configured" | "pending_business_configuration" | string;
    rejection_reason: string | null;
    attachment_count: number;
    overdue_days: number;
    is_overdue: boolean;
    version: number;
  };
}

export interface MaintenanceProjectOperationsDirectory {
  rows: MaintenanceProjectOperationsSummary[];
  total: number;
  page: number;
  page_size: number;
  as_of: string;
  data_version: string;
  owner_scope: "me" | "all";
  filters?: {
    task_type: string | null;
    task_status: string | null;
    due_from: string | null;
    due_to: string | null;
  };
}

export interface MaintenanceSiteRequisitionRow {
  line_id: string;
  order_no: string;
  order_date: string | null;
  contract_no: string | null;
  pn: string | null;
  description: string | null;
  quantity: number | null;
  unit_cost: number | null;
  cost_amount: number | null;
  unit_cost_ex_tax: number | null;
  unit_cost_inc_tax: number | null;
  cost_amount_ex_tax: number | null;
  cost_amount_inc_tax: number | null;
  cost_source: string | null;
  cost_evidence_kind?: "purchase_evidence" | "sales_estimate" | "manual_confirmed" | "missing" | string | null;
  cost_is_estimate?: boolean | null;
  cost_source_label?: string | null;
  cost_status: "available" | "missing" | "restricted" | "not_counted" | string;
}

export interface MaintenanceApprovedExpenseRow {
  expense_id: string;
  expense_no?: string | null;
  expense_ref?: string | null;
  expense_date: string | null;
  contract_no: string | null;
  applicant?: string | null;
  category?: string | null;
  expense_reason?: string | null;
  amount: number | null;
  amount_ex_tax: number | null;
  amount_inc_tax: number | null;
  approval_status: "approved" | string;
}

export interface MaintenanceCollectionSnapshotRow {
  collection_id: string;
  project_contract_id: string;
  contract_no: string | null;
  report_month: string;
  cumulative_amount: number | null;
  receipt_reference: string | null;
  status: "confirmed" | "unconfirmed" | "void" | string;
  remark: string | null;
  version: number;
}

export interface MaintenanceProjectReminder {
  reminder_id: string;
  type: string;
  severity: ProjectReminderSeverity;
  title: string;
  detail: string | null;
  due_date: string | null;
}

export interface MaintenanceProjectWorkspace {
  project: MaintenanceProjectOperationsSummary;
  collection_snapshots: {
    rows: MaintenanceCollectionSnapshotRow[];
    total: number;
    page: number;
    page_size: number;
  };
  requisitions: {
    rows: MaintenanceSiteRequisitionRow[];
    total: number;
    page: number;
    page_size: number;
  };
  approved_expenses: {
    rows: MaintenanceApprovedExpenseRow[];
    total: number;
    page: number;
    page_size: number;
  };
  reminders: MaintenanceProjectReminder[];
  workbook_preview: MaintenanceWorkbookPreview;
  return_rate?: MaintenanceReturnRate | null;
  as_of: string;
  data_version: string;
}
