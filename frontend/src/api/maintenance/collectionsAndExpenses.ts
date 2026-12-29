import { api } from "../../api";
import { projectBase } from "./projectPath";
import type { MaintenanceCollectionSnapshotRow } from "./projectTypes";

/** v1.36：实收回款（05 快照）页面 CRUD——后端 operations_beta_router。 */
export interface CollectionCreateInput {
  project_contract_id: string;
  report_month: string;
  cumulative_amount: number;
  status: "confirmed" | "unconfirmed";
  receipt_reference?: string | null;
  remark?: string | null;
  reason: string;
}

export interface CollectionPatchInput {
  version: number;
  reason: string;
  report_month?: string;
  cumulative_amount?: number;
  status?: "confirmed" | "unconfirmed" | "void";
  receipt_reference?: string | null;
  remark?: string | null;
}

export const createProjectCollection = (
  projectId: string,
  input: CollectionCreateInput,
) => api.post<MaintenanceCollectionSnapshotRow>(
  `${projectBase(projectId)}/collections`, input,
);

export const patchProjectCollection = (
  collectionId: string,
  input: CollectionPatchInput,
) => api.patch<MaintenanceCollectionSnapshotRow>(
  `/maintenance/projects/stable/collections/${encodeURIComponent(collectionId)}`,
  input,
);

export interface MaintenanceCollectionEvidenceRow {
  evidence_id: string;
  file_id: string;
  md5: string;
  sha256: string;
  original_filename: string;
  mime_type: string;
  size_bytes: number;
  uploaded_by: string;
  uploaded_at: string;
  is_active: boolean;
}

export interface MaintenanceCollectionEvidenceDirectory {
  milestone_id: string;
  rows: MaintenanceCollectionEvidenceRow[];
}

export interface MaintenanceCollectionEvidenceUploadResult {
  evidence_id: string;
  file_id: string;
  milestone_id: string;
  md5: string;
  replayed: boolean;
  object_key?: string;
  sha256?: string;
  size_bytes?: number;
  original_filename?: string;
  mime_type?: string;
  /** 上传凭证即关闭回款提醒：true = 本节点已闭环。 */
  closed?: boolean;
  close_reason?: string | null;
}

export const listMaintenanceCollectionEvidence = (milestoneId: string) =>
  api.get<MaintenanceCollectionEvidenceDirectory>(
    `/maintenance/collection-milestones/${encodeURIComponent(milestoneId)}/evidence`,
  );

export const uploadMaintenanceCollectionEvidence = (
  milestoneId: string,
  file: File,
) => {
  const form = new FormData();
  form.append("file", file);
  return api.post<MaintenanceCollectionEvidenceUploadResult>(
    `/maintenance/collection-milestones/${encodeURIComponent(milestoneId)}/evidence`,
    form,
    { timeout: 120000 },
  );
};

export type MaintenanceExpenseReconcileStatus =
  | "matched"
  | "mismatch"
  | "unresolved"
  | "ledger_only"
  | "bxd_only"
  | "formal_only";

export interface MaintenanceExpenseReconcileRow {
  bxd_no: string;
  status: MaintenanceExpenseReconcileStatus;
  conclusion_basis: string | null;
  /** 氚云 BXD 原值与正式费用事实是否一致（第三源证据，不参与结论）。 */
  bxd_aligned: boolean;
  ledger_amount: number | null;
  bxd_amount: number | null;
  formal_amount: number | null;
  ledger_present: boolean;
  bxd_present: boolean;
  formal_present: boolean;
  ledger_row_count: number;
  bxd_line_count: number;
  formal_row_count: number;
  ledger_project_name: string | null;
}

export interface MaintenanceExpenseReconcileDirectory {
  rows: MaintenanceExpenseReconcileRow[];
  limit: number;
  offset: number;
  matched: number;
  mismatch: number;
  unresolved: number;
  ledger_only: number;
  bxd_only: number;
  formal_only: number;
}

/** 报销对账（仅 admin/boss + data_profit）。 */
export const getMaintenanceExpenseReconcile = (
  params: { limit?: number; offset?: number } = {},
) => api.get<MaintenanceExpenseReconcileDirectory>(
  "/maintenance/reconcile/expenses",
  { params },
);
