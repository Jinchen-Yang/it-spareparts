import type { MaintenanceQuantities } from "../maintenanceReturnRequestSummary";
import type { BoardWindow, KnownCostStat, Stat } from "./overview";

/** 卡片三态（#35/#43）：<80% 正常 / 80–100% 提醒 / >100% 报警。 */
export type CardStatus = "normal" | "warning" | "alert";

export type BoardProjectLifecycle =
  | "ongoing"
  | "ended"
  | "missing"
  | "payment_complete"
  | "all";
export type BoardProjectSort = "attention" | "orders" | "name" | "known_cost" | "cost_ratio";
/**
 * 业务类型档位（2026-09-08；2026-09-16 新增「拆改配服务」）。维保业务类型为
 * 整体维保 / 备件维保 / 算力运维 / 拆改配服务，另加「非维保」与「未标注」两档。
 *
 * `unlabeled` 是**显式一档且默认选中**：生产 648 个项目里 647 个 business_type 为空，
 * 把它排除掉等于把卡墙筛空（R5：项目不得静默消失）。
 */
export type BoardBusinessTypeCode =
  | "overall"
  | "spare"
  | "computing"
  | "refit"
  | "other"
  | "unlabeled";
export const BOARD_BUSINESS_TYPE_CODES: BoardBusinessTypeCode[] = [
  "overall", "spare", "computing", "refit", "other", "unlabeled",
];
export const BOARD_BUSINESS_TYPE_LABELS: Record<BoardBusinessTypeCode, string> = {
  overall: "整体维保",
  spare: "备件维保",
  computing: "算力运维",
  refit: "拆改配服务",
  other: "非维保",
  unlabeled: "未标注",
};
/** 全选 / 全不选都等于不过滤：与后端 `all` 同义，别把空选当成「筛掉一切」。 */
export const boardBusinessTypeParam = (codes: BoardBusinessTypeCode[]): string =>
  codes.length === 0 || codes.length === BOARD_BUSINESS_TYPE_CODES.length
    ? "all"
    : [...codes].sort().join(",");

export interface BoardProjectRow {
  quantity_summary?: MaintenanceQuantities | null;
  can_review_quantities?: boolean;
  receipt_return_rate?: {
    returned_qty: string | null;
    issued_qty: string;
    rate_pct: number | null;
    state: "ready" | "basis_incomplete";
  } | null;
  project_id: string;
  project_code: string;
  display_name: string;
  /** 同一 canonical 项目的历史/来源名称，仅用于展示和搜索。 */
  aliases?: string[];
  /** 由同一 XSDD 销售事实或 XSDD 容器归并证明的平等项目名称。 */
  peer_names?: string[];
  /** 回款已完成＝实收回款 ≥ 合同总额（含税）；仅持有合同财务权限的请求会返回该值。 */
  lifecycle: "ongoing" | "ended" | "missing" | "payment_complete";
  /** 业务类型原值（库里是自由文本，可能为空）与归一后的档位。 */
  business_type: string | null;
  business_type_code: BoardBusinessTypeCode;
  /** 维保期限主数据（#51）：WBDD 聚合/名称解析回填，台账导入后为台账值。 */
  period_from: string | null;
  period_to: string | null;
  /** 已归档但仍带单：留在列表里保住母集恒等式，不让单据凭空消失。 */
  is_archived: boolean;
  /** XSDD 销售订单号＝归属判定依据（#45）；多合同项目返回多个。 */
  contract_nos: string[];
  project_manager: string | null;
  /** 销售（2026-08-21 客户反馈）：台账 salesperson 优先，XSDD 需求单众数兜底。 */
  salesperson: string | null;
  contract_amount_inc_tax: Stat<string | number>;
  /** #51 诚实标注：合同额来自 XSDD 回退层时，共用单（金额跨项目重复）/缺单（被低估）。 */
  contract_shared: boolean;
  contract_incomplete: boolean;
  known_apply_cost_ex_tax: Stat<string | number>;
  /** 维保备件采购数＝库房发货＋直采直发（#41 业务指定公式）。 */
  procured_qty: Stat<string | number>;
  collection_preview_inc_tax: Stat<string | number>;
  /** 报销成本（已批准报销含税，2026-08-22 上卡）。 */
  expense_cost_inc_tax: Stat<string | number>;
  /** 已领用成本（现场领用已知含税，2026-08-22 上卡）。 */
  requisition_cost_inc_tax: Stat<string | number>;
  cost_ratio_pct: Stat<string | number>;
  /** 三态＝进度条颜色（#43）；算不出来是 null，不拿绿色冒充健康。 */
  card_status: CardStatus | null;
  has_activity_in_window: boolean;
  pre_delivery_order_count: number;
  orders_ytd: Stat<number>;
  lines_ytd: Stat<number>;
  known_apply_cost_inc_tax: KnownCostStat;
  shipped_qty: Stat<string | number>;
  returned_good_qty: Stat<string | number>;
  returned_bad_qty: Stat<string | number>;
  /**
   * D-03：本人项目的负责人/销售可传总表。只有按稳定 ID 取单卡时下发，由服务端
   * 与 master-workbook 上传门同一判定算出；前端只消费，不复算挂靠关系。
   */
  can_edit_master_workbook?: boolean;
}

export interface BoardProjects {
  access_revision?: string;
  business_revision?: string;
  rows: BoardProjectRow[];
  total: number;
  page: number;
  page_size: number;
  sort: string;
  /** 本次请求实际生效的业务类型筛选（CSV 码串或 "all"）。 */
  business_type?: string;
  /**
   * 被业务类型筛选挡掉的项目数（同条件下去掉该子句的候选数 − total）。
   * R5：隐藏必须可计数、可撤销——前端据此常驻「已隐藏 N 个 · 查看全部」。
   */
  business_type_hidden?: number;
  window: BoardWindow;
}

/**
 * 项目清单导出的字段目录由服务端按当前账号权限下发。前端不得自行补充 key，
 * 也不得把未返回的数据库字段渲染成可选项。
 */
export interface BoardProjectExportField {
  key: string;
  label: string;
  group: string;
  default_selected: boolean;
}

export interface BoardProjectExportOptions {
  fields: BoardProjectExportField[];
  default_fields: string[];
}

export interface BoardProjectExportInput {
  fields: string[];
  q?: string;
  lifecycle?: BoardProjectLifecycle;
  card_status?: CardStatus;
  sort?: BoardProjectSort;
  /** 所见即所得：导出必须带上与卡墙同一个业务类型筛选。 */
  business_type?: string;
}

export interface BoardProjectExportDownload {
  blob: Blob;
  filename: string;
}

/** 未归属桶的伪项目 ID（后端 §4.5 约定）。 */
export const UNASSIGNED_BUCKET = "unassigned";
