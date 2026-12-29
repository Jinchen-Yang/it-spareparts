// 维保业务 API 的兼容入口。领域模块只依赖具体文件，避免从本入口回引。
export type {
  MaintenanceLifecycleStatus,
  ProjectReminderSeverity,
  MaintenanceManagerAssignment,
  MaintenanceProjectTask,
  MaintenanceProjectTaskSummary,
  MaintenanceContractSummary,
  MaintenanceOperationsMetrics,
  MaintenanceProjectOperationsSummary,
  MaintenanceManagerTracking,
  MaintenanceProjectOperationsDirectory,
  MaintenanceSiteRequisitionRow,
  MaintenanceApprovedExpenseRow,
  MaintenanceCollectionSnapshotRow,
  MaintenanceProjectReminder,
  MaintenanceProjectWorkspace,
} from "./maintenance/projectTypes";

export type {
  SiteIssueWorkflowStatus,
  SiteIssueAdapterState,
  SiteIssueCandidate,
  SiteIssueCandidateDirectory,
  SiteIssueDemandComparison,
  SiteIssueLine,
  SiteIssueDocument,
  SiteIssuePreview,
  SiteIssueDirectory,
  SiteIssueLineInput,
  SiteIssueDraftInput,
  SiteIssuePatchInput,
  SiteIssueCommandInput,
  ManualSiteIssueLineInput,
  ManualSiteIssueBaseInput,
  ManualSiteIssueCreateInput,
  ManualSiteIssuePreviewLine,
  ManualSiteIssuePreview,
  ManualSiteIssuePatchInput,
} from "./maintenance/siteIssueTypes";

export type {
  MaintenanceReturnRateStatus,
  MaintenanceReturnRate,
  MaintenanceReturnObligationClassification,
  MaintenanceReturnObligation,
  MaintenanceReturnObligationDirectory,
  MaintenanceReturnCategory,
  MaintenanceBadReturnStatus,
  MaintenanceBadReturnLine,
  MaintenanceBadReturn,
  MaintenanceBadReturnDirectory,
  MaintenanceBadReturnCommandInput,
  MaintenanceReturnObligationSearchInput,
} from "./maintenance/returns";
export {
  searchMaintenanceReturnObligations,
  searchMaintenanceBadReturns,
  createMaintenanceBadReturnDraft,
  submitMaintenanceBadReturn,
  markMaintenanceBadReturnInTransit,
  confirmMaintenanceBadReturnWarehouse,
  voidMaintenanceBadReturn,
  listMaintenanceReturnCategories,
  resolveMaintenanceReturnObligationCategory,
  getMaintenanceProjectReturnRate,
} from "./maintenance/returns";

export type {
  MaintenanceWorkbookSheetPreview,
  MaintenanceWorkbookPreview,
  MaintenanceWorkbookValidation,
  MaintenanceWorkbookApplyInput,
  MaintenanceWorkbookApplyResult,
  MaintenanceManagerWorkbookBatchStatus,
  MaintenanceManagerWorkbookStatus,
  MaintenanceManagerWorkbookIssue,
  MaintenanceManagerWorkbookValidation,
  MaintenanceManagerWorkbookChangePreview,
  MaintenanceManagerWorkbookApplyResult,
} from "./maintenance/workbooks";
export {
  downloadMaintenanceProjectWorkbook,
  downloadMaintenanceWorkbookValidationErrors,
  validateMaintenanceProjectWorkbook,
  applyMaintenanceProjectWorkbook,
  getMaintenanceManagerWorkbookStatus,
  downloadMaintenanceManagerWorkbook,
  validateMaintenanceManagerWorkbook,
  applyMaintenanceManagerWorkbook,
  downloadMaintenanceProjectWorkbookV3,
} from "./maintenance/workbooks";

export type {
  MaintenanceAcceptanceAttachment,
  MaintenanceAcceptanceDeliverable,
  MaintenanceAcceptanceSearchRow,
  MaintenanceAcceptanceDirectory,
  MaintenanceAcceptanceMutationResult,
  MaintenanceAcceptanceChecklistItem,
  MaintenanceAcceptanceChecklistCurrent,
  MaintenanceAcceptanceChecklist,
  MaintenanceAcceptanceChecklistPreview,
} from "./maintenance/acceptance";
export {
  searchMaintenanceAcceptance,
  getMaintenanceAcceptance,
  uploadMaintenanceAcceptanceAttachment,
  deleteMaintenanceAcceptanceAttachment,
  submitMaintenanceAcceptance,
  downloadMaintenanceAcceptanceAttachment,
  getMaintenanceAcceptanceChecklist,
  downloadAcceptanceChecklistTemplate,
  previewMaintenanceAcceptanceChecklist,
  applyMaintenanceAcceptanceChecklist,
} from "./maintenance/acceptance";

