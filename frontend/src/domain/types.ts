/**
 * 领域类型：与 docs/02-电商系统结构草案.md §2 的实体草案一一对应。
 * 原型期由 src/mock 生产数据；后端就绪后这些类型就是 API 响应契约。
 * 注意：不用 enum（便于 node --experimental-strip-types 直接跑 api 契约脚本）。
 */

export type DossierStatus = "enrich" | "ready" | "claimed" | "sold" | "closed" | "void";
export const DOSSIER_STATUS_LABEL: Record<DossierStatus, string> = {
  enrich: "待补全",
  ready: "可领",
  claimed: "已领",
  sold: "已售出",
  closed: "已终止",
  void: "已作废",
};
export const DOSSIER_STATUS_COLOR: Record<DossierStatus, string> = {
  enrich: "default",
  ready: "processing",
  claimed: "warning",
  sold: "success",
  closed: "error",
  void: "default",
};

export type TerminalReason = "returned_to_source" | "lost" | "merged" | "split";
export const TERMINAL_REASON_LABEL: Record<TerminalReason, string> = {
  returned_to_source: "退回来源",
  lost: "遗失",
  merged: "并入其他档案",
  split: "已拆分",
};

export type ProvenanceKind =
  | "site_return_bad"
  | "site_return_problem"
  | "exchange_return"
  | "sales_return"
  | "purchase_inbound_bad";
export const PROVENANCE_LABEL: Record<ProvenanceKind, string> = {
  site_return_bad: "坏件（现场返件坏品）",
  site_return_problem: "有问题的货",
  exchange_return: "换货退回",
  sales_return: "销售退货",
  purchase_inbound_bad: "采购入库坏品",
};

export type IdentityKind = "sn" | "self_code" | "internal";
export const IDENTITY_LABEL: Record<IdentityKind, string> = { sn: "SN", self_code: "自贴码", internal: "内部件号" };

export type OwnershipStatus = "company" | "customer" | "unknown";

export type ConditionGrade = "全新未拆" | "99新" | "95新" | "9成新" | "8成新" | "功能件" | "故障件";
export const CONDITION_GRADES: ConditionGrade[] = ["全新未拆", "99新", "95新", "9成新", "8成新", "功能件", "故障件"];

export type FileKind =
  | "photo_main"
  | "photo_detail"
  | "photo_label"
  | "photo_defect"
  | "photo_test"
  | "video"
  | "report_pdf"
  | "description_pdf"
  | "poster"
  | "report_bundle"
  | "kit_bundle";
export const FILE_KIND_LABEL: Record<FileKind, string> = {
  photo_main: "主图",
  photo_detail: "细节图",
  photo_label: "标签特写",
  photo_defect: "瑕疵图",
  photo_test: "检测截图",
  video: "视频",
  report_pdf: "检测报告 PDF",
  description_pdf: "描述 PDF",
  poster: "海报",
  report_bundle: "报告合并 PDF",
  kit_bundle: "准备包 zip",
};

export interface Attachment {
  fileId: string;
  kind: FileKind;
  fileName: string;
  /** 原型期没有真实图片，用色块代替缩略图 */
  swatch: string;
  sizeKb: number;
  uploadedBy: string;
  uploadedAt: string;
}

export interface Defect {
  code: string;
  desc: string;
  photoFileId?: string;
}

export interface InspectionRecord {
  conclusion: string;
  conditionGrade: ConditionGrade;
  defects: Defect[];
  reportFileIds: string[];
  recordedBy: string;
  recordedAt: string;
  notes?: string;
}

export interface PartIdentity {
  partId: number;
  pnStd: string;
  description: string;
  brand: string;
  categoryMajor: string;
  categoryMinor: string;
  specs: Record<string, string>;
  resolveReason: "exact" | "trgm" | "manual";
  asOf: string;
}

export type PriceBasis = "inc_tax" | "ex_tax" | "mixed";
export type PriceVisibility = "value" | "restricted" | "missing" | "unset" | "not_in_pool";

