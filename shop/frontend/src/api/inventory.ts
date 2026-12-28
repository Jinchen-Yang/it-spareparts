import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { Grade, PageResult, Sku } from "./types.ts";

export interface ImportConfiguration { configured: boolean; adapter_version: string | null; message: string; max_file_bytes: number; max_rows: number }
export interface ImportSummary { pn: string; grade: Grade; quantity: number; description?: string | null; ordered_pns?: string[]; missing_received_count?: number; conflicts?: string[] }
export interface SkippedImportRow { row_number: number; reason_code: "missing_pn" | "missing_grade" | "missing_pn_and_grade" }
export interface ImportBatch { id: string; file_name: string; file_sha256: string; adapter_version: string; rows: number; total_rows: number; skipped_count: number; summary: ImportSummary[]; original_summary?: ImportSummary[] | null; receipt_backfilled_at?: string | null; status: "previewed" | "applied" | "reverted"; created_at: string; applied_at: string | null; reverted_at: string | null }
export interface StockLedgerItem { id: string; sku_id: string; kind: "in" | "adjust" | "revert" | "opening" | "merge" | "reassign_out" | "reassign_in"; qty: number; balance_after: number; reason: string; batch_id: string | null; operator_id: string; created_at: string }
export interface ReferenceWindow { start: string; end: string }
export interface ReferencePrice {
  kind: "purchase" | "sale"; amount: string; currency: string; occurred_at: string; source: string;
  tax_basis?: "inc_tax" | "ex_tax" | null;
  sample_count?: number | null; order_count?: number | null;
  window?: ReferenceWindow | null;
  // purchase 均价复用这两个字段表示最近/最旧采购日期。
  latest_sale_date?: string | null; oldest_sale_date?: string | null;
  nominal_sample_count?: number | null;
}
export interface SalesAverageCalculation {
  method: "time_decay_qty_weighted" | "time_decay_line_weighted";
  decay: "exponential_half_life";
  window_days: number; half_life_days: string;
  date_basis: "order_date"; timezone: "Asia/Shanghai";
  window: ReferenceWindow; order_statuses: string[];
  counts_revenue_only: boolean; positive_qty_only: boolean;
  include_zero_prices: boolean; exclude_confirmed_source_error: boolean;
  sales_unit_price_basis: "inc_tax";
  tax_policy: "order_rate_or_13pct"; fallback_tax_rate: string;
  currency: "CNY"; sample_count: number; order_count: number;
  latest_sale_date?: string | null; oldest_sale_date?: string | null;
}
export interface PriceReference { pn: string; prices: ReferencePrice[]; reference_only: true; purchase_restricted: boolean; calculation?: SalesAverageCalculation | null }
export type ExportKind = "stock" | "products" | "pending-pn";

