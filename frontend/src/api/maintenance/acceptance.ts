import { api } from "../../api";
import { projectBase } from "./projectPath";

export interface MaintenanceAcceptanceAttachment {
  file_id: string;
  original_filename: string;
  mime_type: string;
  size_bytes: number;
  sha256: string;
  uploaded_by: string;
  uploaded_by_name: string;
  uploaded_at: string;
}

export interface MaintenanceAcceptanceDeliverable {
  deliverable_id: string | null;
  project_id: string;
  deliverable_type: "acceptance_report";
  due_date: string | null;
  submission_status: "not_submitted" | "submitted" | string;
  submitted_at: string | null;
  submitted_by: string | null;
  approval_status: "not_reviewed" | "approved" | "rejected" | string;
  approved_at: string | null;
  approved_by: string | null;
  rejection_reason: string | null;
  configuration_state: "configured" | "pending_business_configuration" | string;
  version: number;
  review_policy: "admin_only_pending_business_role_configuration" | string;
  attachments: MaintenanceAcceptanceAttachment[];
}

export interface MaintenanceAcceptanceSearchRow {
  project_id: string;
  project_code: string;
  display_name: string;
  acceptance: MaintenanceAcceptanceDeliverable;
}

export interface MaintenanceAcceptanceDirectory {
  rows: MaintenanceAcceptanceSearchRow[];
  total: number;
  page: number;
  page_size: number;
}

export interface MaintenanceAcceptanceMutationResult {
  replayed: boolean;
  project_id: string;
  deliverable_id: string;
  version: number;
  submission_status?: string;
  approval_status?: string;
  rejection_reason?: string | null;
  file_id?: string;
}

export const searchMaintenanceAcceptance = (
  input: {
    q?: string;
    submission_status?: "not_submitted" | "submitted" | "not_configured";
    approval_status?: "not_reviewed" | "approved" | "rejected";
    page?: number;
    page_size?: number;
  } = {},
) => api.post<MaintenanceAcceptanceDirectory>(
  "/maintenance/acceptance-deliverables/search",
  {
    q: input.q?.trim() || "",
    submission_status: input.submission_status,
    approval_status: input.approval_status,
    page: input.page ?? 1,
    page_size: input.page_size ?? 24,
  },
);

export const getMaintenanceAcceptance = (projectId: string) =>
  api.get<MaintenanceAcceptanceDeliverable>(`${projectBase(projectId)}/acceptance`);

export const uploadMaintenanceAcceptanceAttachment = (
  projectId: string,
  input: { file: File; idempotencyKey?: string },
) => {
  // 2026-08-25 客户口径：一个上传口——只传文件本身（无版本握手）。
  const form = new FormData();
  form.append("file", input.file);
  return api.post<MaintenanceAcceptanceMutationResult>(
    `${projectBase(projectId)}/acceptance/attachments`,
    form,
    {
      headers: input.idempotencyKey
        ? { "Idempotency-Key": input.idempotencyKey }
        : undefined,
      timeout: 120000,
    },
  );
};

export const deleteMaintenanceAcceptanceAttachment = (
  projectId: string,
  fileId: string,
) => api.delete<{ file_id: string; archived: boolean }>(
  `${projectBase(projectId)}/acceptance/attachments/${encodeURIComponent(fileId)}`,
);

export const submitMaintenanceAcceptance = (
  projectId: string,
  input: { expected_version: number; idempotencyKey: string },
) => api.post<MaintenanceAcceptanceMutationResult>(
  `${projectBase(projectId)}/acceptance/submit`,
  { expected_version: input.expected_version },
  { headers: { "Idempotency-Key": input.idempotencyKey } },
);

export const downloadMaintenanceAcceptanceAttachment = (fileId: string) =>
  api.get<Blob>(`/maintenance/acceptance-files/${encodeURIComponent(fileId)}`, {
    responseType: "blob",
  });

// ---- 验收需求清单（2026-08-21 客户反馈：验收需求/是否完成 两列 Excel 导入） ----

export interface MaintenanceAcceptanceChecklistItem {
  item_id: string;
  row_no: number;
  requirement: string;
  done: boolean | null;
}

export interface MaintenanceAcceptanceChecklistCurrent {
  batch_id: string;
  filename: string;
  uploaded_by: string;
  applied_by: string;
  applied_at: string | null;
  item_rows: number;
  done_rows: number;
  todo_rows: number;
  items: MaintenanceAcceptanceChecklistItem[];
}

export interface MaintenanceAcceptanceChecklist {
  current: MaintenanceAcceptanceChecklistCurrent | null;
  history: {
    batch_id: string;
    filename: string;
    applied_by: string;
    applied_at: string | null;
    item_rows: number;
  }[];
}

export interface MaintenanceAcceptanceChecklistPreview {
  batch_id: string;
  file_hash: string;
  item_rows: number;
  issue_rows: number;
  done_rows: number;
  todo_rows: number;
  issues: string[];
  will_replace_rows: number;
}

export const getMaintenanceAcceptanceChecklist = (projectId: string) =>
  api.get<MaintenanceAcceptanceChecklist>(
    `${projectBase(projectId)}/acceptance/checklist`);

export const downloadAcceptanceChecklistTemplate = (projectId: string) =>
  api.get<Blob>(
    `${projectBase(projectId)}/acceptance/checklist/template`,
    { responseType: "blob" },
  );

export const previewMaintenanceAcceptanceChecklist = (
  projectId: string,
  input: { file: File; idempotencyKey: string },
) => {
  const form = new FormData();
  form.append("file", input.file);
  return api.post<MaintenanceAcceptanceChecklistPreview>(
    `${projectBase(projectId)}/acceptance/checklist/preview`,
    form,
    { headers: { "Idempotency-Key": input.idempotencyKey }, timeout: 120000 },
  );
};

export const applyMaintenanceAcceptanceChecklist = (batchId: string) =>
  api.post<{ batch_id: string; item_rows: number; done_rows: number;
             todo_rows: number; replaced_batch_id: string | null }>(
    `/maintenance/acceptance-checklist/${encodeURIComponent(batchId)}/apply`);