export interface PriceRefMetric {
  metric: string;
  label: string;
  value: number | null;
  basis: PriceBasis;
  windowDays?: number;
  sampleCount?: number;
  scope?: string;
  visibility: PriceVisibility;
  endpoint: string;
}

export interface PriceLine {
  orderDate: string;
  qty: number;
  priceInc: number;
  priceEx: number;
  sourceType?: string;
  customerOrSupplier?: string;
}

export interface PriceRefSnapshot {
  refId: string;
  partId: number;
  fetchedAt: string;
  dataFreshnessSales: string | null;
  dataFreshnessPurchase: string | null;
  metrics: PriceRefMetric[];
  salesLines: PriceLine[];
  purchaseLines: PriceLine[];
}

export interface WebSource {
  url: string;
  usedFor: "spec" | "name" | "compat" | "wording" | "price_candidate";
  excerpt: string;
}

export interface CopyVersion {
  copyId: string;
  version: number;
  title: string;
  description: string;
  keywords: string[];
  categoryPath: string;
  generatedBy: "template" | "llm" | "manual";
  llmModel?: string;
  webSources: WebSource[];
  sensitiveHits: string[];
  createdBy: string;
  createdAt: string;
}

export type ChecklistKey = "title" | "description" | "defects" | "sensitive_words" | "images_match";
export const CHECKLIST_LABEL: Record<ChecklistKey, string> = {
  title: "标题已核对",
  description: "描述含已知异常",
  defects: "瑕疵与图片对应",
  sensitive_words: "敏感词已自检",
  images_match: "图片与实物一致",
};

export interface KitVersion {
  kitVersionId: string;
  version: number;
  copyId: string;
  imageFileIds: string[];
  posterFileId?: string;
  reportBundleFileId?: string;
  status: "draft" | "ready" | "expired" | "superseded";
  checklist: Record<ChecklistKey, { checkedBy: string; at: string } | null>;
  sensitiveHits: string[];
  sourceEvidencePublic: string;
  expiredReason?: string;
  readyAt?: string;
  createdAt: string;
}

export type ClaimStatus = "active" | "withdrawn" | "transferred" | "closed_by_sale" | "closed_by_admin";
export const CLAIM_STATUS_LABEL: Record<ClaimStatus, string> = {
  active: "有效",
  withdrawn: "已放弃",
  transferred: "已转让",
  closed_by_sale: "已成交关闭",
  closed_by_admin: "管理员关闭",
};

export interface Claim {
  claimId: string;
  dossierId: string;
  claimantUserId: string;
  claimantName: string;
  status: ClaimStatus;
  claimedVia: "self" | "transfer" | "admin_reassign";
  note?: string;
  claimedAt: string;
  closedAt?: string;
  closeReason?: string;
}

export interface Deal {
  dealId: string;
  dealNo: string;
  dossierId: string;
  soldByUserId: string;
  soldByName: string;
  soldPrice: number;
  soldAt: string;
  buyerNote: string;
  channel: "xianyu" | "other";
  channelAccountText?: string;
  listPrice?: number;
  status: "sold" | "cancelled";
  filledBy: string;
  filledAt: string;
  cancelReason?: string;
}

export interface TimelineEvent {
  at: string;
  actor: string;
  kind: string;
  text: string;
}

export interface Completeness {
  part: boolean;
  mainImage: boolean;
  inspection: boolean;
  copy: boolean;
}

export interface Dossier {
  dossierId: string;
  dossierNo: string;
  identityKind: IdentityKind;
  identityKey: string;
  snRaw?: string;
  selfCode?: string;
  internalNo: string;
  generation: number;
  pnRaw: string;
  pnStd: string;
  part?: PartIdentity;
  provenanceKind: ProvenanceKind;
  sourceRef: { docType: string; headNo: string; lineSeq: number; batchId: string };
  sourceQtySplitIndex: number;
  sourceQtyTotal: number;
  /** 内部字段：按 data_customer 权限脱敏，不进准备包 */
  projectNameSnapshot: string | null;
  wbddNo?: string;
  ownershipStatus: OwnershipStatus;
  h3TestResult: string;
  h3FaultDesc: string;
  h3Location: string;
  h3InboundDate: string;
  h3PurchaseUnitPrice?: number;
  h3SalesUnitPrice?: number;
  status: DossierStatus;
  terminalReason?: TerminalReason;
  inspection?: InspectionRecord;
  attachments: Attachment[];
  priceRef?: PriceRefSnapshot;
  copies: CopyVersion[];
  kits: KitVersion[];
  claims: Claim[];
  deal?: Deal;
  timeline: TimelineEvent[];
  createdAt: string;
  updatedAt: string;
}

