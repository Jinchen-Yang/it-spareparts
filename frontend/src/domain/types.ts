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

/**
 * 终止原因：v0.5 三值。`split`（已拆分）随 dossier_split 一并删除 ——
 * 真实导出里入库数量恒为 1（52,117/52,119 为 1，其余 2 行空），拆分路径命中 0 行。
 */
export type TerminalReason = "returned_to_source" | "lost" | "merged";
export const TERMINAL_REASON_LABEL: Record<TerminalReason, string> = {
  returned_to_source: "退回来源",
  lost: "遗失",
  merged: "并入其他档案",
};

/**
 * 来源类型 = 氚云「入库类别」的真实枚举，只有三个值。
 * 实测 2026-03~09 共 2,938 张入库单：维保拆旧返件 1,781 / 其他入库 1,083 / 销售退货 74。
 * （旧原型里的「换货退回 / 采购入库坏品 / 有问题的货」在真实导出中不存在，已删除。）
 */
export type ProvenanceKind = "warranty_teardown" | "other_inbound" | "sales_return";
export const PROVENANCE_LABEL: Record<ProvenanceKind, string> = {
  warranty_teardown: "维保拆旧返件",
  other_inbound: "其他入库",
  sales_return: "销售退货",
};
export const PROVENANCE_COLOR: Record<ProvenanceKind, string> = {
  warranty_teardown: "volcano",
  other_inbound: "geekblue",
  sales_return: "cyan",
};

/**
 * 处置信号：可维修性。
 * 真实数据里 94.6% 的候选件「测试结果」仍写「成品」，把它们标成不可修的是**库位名**
 * （候选池口径：硬盘不可维修-1 2,772 件 / 坏件 69 / SSD固态报废 48 / 卡不可维修 27 / 尸体卡 26）。
 * 所以可维修性从库位字符串派生，是候选池真正的主分类轴。
 */
export type Repairability = "irreparable" | "repairable" | "unmarked";
export const REPAIRABILITY_LABEL: Record<Repairability, string> = {
  irreparable: "不可维修",
  repairable: "可维修",
  unmarked: "未标注",
};
export const REPAIRABILITY_COLOR: Record<Repairability, string> = {
  irreparable: "volcano",
  repairable: "green",
  unmarked: "default",
};
/** 命中即判为「不可维修」的库位关键词（与系统设置 candidateRules.locationKeywords 默认值一致）。 */
export const IRREPARABLE_KEYWORDS = ["不可维修", "报废", "尸体", "坏件"];
/** 纯函数：从库位名派生可维修性。库位为空 / 纯编号 → 未标注。 */
export function repairabilityFromLocation(location: string | null | undefined): Repairability {
  const s = (location ?? "").trim();
  if (!s) return "unmarked";
  if (IRREPARABLE_KEYWORDS.some((k) => s.includes(k))) return "irreparable";
  if (s.includes("可维修")) return "repairable";
  return "unmarked";
}
/** 命中的关键词原文，用于在页面上说明「为什么判为不可维修」。 */
export function repairabilityReason(location: string | null | undefined): string {
  const s = (location ?? "").trim();
  if (!s) return "源表未填库位";
  const hit = IRREPARABLE_KEYWORDS.find((k) => s.includes(k));
  if (hit) return `库位「${s}」含「${hit}」`;
  if (s.includes("可维修")) return `库位「${s}」含「可维修」`;
  return `库位「${s}」无处置语义`;
}

/**
 * 身份键级数：v0.5 由三级降为两级，取消「自贴码」这一整级。
 * 真实导出证实 SN == 自贴码 52,111/52,119（99.98%），自贴码不构成独立身份级别，
 * 只作可扫码别名参与 identity_conflict 校验。身份键只允许单向升级 internal → sn。
 */
/**
 * PN 归一化（纯函数，导入解析与价格库对撞共用）。
 * 真实导出里的 PN 脏值需要处理三类：
 *  - **U+2011（非断字连字符）**：`699‑2G506‑0200‑300` 与 `699-2G506-0200-300` 肉眼一致但字节不同；
 *  - **大小写混排**：`02312RBV al15seb120n`；
 *  - **首尾与内部多余空白**：`ST1200MM0009  V0230U2000000000`。
 * 只做「可逆归一」：不切分「PN + 固件版本」这类多段值（是否切分属 03 N7 待裁决）。
 *
 * **归一化之后必须整值精确相等，绝不允许子串匹配。** 真实数据里有 230 行产品名称是
 * `ST1200MM0009 V0230U2000000000 1XH200-003`（希捷 1.2T 硬盘，尾缀含 `1XH200`）。
 * 任何 `includes("H200")` 式的规则都会把这 230 块盘认成 NVIDIA H200 计算卡——
 * 一次子串误配就是把 ¥285 的硬盘按六位数定价，或者反过来。
 * 见 `docs/04-真实样表验证报告.md` §12.3。
 */
