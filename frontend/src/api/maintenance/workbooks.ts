import { api } from "../../api";
import { projectBase } from "./projectPath";

export interface MaintenanceWorkbookSheetPreview {
  code: "overview" | "site_requisitions" | "approved_expenses" | "manager_tracking";
  name: string;
  row_count: number;
  ownership: "system" | "append_only";
}

export interface MaintenanceWorkbookPreview {
  protocol_version: string;
  sheets: MaintenanceWorkbookSheetPreview[];
  latest_tracking_month: string | null;
  last_exported_at: string | null;
  data_version: string;
}

export interface MaintenanceWorkbookValidation {
  validation_token: string;
  project_id: string;
  data_version: string;
  filename: string;
  preview: MaintenanceWorkbookPreview;
  changes: Record<string, number>;
  warnings: string[];
  errors: string[];
  can_apply: boolean;
}

export interface MaintenanceWorkbookApplyInput {
  validation_token: string;
  data_version: string;
}

export interface MaintenanceWorkbookApplyResult {
  applied: boolean;
  changed_rows: number;
  data_version: string;
  warnings?: string[];
}

export interface MaintenanceManagerWorkbookBatchStatus {
  batch_id: string;
  status: "valid" | "error" | "applied" | "expired" | string;
  created_at: string;
  expires_at: string;
  applied_at: string | null;
  result: MaintenanceManagerWorkbookApplyResult | null;
  scope_matches_current: boolean;
}

export interface MaintenanceManagerWorkbookStatus {
  report_month: string;
  project_count: number;
  scope_version: string;
  data_version: string;
  latest_batch: MaintenanceManagerWorkbookBatchStatus | null;
  acceptance_configuration: "configured" | "pending_business_configuration" | string;
  attachment_carrier: "controlled_business_file" | "pending_business_configuration" | string;
  approval_role: "admin_only_pending_business_configuration" | "pending_business_configuration" | string;
}

export interface MaintenanceManagerWorkbookIssue {
  code: string;
  message: string;
  sheet: string | null;
  row: number | null;
  column: string | null;
}

export interface MaintenanceManagerWorkbookValidation {
  validation_token: string;
  batch_id: string;
  status: "valid" | "error" | "applied" | "expired" | string;
  report_month: string;
  data_version: string;
  file_sha256: string;
  changes: {
    service_periods: number;
    planned_collection_milestones: number;
    acceptance_due_dates: number;
    total: number;
  };
  items: MaintenanceManagerWorkbookChangePreview[];
  warnings: MaintenanceManagerWorkbookIssue[];
  errors: MaintenanceManagerWorkbookIssue[];
  unchanged: boolean;
  can_apply: boolean;
  already_applied: boolean;
  expires_at: string;
}

export interface MaintenanceManagerWorkbookChangePreview {
  kind: "service_period" | "planned_collection_milestone" | "acceptance_due_date" | string;
  project_id: string;
  project_code: string | null;
  project_name: string | null;
  project_contract_id?: string | null;
  contract_no: string | null;
  sequence: number | null;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
}

export interface MaintenanceManagerWorkbookApplyResult {
  applied: boolean;
  replayed: boolean;
  batch_id: string;
  changed_rows: number;
  project_count: number;
  warnings: number;
  report_month: string;
}

export const downloadMaintenanceProjectWorkbook = (projectId: string) =>
  api.get<Blob>(`${projectBase(projectId)}/workbook`, { responseType: "blob" });

export const downloadMaintenanceWorkbookValidationErrors = (validationToken: string) =>
  api.get<Blob>(
    `/maintenance/workbook-validations/${encodeURIComponent(validationToken)}/errors.xlsx`,
    { responseType: "blob" },
  );

export const validateMaintenanceProjectWorkbook = (projectId: string, file: File) => {
  const form = new FormData();
  form.append("file", file);
  return api.post<MaintenanceWorkbookValidation>(
    `${projectBase(projectId)}/workbook/validate`,
    form,
    { timeout: 120000 },
  );
};

export const applyMaintenanceProjectWorkbook = (
  projectId: string,
  input: MaintenanceWorkbookApplyInput,
) => api.post<MaintenanceWorkbookApplyResult>(
  `${projectBase(projectId)}/workbook/apply`,
  input,
);

export const getMaintenanceManagerWorkbookStatus = (reportMonth: string) =>
  api.get<MaintenanceManagerWorkbookStatus>(
    "/maintenance/project-manager/workbooks/v3/status",
    { params: { report_month: reportMonth } },
  );

export const downloadMaintenanceManagerWorkbook = (reportMonth: string) =>
  api.get<Blob>("/maintenance/project-manager/workbooks/v3", {
    params: { report_month: reportMonth },
    responseType: "blob",
  });

export const validateMaintenanceManagerWorkbook = (
  reportMonth: string,
  file: File,
) => {
  const form = new FormData();
  form.append("file", file);
  return api.post<MaintenanceManagerWorkbookValidation>(
    "/maintenance/project-manager/workbooks/v3/validate",
    form,
    { params: { report_month: reportMonth }, timeout: 120000 },
  );
};

export const applyMaintenanceManagerWorkbook = (
  input: { validation_token: string; data_version: string },
) => api.post<MaintenanceManagerWorkbookApplyResult>(
  "/maintenance/project-manager/workbooks/v3/apply",
  input,
);

/** 项目工作簿 v3 导出（要求同时具备 data_profit 与 data_purchase_cost）。 */
export const downloadMaintenanceProjectWorkbookV3 = (projectId: string) =>
  api.get<Blob>(`${projectBase(projectId)}/workbook-v3.xlsx`, { responseType: "blob" });