export function completenessOf(d: Dossier): Completeness {
  return {
    part: !!d.part,
    mainImage: d.attachments.some((a) => a.kind === "photo_main"),
    inspection: !!d.inspection,
    copy: d.copies.length > 0,
  };
}

export function isWeakIdentity(d: Dossier): boolean {
  return d.identityKind === "internal";
}

// ---------- 导入 ----------
export type DocType = "rkd_inbound" | "return_order_wide" | "manual_sheet";
export const DOC_TYPE_LABEL: Record<DocType, string> = {
  rkd_inbound: "氚云入库单（RKD）",
  return_order_wide: "退货返库单（宽表）",
  manual_sheet: "人工整理表",
};

export interface CandidateRow {
  key: string;
  headNo: string;
  lineSeq: number;
  inboundDate: string;
  inboundCategory: string;
  dataStatus: string;
  testResult: string;
  faultDesc: string;
  pn: string;
  selfCode: string;
  sn: string;
  qty: number;
  location: string;
  projectName: string;
  provenanceKind: ProvenanceKind | null;
  candidateReason: string;
  pnResolved: boolean;
  selected: boolean;
}

export interface ImportReport {
  rowsTotal: number;
  headsTotal: number;
  candidates: number;
  noSn: number;
  splitRows: { headNo: string; lineSeq: number; pn: string; qty: number }[];
  pnUnresolved: string[];
  unknownEnums: { column: string; value: string; count: number }[];
  maskedColumns: string[];
  diff: { added: number; missing: number; changed: number };
  rowCountDeclared?: number;
}

export interface ImportBatch {
  batchId: string;
  docType: DocType;
  fileName: string;
  fileHash: string;
  sizeKb: number;
  uploadedBy: string;
  createdAt: string;
  appliedAt?: string;
  status: "pending" | "applied" | "failed" | "superseded";
  report: ImportReport;
  candidateRows: CandidateRow[];
  createdDossierIds: string[];
}

// ---------- 附件收件箱 ----------
export interface InboxItem {
  inboxId: string;
  fileName: string;
  zipName: string;
  parsedSn: string | null;
  parsedSeq: number | null;
  parsedKind: FileKind;
  matchMethod: "filename" | "dirname" | "manual" | null;
  confidence: number;
  status: "pending" | "matched" | "rejected" | "duplicate";
  matchedDossierId?: string;
  reason?: string;
}

// ---------- 账号与设置 ----------
export type Role = "admin" | "operator" | "viewer";
export const ROLE_LABEL: Record<Role, string> = { admin: "管理员", operator: "操作员", viewer: "只读" };

export interface User {
  userId: string;
  name: string;
  role: Role;
  title: string;
  active: boolean;
  dataCost: boolean;
  dataCustomer: boolean;
}

export interface BusinessSettings {
  provenanceWhitelist: ProvenanceKind[];
  resaleConfirmRequired: boolean;
  kitReviewRequired: boolean;
  complianceRequired: boolean;
  completenessItems: ("part" | "mainImage" | "inspection" | "copy")[];
  defaultShippingPolicy: "包邮" | "到付" | "自定义";
  shipFrom: string;
  priceRefreshTime: string;
  llmEnabled: boolean;
  webEnrichEnabled: boolean;
  visionEnabled: boolean;
  longUnsoldDays: number;
}

export interface AuditLog {
  at: string;
  actor: string;
  action: string;
  entity: string;
  detail: string;
}