export function normalizePn(raw: string | null | undefined): string {
  return (raw ?? "")
    .replace(/[\u2010\u2011\u2012\u2013\u2014\u2015\uFE58\uFE63\uFF0D]/g, "-")
    .replace(/\u00a0/g, " ")
    .trim()
    .replace(/\s+/g, " ")
    .toUpperCase();
}

/**
 * 候选三路信号判定（纯函数，与 02 §2.7 candidate_rules 默认值一致）。
 * A 测试结果∈{坏品,废品}、B 仓库∈{门头沟坏品仓,门头沟废品仓}、C 库位含 IRREPARABLE_KEYWORDS。
 * 候选池 = 三信号并集 ∧ 数据状态=已生效，实测 3,096 件，其中 2,929 件只靠 C 命中。
 */
export function candidateSignalsOf(testResult: string, warehouse: string, location: string): CandidateSignal[] {
  const out: CandidateSignal[] = [];
  if (testResult === "坏品" || testResult === "废品") out.push("test");
  if (warehouse === "门头沟坏品仓" || warehouse === "门头沟废品仓") out.push("warehouse");
  if (repairabilityFromLocation(location) === "irreparable") out.push("location");
  return out;
}

export type IdentityKind = "sn" | "internal";
export const IDENTITY_LABEL: Record<IdentityKind, string> = { sn: "SN", internal: "内部件号" };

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
export const PRICE_BASIS_LABEL: Record<PriceBasis, string> = { inc_tax: "含税", ex_tax: "未税", mixed: "混税" };
/** no_price_ref：该 PN 在公司销售订单价格库里一笔成交都没有（真实命中率 49.6%，即约一半档案是这个状态）。 */
export type PriceVisibility = "value" | "restricted" | "missing" | "unset" | "not_in_pool" | "no_price_ref";
/** PN 与价格库的匹配质量：suspect = PN 疑似非标准件号（中文品名、多段固件版本串等），参考价不可信。 */
export type PriceMatchQuality = "exact" | "normalized" | "suspect";

