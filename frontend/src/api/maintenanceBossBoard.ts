// 保留看板请求及原有导入路径。领域类型只依赖同层契约，不反向引用入口。
import { api } from "../api";
import type { BoardHealth, BoardSummary, BoardAttention } from "./maintenanceBoard/overview";
import type {
  CardStatus,
  BoardProjectRow,
  BoardProjects,
  BoardProjectExportOptions,
  BoardProjectExportInput,
  BoardProjectExportDownload,
} from "./maintenanceBoard/projects";
import type { BoardOrders, BoardLines } from "./maintenanceBoard/orders";
import type {
  ReturnSheet,
  ReturnSheetFilters,
  QuantityReviewRow,
} from "./maintenanceBoard/returns";

export type {
  StatState,
  Stat,
  KnownCostValue,
  KnownCostStat,
  SourceHealth,
  BoardHealth,
  BoardWindow,
  BoardSummary,
  AttentionItem,
  BoardAttention,
} from "./maintenanceBoard/overview";
export type {
  CardStatus,
  BoardProjectLifecycle,
  BoardProjectSort,
  BoardBusinessTypeCode,
  BoardProjectRow,
  BoardProjects,
  BoardProjectExportField,
  BoardProjectExportOptions,
  BoardProjectExportInput,
  BoardProjectExportDownload,
} from "./maintenanceBoard/projects";
export {
  BOARD_BUSINESS_TYPE_CODES,
  BOARD_BUSINESS_TYPE_LABELS,
  boardBusinessTypeParam,
  UNASSIGNED_BUCKET,
} from "./maintenanceBoard/projects";
export type {
  BoardOrderRow,
  BoardOrderIdentity,
  BoardOrders,
  PoolMembership,
  BoardLineRow,
  BoardLines,
} from "./maintenanceBoard/orders";
export type {
  ReturnSheetStatus,
  ReturnSheetRow,
  ReturnSheet,
  ReturnSheetFilters,
  QuantityReviewRow,
} from "./maintenanceBoard/returns";

const BASE = "/maintenance/boss-board";

export const getBoardHealth = () => api.get<BoardHealth>(`${BASE}/health`);

export const getBoardSummary = (params?: { from?: string; to?: string }) =>
  api.get<BoardSummary>(`${BASE}/summary`, { params });

export const getBoardAttention = (limit = 10) =>
  api.get<BoardAttention>(`${BASE}/attention`, { params: { limit } });

export const getBoardProjects = (params?: {
  page?: number;
  page_size?: number;
  lifecycle?: string;
  sort?: string;
  card_status?: CardStatus;
  from?: string;
  to?: string;
  business_type?: string;
}) => api.get<BoardProjects>(`${BASE}/projects`, { params });

export const searchBoardProjects = (body: {
  q: string;
  page?: number;
  page_size?: number;
  lifecycle?: string;
  sort?: string;
  card_status?: CardStatus;
  business_type?: string;
}) => api.post<BoardProjects>(`${BASE}/projects/search`, body);

export const getBoardProjectExportOptions = () =>
  api.get<BoardProjectExportOptions>(`${BASE}/projects/export/options`);

/** 下载当前筛选命中的全部项目（不是只下载当前已经滚动加载的卡片）。 */
export const downloadBoardProjectsExport = async (
  body: BoardProjectExportInput,
): Promise<BoardProjectExportDownload> => {
  const response = await api.post<Blob>(`${BASE}/projects/export`, body, {
    responseType: "blob",
  });
  const disposition = String(response.headers["content-disposition"] ?? "");
  const encoded = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(disposition)?.[1];
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(disposition)?.[1];
  let filename = plain || "maintenance-projects.xlsx";
  if (encoded) {
    try {
      filename = decodeURIComponent(encoded.replace(/^"|"$/g, ""));
    } catch {
      // 非法 percent-encoding 时使用安全的 ASCII filename / 固定回退名。
    }
  }
  return { blob: response.data, filename };
};

/** 详情页按稳定 ID 取聚合卡，避免名称模糊搜索第 1 页漏掉同名项目。 */
export const getBoardProject = (projectId: string) =>
  api.get<BoardProjectRow>(`${BASE}/projects/${encodeURIComponent(projectId)}`);

/** contract_no：服务端按 linked_sales_order_no 归一化相等过滤（去空白/大写/去 XSDD-）。 */
export const getBoardProjectOrders = (
  projectId: string,
  params?: { page?: number; page_size?: number; contract_no?: string; selected_source_order_id?: string },
) => api.get<BoardOrders>(`${BASE}/projects/${encodeURIComponent(projectId)}/orders`, { params });

const returnSheetPath = (projectId: string) =>
  `${BASE}/projects/${encodeURIComponent(projectId)}/return-sheet`;

export const getProjectReturnSheet = (
  projectId: string, params: ReturnSheetFilters & { page: number; page_size: number },
) => api.get<ReturnSheet>(returnSheetPath(projectId), { params });

/** 按当前搜索与状态下载所有命中行，分页仅用于网页。 */
export async function downloadProjectReturnSheet(projectId: string, { q, status }: ReturnSheetFilters) {
  const { data } = await api.get<Blob>(`${returnSheetPath(projectId)}.xlsx`, {
    params: { q, status }, responseType: "blob",
  });
  return data;
}

export const getBoardOrderLines = (
  sourceOrderId: string,
  params?: { page?: number; page_size?: number },
) => api.get<BoardLines>(`${BASE}/orders/${encodeURIComponent(sourceOrderId)}/lines`, { params });

export const getQuantityReview = (projectId: string) =>
  api.get<{ rows: QuantityReviewRow[]; can_view_demands: boolean }>(`${BASE}/projects/${encodeURIComponent(projectId)}/quantity-review`);