export const getImportConfiguration = endpoint(
  { method: "GET", path: "/api/imports/config", summary: "读取 Excel 模板配置状态", pages: ["库存导入"], response: "ImportConfiguration", notes: "默认支持项目回收台账 .xlsx 的「备件明细」；含维保订单号的模板暂不支持。停用适配器时 configured=false，禁止提交。" },
  (signal?: AbortSignal) => request<ImportConfiguration>("/api/imports/config", { signal }),
);
export const listImports = endpoint(
  { method: "GET", path: "/api/imports", summary: "查询导入批次", pages: ["库存导入"], request: "query: page, page_size", response: "PageResult<ImportBatch>", notes: "total_rows 为非空明细总行数，rows 为有效入库行数，skipped_count 为跳过行数；仅汇总数量，不返回 SN、来源和原表明细。" },
  (page = 1, signal?: AbortSignal) => request<PageResult<ImportBatch>>(`/api/imports?page=${page}&page_size=20`, { signal }),
);
export const getImport = endpoint(
  { method: "GET", path: "/api/imports/{id}", summary: "查看批次预览和当前状态", pages: ["库存导入"], response: "ImportBatch" },
  (id: string, signal?: AbortSignal) => request<ImportBatch>(`/api/imports/${encodeURIComponent(id)}`, { signal }),
);
export const getSkippedImportRows = endpoint(
  { method: "GET", path: "/api/imports/{id}/skipped-rows", summary: "分页查看批次跳过行号及原因", pages: ["库存导入"], request: "query: page, page_size（默认 20，最大 100）", response: "PageResult<SkippedImportRow>", notes: "仅返回 Excel 原行号 row_number 和固定 reason_code：missing_pn、missing_grade、missing_pn_and_grade；不返回单元格原值、SN 或来源。历史批次仍可查询。" },
  (id: string, page: number = 1, signal?: AbortSignal) => request<PageResult<SkippedImportRow>>(`/api/imports/${encodeURIComponent(id)}/skipped-rows?page=${page}&page_size=20`, { signal }),
);
export const previewImport = endpoint(
  { method: "POST", path: "/api/imports/preview", summary: "上传 Excel 并预览各 PN 增加数量", pages: ["库存导入"], request: "query: filename；body: 原始文件字节 application/octet-stream", response: "201，ImportBatch", notes: "仅 .xlsx 项目回收台账「备件明细」，最多 10 MiB、5000 个非空明细行；有效行每行 +1，SN 可空。缺少 PN 或好坏件的行自动跳过，全部跳过仍建立零入库行预览。台账汇总不计数；业务校验失败返回 422，但可读取工作簿会保留管理员原始档案和错误报告。相同文件 SHA256 返回 409，预览不增加库存。" },
  (file: File, signal?: AbortSignal) => request<ImportBatch>(`/api/imports/preview?filename=${encodeURIComponent(file.name)}`, { method: "POST", rawBody: file, signal, timeoutMs: 60_000 }),
);
export const confirmImport = endpoint(
  { method: "POST", path: "/api/imports/{id}/confirm", summary: "确认整批入库", pages: ["库存导入"], response: "ImportBatch", notes: "确认重试幂等。只入库有效行，零有效行批次返回 409。新 PN 自动建好坏件 SKU，数量按各行归集。" },
  (id: string, signal?: AbortSignal) => request<ImportBatch>(`/api/imports/${encodeURIComponent(id)}/confirm`, { method: "POST", timeoutMs: 60_000, signal }),
);
export const revertImport = endpoint(
  { method: "POST", path: "/api/imports/{id}/revert", summary: "按原因撤销整批入库", pages: ["库存导入"], request: "{ reason }", response: "ImportBatch", notes: "任一 SKU 库存不足则整批拒绝，不部分撤销。" },
  (id: string, reason: string, signal?: AbortSignal) => request<ImportBatch>(`/api/imports/${encodeURIComponent(id)}/revert`, { method: "POST", body: { reason }, timeoutMs: 60_000, signal }),
);
export const adjustStock = endpoint(
  { method: "POST", path: "/api/sku/{id}/adjust", summary: "按盘点结果修正数量", pages: ["PN 详情"], request: "{ quantity, expected_revision, reason }", response: "Sku", notes: "所有登录员工可修正，必须写原因。版本冲突后重新读取数量，由员工重新确认。" },
  (id: string, input: { quantity: number; expected_revision: number; reason: string }, signal?: AbortSignal) => request<Sku>(`/api/sku/${encodeURIComponent(id)}/adjust`, { method: "POST", body: input, signal }),
);
export const getStockLedger = endpoint(
  { method: "GET", path: "/api/sku/{id}/ledger", summary: "读取数量变动流水", pages: ["PN 详情"], request: "query: page, page_size", response: "PageResult<StockLedgerItem>", notes: "仅数量、原因、操作人和时间，不含 SN。" },
  (id: string, page = 1, signal?: AbortSignal) => request<PageResult<StockLedgerItem>>(`/api/sku/${encodeURIComponent(id)}/ledger?page=${page}&page_size=20`, { signal }),
);
export const getPriceReference = endpoint(
  { method: "GET", path: "/api/pn/{id}/price-ref", summary: "只读查询有权查看的历史售价、采购价及双税基均价", pages: ["PN 详情", "库存上架"], response: "PriceReference { pn, prices, reference_only, purchase_restricted, calculation? }", notes: "所有登录员工可查售价和销售均价；采购价仅管理员和被管理员授权的员工可查（账号管理里的“查看采购价”授权）。无权时按 users.can_view_purchase 整条过滤 purchase 记录且 purchase_restricted=true，管理员恒可见；false 且没有 purchase 条目时只显示“采购价：暂无数据”，不附窗口或天数；“暂无数据”表示本次响应没有采购价条目；在 itsp 已提供采购均价时通常意味着窗口内无合格采购样本，但商城无法区分上游未提供的情况，不表示历史从未采购。it-spareparts 从销售单、采购单分别计算销售均价、采购均价，共用最近 N 个日历日（默认含今天 30 天）、指数时间衰减半衰期（默认 7 天）与加权方法；采购来源为 itsp采购均价。每类均价返回含税/不含税两条及该类样本行数、订单数、窗口、最近/最旧日期、名义样本数；purchase 复用 latest_sale_date/oldest_sale_date 表示采购日期，nominal_sample_count = 该税基上的金额按名义 13% 推算得到的样本行数（含税行即推算含税、未税行即推算未税），不代表实际票面税率。purchase 带口径字段时独立校验两条税基不同且字段完整，不与 calculation 的销售样本校验；旧逐笔 purchase 仍兼容。顶层 calculation 仅描述销售样本，回显实际窗口、衰减和筛选口径，旧上游未提供时为空；前端从采购行 window 计算 N，不借销售样本计数或日期。库存上架仅按同 PN 人民币未税采购均价的 60% 四舍五入到元，作为可改建议价，无可用值时回退同档上次成交价或留空。上游 409 对应商城 409，detail 为“该 PN 在主数据库中对应多个型号，无法给出参考价”，前端提示在主数据库处理别名或合并并隐藏刷新；未配置、其它数据源故障或响应无效仍返回 503，与合法空样本 200 区分。成功、PN 不存在、身份歧义及数据源故障响应继续 no-store, private，不向 it-spareparts 写入数据。需与 itsp 配套 PR 同步部署并由 itsp 先上线，否则授权用户仍会看到采购暂无数据。" },
  (id: string, signal?: AbortSignal) => request<PriceReference>(`/api/pn/${encodeURIComponent(id)}/price-ref`, { signal }),
);
export const exportInventory = endpoint(
  { method: "GET", path: "/api/exports/{kind}.csv", summary: "导出库存、商品或待填 PN", pages: ["库存导入"], request: "kind: stock / products / pending-pn", response: "带 BOM 的流式 CSV 文件", notes: "固定读取快照，每批200个PN，按COLLATE C字节序PN升序；库存与待填导出不查询图库，商品导出每PN只查一张通用主图。不含SN；前导空白后=、@以及正负号后的函数/引用运算公式加单引号，保留正负号后紧跟数字的值（-48V、+5V、负数）及所有负号开头PN；前导tab/CR/LF仍转义。下载最多等待20分钟，浏览器收妥Blob后保存，文件仍受本机可用内存限制；商品主图链接会过期。" },
  (kind: ExportKind, signal?: AbortSignal) => request<Blob>(`/api/exports/${kind}.csv`, { responseType: "blob", timeoutMs: 20 * 60_000, signal }),
);