export interface PriceRefMetric {
  metric: string;
  label: string;
  value: number | null;
  basis: PriceBasis;
  /** 实测：闲鱼 / 淘宝渠道恒 0%，企业客户恒 13% */
  taxRate?: number;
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
  /** 价格库来源批次（本地导入的销售订单.xlsx），不是外部系统接口 */
  priceBookBatchId: string;
  /** 该 PN 在价格库里是否有成交记录 */
  matched: boolean;
  matchQuality: PriceMatchQuality;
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
  channel: "xianyu" | "taobao" | "other";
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
  /** 内部字段：按 data_customer 权限脱敏，不进准备包 */
  projectNameSnapshot: string | null;
  wbddNo?: string;
  h3TestResult: string;
  h3FaultDesc: string;
  /** 备件明细.入库仓库名 */
  h3Warehouse: string;
  /** 备件明细.库位名（可维修性由它派生） */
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

export function repairabilityOf(d: Dossier): Repairability {
  return repairabilityFromLocation(d.h3Location);
}

// ---------- 导入 ----------
/**
 * 导入通道：与 02 §2.1 的 `doc_type` 枚举逐字对齐（v0.5 五值）。
 * `manual_sheet` 保留为可选第三来源但 **M0 不作为交付项**：真实链路里不存在人工整理表，
 * 且人工表必须自带人工维护的稳定「明细ID」列，缺列只允许 preview、不允许 apply。
 */
export type DocType =
  | "rkd_inbound"
  | "return_order_wide"
  | "sales_order_pricebook"
  | "shipment_masterdict"
  | "manual_sheet";
export const DOC_TYPE_LABEL: Record<DocType, string> = {
  rkd_inbound: "氚云入库单（RKD）",
  return_order_wide: "退货返库单（FKD）",
  sales_order_pricebook: "销售订单价格库（XSDD）",
  shipment_masterdict: "发货单主数据字典（CKD）",
  manual_sheet: "人工整理表（M0 不交付）",
};
/** 只有入库单 / 返库单会建档；销售订单只抽价格、发货单只抽主数据字典，都不建档。 */
export const DOC_TYPE_BUILDS_DOSSIER: Record<DocType, boolean> = {
  rkd_inbound: true,
  return_order_wide: true,
  sales_order_pricebook: false,
  shipment_masterdict: false,
  manual_sheet: false,
};

/** 命中候选的三路信号：A 测试结果、B 仓库、C 库位关键词。候选池 3,096 件里 2,929 件只靠 C 命中。 */
export type CandidateSignal = "test" | "warehouse" | "location";
export const SIGNAL_LABEL: Record<CandidateSignal, string> = {
  test: "测试结果",
  warehouse: "仓库",
  location: "库位",
};
export const SIGNAL_COLOR: Record<CandidateSignal, string> = {
  test: "red",
  warehouse: "orange",
  location: "purple",
};

export interface CandidateRow {
  key: string;
  headNo: string;
  /** 明细 ObjectId：填充率 100% 且唯一，是建档幂等键的一半 */
  lineObjectId: string;
  lineSeq: number;
  inboundDate: string;
  inboundCategory: string;
  dataStatus: string;
  testResult: string;
  faultDesc: string;
  pn: string;
  /** PN 归一化后用于匹配价格库的键（U+2011→-、大小写、空格折叠） */
  pnStd: string;
  brandName: string | null;
  selfCode: string;
  sn: string;
  qty: number;
  warehouse: string;
  locationRaw: string;
  signals: CandidateSignal[];
  repairability: Repairability;
  /** 价格库中位价；null = 该 PN 一笔成交都没有 */
  priceRefMedian: number | null;
  provenanceKind: ProvenanceKind | null;
  candidateReason: string;
  pnResolved: boolean;
  /** SN 疑似占位值（12345 / 11111 / 长度 < 8） */
  snSuspect?: boolean;
  selected: boolean;
}

export interface ImportReport {
  rowsTotal: number;
  headsTotal: number;
  candidates: number;
  /** 候选行分布在多少张单头上 */
  candidateHeads: number;
  noSn: number;
  /** SN 重复的行数（同件多次进出）—— **候选行口径**：候选池 3,096 件对应唯一 SN 3,079，故为 17。
   *  整批口径另计：入库单 SN 非空 52,112、唯一 51,260，约 850 个 SN 重复。 */
  dupSnRows: number;
  /** 疑似占位 SN 的行数 —— **候选行口径**。判据是「占位模式」（全同字符 / 纯连号 / 纯重复数字，如 12345 / 11111 / 22222），
   *  不是「长度 < 8」：候选池里长度 < 8 共 11 行，其中 5 行（0B42305 / 0B32649 / 6SLALMW / 2347A1 / VG62MXP）是合法短 SN，
   *  只进人工清单、不算 suspect。 */
  suspectSnRows: number;
  /** 候选件中 PN 在价格库无成交记录的件数 */
  noPriceRef: number;
  /** 因数据状态非「已生效」被排除的单头 */
  excludedByStatus: { status: string; heads: number }[];
  /** 候选件里缺主图 / 缺检测记录的件数：氚云导出图片与测试报告列 100% 为空，所以恒等于候选数 */
  needPhotoCount: number;
  needInspectionCount: number;
  /** 数量≠1 的异常行。实测 52,119 行里 qty 恒为 1，此清单预期为空，只作防御。 */
  abnormalQtyRows: { headNo: string; lineSeq: number; pn: string; qty: number }[];
  pnUnresolved: string[];
  unknownEnums: { column: string; value: string; count: number }[];
  /** 人员 / 客户 / 电话 / 快递 / 绩效列：不入库，只记列名 */
  maskedColumns: string[];
  /** 氚云导出即全空的列：不是被系统丢掉，是源头就没有 */
  blankColumns: string[];
  diff: { added: number; missing: number; changed: number };
  /** 候选行按入库月分组，存量迁移时可按月分批应用 */
  candidatesByMonth?: { month: string; count: number }[];
  /** 销售订单价格库批次专用 */
  priceBook?: { pnWithPrice: number; rowsWithPrice: number; exTaxRows: number; incTaxRows: number; coverage: { hit: number; miss: number } };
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

/**
 * 候选判定规则（三路信号可叠加，任一命中即候选）。
 * 默认值来自 2026-03~09 真实导出的实测口径，改规则不需要改代码。
 */
export interface CandidateRules {
  testResults: string[];
  warehouses: string[];
  locationKeywords: string[];
  requireDataStatus: string;
}

export interface BusinessSettings {
  candidateRules: CandidateRules;
  /** 挂价折价率（成色档 → 相对参考价的折扣），前端不写死 */
  discountRates: { functional: number; faulty: number; partsOnly: number };
  resaleConfirmRequired: boolean;
  kitReviewRequired: boolean;
  complianceRequired: boolean;
  completenessItems: ("part" | "mainImage" | "inspection" | "copy")[];
  defaultShippingPolicy: "包邮" | "到付" | "自定义";
  shipFrom: string;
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
