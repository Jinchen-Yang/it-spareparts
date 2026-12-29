import { api } from "../../api";
import type { MaintenanceCategoryFilterInput } from "./categories";
import { categoryFilterParams } from "./categories";
import type { MaintenanceReturnCategory, MaintenanceReturnObligation } from "./returns";
import type {
  SiteIssueCandidateDirectory,
  SiteIssueWorkflowStatus,
  SiteIssueDirectory,
  SiteIssueDraftInput,
  SiteIssueDocument,
  SiteIssuePatchInput,
  SiteIssueCommandInput,
  SiteIssuePreview,
  ManualSiteIssueBaseInput,
  ManualSiteIssuePreview,
  ManualSiteIssueCreateInput,
  ManualSiteIssuePatchInput,
} from "./siteIssueTypes";

export const searchSiteIssueCandidates = (
  projectId: string,
  input: { q?: string; page?: number; page_size?: number } = {},
) => api.post<SiteIssueCandidateDirectory>(
  `/maintenance/site-issues/projects/${encodeURIComponent(projectId)}/candidates/search`,
  {
    ...(input.q?.trim() ? { q: input.q.trim() } : {}),
    page: input.page ?? 1,
    page_size: input.page_size ?? 50,
  },
);

export interface SiteIssueDemandCandidate {
  source_order_id: string;
  order_no: string;
  order_date: string | null;
  receiver_address: string | null;
  receiver: string | null;
  receiver_phone: string | null;
  contact_info_state: string;
}

export interface SiteIssueDemandCandidateResult {
  rows: SiteIssueDemandCandidate[];
  total: number;
  page: number;
  page_size: number;
}

/** 人工登记领用表单的关联维保需求单候选：收货地址建议预填的数据来源。 */
export const getSiteIssueDemandCandidates = (
  projectId: string,
  input: { partId?: number; q?: string; page?: number; pageSize?: number } = {},
) => api.get<SiteIssueDemandCandidateResult>(
  `/maintenance/site-issues/projects/${encodeURIComponent(projectId)}/demand-candidates`,
  {
    params: {
      page: input.page ?? 1,
      page_size: input.pageSize ?? 50,
      ...(input.partId ? { part_id: input.partId } : {}),
      ...(input.q?.trim() ? { q: input.q.trim() } : {}),
    },
  },
);

export const listSiteIssueReturnCategories = () => api.get<{
  categories: MaintenanceReturnCategory[];
}>("/maintenance/site-issues/return-categories");

export const resolveSiteIssueReturnCategory = (
  obligationId: string,
  input: { project_id: string; version: number; category_id: number; idempotency_key: string; reason: string },
) => api.post<MaintenanceReturnObligation>(
  `/maintenance/site-issues/return-obligations/${encodeURIComponent(obligationId)}/resolve-category`,
  input,
);

export const searchSiteIssues = (
  input: {
    project_id: string;
    issue_id?: string;
    issue_line_id?: string;
    q?: string;
    workflow_statuses?: SiteIssueWorkflowStatus[];
    page?: number;
    page_size?: number;
  } & MaintenanceCategoryFilterInput,
) => api.post<SiteIssueDirectory>("/maintenance/site-issues/search", {
  project_id: input.project_id,
  ...(input.issue_id ? { issue_id: input.issue_id } : {}),
  ...(input.issue_line_id ? { issue_line_id: input.issue_line_id } : {}),
  ...categoryFilterParams(input),
  ...(input.q?.trim() ? { q: input.q.trim() } : {}),
  workflow_statuses: input.workflow_statuses
    ?? ["draft", "confirmed", "corrected", "void"],
  page: input.page ?? 1,
  page_size: input.page_size ?? 20,
});

export const createSiteIssueDraft = (
  projectId: string,
  input: SiteIssueDraftInput,
) => api.post<SiteIssueDocument>(
  `/maintenance/site-issues/projects/${encodeURIComponent(projectId)}`,
  input,
);

const siteIssueBase = (issueId: string) =>
  `/maintenance/site-issues/${encodeURIComponent(issueId)}`;