export interface ImportArchive { id: string; file_sha256: string; file_name: string; sheets: (string | { name: string; rows?: number; columns?: number })[]; status: string; error: string | null; batch_id: string | null; created_at: string }
export interface RawImportCell { column: number; coordinate: string; header: string | null; value: unknown; data_type: string; number_format: string; formula: string | null; cached_value: unknown }
export interface RawImportRow { sheet_name: string; row_number: number; cells: RawImportCell[] }
export interface RawImportRows extends PageResult<RawImportRow> { archive: ImportArchive }
export const listImportArchives = endpoint(
  { method: "GET", path: "/api/import-archives", summary: "管理员查询原始工作簿档案", pages: ["原始导入档案"], request: "query: page, page_size", response: "PageResult<ImportArchive>", notes: "含业务校验失败但工作簿可读取的档案；只在管理员页面展示。" },
  (page = 1, signal?: AbortSignal) => request<PageResult<ImportArchive>>(`/api/import-archives?page=${page}&page_size=20`, { signal }),
);
export const getArchiveRawRows = endpoint(
  { method: "GET", path: "/api/import-archives/{id}/raw-rows", summary: "管理员逐行查看原始工作簿", pages: ["原始导入档案"], request: "query: sheet_name?, page, page_size", response: "RawImportRows { archive, items, total, page, page_size }", notes: "保留表头、无表头列、原始类型、格式、公式及缓存值。" },
  (id: string, page = 1, sheetName?: string, signal?: AbortSignal) => request<RawImportRows>(`/api/import-archives/${encodeURIComponent(id)}/raw-rows?page=${page}&page_size=20${sheetName ? `&sheet_name=${encodeURIComponent(sheetName)}` : ""}`, { signal }),
);
export const getImportRawRows = endpoint(
  { method: "GET", path: "/api/imports/{id}/raw-rows", summary: "管理员查看批次原始单元格", pages: ["库存导入", "原始导入档案"], request: "query: sheet_name?, page, page_size", response: "RawImportRows { archive, items, total, page, page_size }", notes: "原始业务字段不进入商品搜索或 AI 上下文。" },
  (id: string, page = 1, sheetName?: string, signal?: AbortSignal) => request<RawImportRows>(`/api/imports/${encodeURIComponent(id)}/raw-rows?page=${page}&page_size=20${sheetName ? `&sheet_name=${encodeURIComponent(sheetName)}` : ""}`, { signal }),
);