export type {
  MaintenanceCostReference,
  MaintenanceCostGap,
  MaintenanceCostGapDirectory,
  MaintenanceCostGapUpdate,
  MaintenanceCostGapUpdateResult,
  MaintenanceCostGapRecomputeInput,
  MaintenanceCostGapRecomputeResult,
} from "./maintenance/costGaps";
export {
  listMaintenanceCostGaps,
  recomputeMaintenanceCostGaps,
  updateMaintenanceCostGap,
} from "./maintenance/costGaps";

export type {
  MaintenanceOperationsListParams,
  MaintenanceManagerAccount,
  MaintenanceManagerAccountDirectory,
  MaintenanceManagerAssignmentInput,
  MaintenanceWorkspaceParams,
} from "./maintenance/projects";
export {
  listMaintenanceProjectOperations,
  searchMaintenanceManagerAccounts,
  assignMaintenanceProjectManager,
  archiveMaintenanceProjectManager,
  getMaintenanceProjectWorkspace,
} from "./maintenance/projects";

export type {
  CollectionCreateInput,
  CollectionPatchInput,
  MaintenanceCollectionEvidenceRow,
  MaintenanceCollectionEvidenceDirectory,
  MaintenanceCollectionEvidenceUploadResult,
  MaintenanceExpenseReconcileStatus,
  MaintenanceExpenseReconcileRow,
  MaintenanceExpenseReconcileDirectory,
} from "./maintenance/collectionsAndExpenses";
export {
  createProjectCollection,
  patchProjectCollection,
  listMaintenanceCollectionEvidence,
  uploadMaintenanceCollectionEvidence,
  getMaintenanceExpenseReconcile,
} from "./maintenance/collectionsAndExpenses";

export type {
  SiteIssueDemandCandidate,
  SiteIssueDemandCandidateResult,
  SiteIssueLineCorrectionInput,
  SiteIssueLineCorrectionReceipt,
  SiteIssueHeaderCorrectionInput,
  SiteIssueHeaderCorrectionReceipt,
} from "./maintenance/siteIssues";
export {
  searchSiteIssueCandidates,
  getSiteIssueDemandCandidates,
  listSiteIssueReturnCategories,
  resolveSiteIssueReturnCategory,
  searchSiteIssues,
  createSiteIssueDraft,
  reviewSiteIssueDelivery,
  correctSiteIssueLine,
  correctSiteIssueHeader,
  patchSiteIssue,
  previewSiteIssue,
  confirmSiteIssue,
  voidSiteIssue,
  previewManualSiteIssue,
  createManualSiteIssue,
  patchManualSiteIssue,
} from "./maintenance/siteIssues";

export type { MaintenanceCategoryFilterInput, MaintenancePartCategory } from "./maintenance/categories";
export { listMaintenancePartCategories } from "./maintenance/categories";

export type {
  MaintenanceFrontStockRow,
  MaintenanceFrontStockCompleteness,
  MaintenanceFrontStockSummary,
  MaintenanceRecoveryGoodReturnedRow,
  MaintenanceRecoveryBadReturnedRow,
  MaintenanceRecoverySummary,
  MaintenanceSalvageRow,
  MaintenanceSalvageDirectory,
} from "./maintenance/recovery";
export {
  getMaintenanceProjectFrontStock,
  getMaintenanceProjectRecoverySummary,
  listMaintenanceSalvages,
} from "./maintenance/recovery";

export type {
  ReceiptReturnType,
  ReturnReceipt,
  ReturnReceiptDemandTotal,
  ReturnReceiptSummary,
  ReturnReceiptSearchResult,
  ReturnReceiptCreateInput,
  ReturnReceiptUpdateInput,
  ReturnReceiptAuditEntry,
  ReturnReceiptDemandCandidate,
} from "./maintenance/returnReceipts";
export {
  getReturnReceiptDemands,
  getReturnReceiptSummary,
  searchReturnReceipts,
  createReturnReceipt,
  updateReturnReceipt,
  voidReturnReceipt,
  getReturnReceiptAudit,
} from "./maintenance/returnReceipts";

export type {
  MovementEntity,
  MaintenanceMovementQuery,
  MaintenanceMovement,
  MaintenanceMovementResult,
} from "./maintenance/movements";
export { searchMaintenanceMovements, exportMaintenanceMovements } from "./maintenance/movements";