export interface SiteIssueLineCorrectionInput {
  expected_issue_version: number;
  expected_line_version: number;
  /** 未提供字段保留原值，显式 null 恢复按规则判断。 */
  changes: {
    no_return?: boolean | null;
    quantity?: string;
    serial_number?: string;
    remark?: string;
    demand_order_no?: string;
    demand_order_id?: string;
    pn?: string;
    part_id?: number;
  };
  reason: string;
  idempotency_key: string;
}

export interface SiteIssueLineCorrectionReceipt {
  issue_id: string;
  issue_line_id: string;
  issue_version: number;
  line_version: number;
  no_return: boolean | null;
  changed: boolean;
  idempotent_replay: boolean;
  workbook_revision: number;
}

/** 局部行更正：未提交的行和字段保持原值，不使用整单 lines 替换接口。 */
export const reviewSiteIssueDelivery = (
  issueId: string,
  lineId: string,
  input: {
    project_id: string;
    expected_issue_version: number;
    expected_line_version: number;
    idempotency_key: string;
    reason: string;
  } & (
    | { action: "link"; demand_order_id: string; demand_order_no: string }
    | { action: "restore" }
    | { action: "project_category"; category_id: number }
    | { action: "sync_quantity"; expected_obligation_version: number }
  ),
) => api.post<SiteIssueLineCorrectionReceipt>(
  `${siteIssueBase(issueId)}/lines/${encodeURIComponent(lineId)}/delivery-review`, input,
);

export const correctSiteIssueLine = (
  issueId: string,
  issueLineId: string,
  input: SiteIssueLineCorrectionInput,
) => api.patch<SiteIssueLineCorrectionReceipt>(
  `${siteIssueBase(issueId)}/lines/${encodeURIComponent(issueLineId)}`,
  input,
);

export interface SiteIssueHeaderCorrectionInput {
  expected_issue_version: number;
  changes: {
    issue_no?: string;
    issue_date?: string;
    receiver?: string;
    issued_by?: string;
    site_location?: string;
  };
  reason: string;
  idempotency_key: string;
}

export interface SiteIssueHeaderCorrectionReceipt {
  issue_id: string;
  issue_version: number;
  line_versions: Record<string, number>;
  changed: boolean;
  idempotent_replay: boolean;
  workbook_revision: number;
  affected_line_count: number;
  scope: "whole_issue";
  message: string;
}

/** 单头独立命令：地址影响整单；日期、内部单号修改按既有规则重算全单成本。 */
export const correctSiteIssueHeader = (
  issueId: string,
  input: SiteIssueHeaderCorrectionInput,
) => api.patch<SiteIssueHeaderCorrectionReceipt>(`${siteIssueBase(issueId)}/header`, input);

export const patchSiteIssue = (
  issueId: string,
  input: SiteIssuePatchInput,
) => api.patch<SiteIssueDocument>(siteIssueBase(issueId), input);

export const previewSiteIssue = (
  issueId: string,
  input: Pick<SiteIssueCommandInput, "project_id" | "version">,
) => api.post<SiteIssuePreview>(`${siteIssueBase(issueId)}/preview`, input);

export const confirmSiteIssue = (
  issueId: string,
  input: SiteIssueCommandInput,
) => api.post<SiteIssueDocument>(`${siteIssueBase(issueId)}/confirm`, input);

export const voidSiteIssue = (
  issueId: string,
  input: SiteIssueCommandInput,
) => api.post<SiteIssueDocument>(`${siteIssueBase(issueId)}/void`, input);

/** 页面人工登记领用（page_manual）：不依赖仓库发货候选，录入即确认。 */
export const previewManualSiteIssue = (
  projectId: string,
  input: Omit<ManualSiteIssueBaseInput, "idempotency_key" | "reason">,
) => api.post<ManualSiteIssuePreview>(
  `/maintenance/site-issues/manual/preview?project_id=${encodeURIComponent(projectId)}`,
  input,
);

export const createManualSiteIssue = (
  projectId: string,
  input: ManualSiteIssueCreateInput,
) => api.post<SiteIssueDocument>(
  `/maintenance/site-issues/projects/${encodeURIComponent(projectId)}/manual`,
  input,
);

export const patchManualSiteIssue = (
  issueId: string,
  input: ManualSiteIssuePatchInput,
) => api.patch<SiteIssueDocument>(
  `/maintenance/site-issues/manual/${encodeURIComponent(issueId)}`,
  input,
);
