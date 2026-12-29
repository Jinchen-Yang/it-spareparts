import { cleanupAntd, renderWithoutMotion as render } from "../../test/antdRender";
import { afterEach, beforeEach, vi } from "vitest";
import { act, fireEvent } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import type { Location, NavigateFunction } from "react-router-dom";
import type { Overview } from "../../api";
import PartSearchPage from "../PartSearchPage";

/** 型号查询（统一搜索 + 稳定深链）的行为测试。
 *
 * 断言口径：
 * - /parts?part_id=<ID> 深链：打开即自动加载并展示该型号全景（刷新语义等价）；
 * - /parts?pn=<PN> 兼容：按 PN 解析后 URL 自动改写成 part_id 深链（replace 不堆历史）；
 * - 精确命中：唯一主结果 + 自动打开全景；相似候选只出现在"相似型号"独立区域，
 *   不与精确结果混排（不渲染普通"搜索结果"表）；
 * - 歧义：ambiguous=true → 明确警示，不自动打开任何型号；
 * - 点击结果行 → part_id push 进历史；浏览器后退/前进保持/恢复选中型号。
 */

export const partInquiries = vi.fn();
export const library = vi.fn();
vi.mock("../../api/presales", () => ({ presales: {
  partInquiries: (...args: unknown[]) => partInquiries(...args),
  library: (...args: unknown[]) => library(...args),
} }));
export const unifiedSearch = vi.fn();
export const fetchOverview = vi.fn();
const fetchMasterEditState = vi.fn();
export const fetchPoolReference = vi.fn();
export const masterCategories = vi.fn();
export const masterEdit = vi.fn();

export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

vi.mock("../../api/search", async (importOriginal) => {
  const mod = await importOriginal<typeof import("../../api/search")>();
  return { ...mod,
    suggestParts: vi.fn(async () => []),
    unifiedSearch: (...a: unknown[]) => unifiedSearch(...a),
    fetchOverview: (...a: unknown[]) => fetchOverview(...a),
    fetchMasterEditState: (...a: unknown[]) => fetchMasterEditState(...a),
    fetchMasterEditCategories: async () => (await masterCategories()).data.categories };
});
vi.mock("../../api/poolAnalysis", () => ({
  fetchPoolReference: (...a: unknown[]) => fetchPoolReference(...a),
}));
vi.mock("../../components/gallery/GalleryPicker", () => ({
  default: ({ items, mode, onClose }: { items: { partId: number; pn: string }[]; mode: string; onClose: () => void }) => (
    <div role="dialog" aria-label="图库选择器桩">
      <span>{`${mode}:${items[0].partId}:${items[0].pn}`}</span>
      <button onClick={onClose}>关闭图库选择器桩</button>
    </div>
  ),
}));
vi.mock("../../api", () => {
  const api = {
    get: vi.fn(async () => ({ data: { categories: [] } })),
    post: vi.fn(), delete: vi.fn(), patch: vi.fn(),
  };
  return {
    default: api,
    api,
    masterCategories: (...a: unknown[]) => masterCategories(...a),
    masterEdit: (...a: unknown[]) => masterEdit(...a),
  };
});


export const item = (over: Record<string, unknown> = {}) => ({
  part_id: 42, pn_std: "02311DYQ", description: "华为部件 DYQ", brand: "华为",
  category: "备件", category_major: "备件", needs_review: false, is_excluded: false,
  match_type: "exact_pn", matched_text: "02311DYQ", score: 1, match_reason: "PN精确匹配",
  pool_group_id: 7, pool_name: "华为互通池", ...over,
});

export const ovFix = (id = 42, pn = "02311DYQ") => ({
  part: { id, pn_std: pn, description: "华为部件", brand: "华为", category_major: "备件",
          category_minor: null, unit: null, needs_review: false, machine_or_part: null,
          locked_fields: [], redirected_from: null },
  purchases_recent: [], sales_recent: [], inventory: [], substitutes: [],
  profit_summary: { avg_purchase_cost: null, avg_sale_price: null, avg_cost_moving: null,
                    avg_cost_fifo: null, avg_margin_moving: null, avg_margin_fifo: null,
                    total_qty_sold: 0 },
  inquiry_ref: { min_money: null, max_money: null, last_money: null, count: 0 },
  sales_velocity: { qty_sold_90d: 0, monthly_avg_90d: 0, last_sale_date: null },
  sales_recent_restricted: false,
});

export const editorState = (part: Overview["part"]) => ({
  part_id: part.id, pn_std: part.pn_std,
  identity: { part_id: part.id, pn_std: part.pn_std, status: "active", merged_into_id: null },
  fields: {
    description: part.description, brand: part.brand,
    category_major: part.category_major, category_minor: part.category_minor,
    machine_or_part: part.machine_or_part, unit: part.unit,
  },
  specs: {}, version_mode: "field_snapshot",
});

export const emptyResp = { total: 0, page: 1, page_size: 20, exact: false, ambiguous: false,
                    low_confidence: true, items: [], similar_items: [] };

// 声明式 MemoryRouter（不走数据路由的 Request 构造，绕开 jsdom×undici 的跨 realm
// AbortSignal 校验）；location/navigate 用探针拿出来做断言与前进/后退。
export let curLoc!: Location;
export let nav!: NavigateFunction;
function Probe() {
  curLoc = useLocation();
  nav = useNavigate();
  return null;
}

// fireEvent 只等待同步更新；这里的 API mock 立即返回 Promise，须让 React 提交
// 点击引发的 PN → part_id 规范化后再断言，避免 1s 轮询与重渲染抢时间。
export async function clickAndFlush(element: HTMLElement) {
  await act(async () => { fireEvent.click(element); });
}

export function renderAt(url: string) {
  render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/parts" element={<><PartSearchPage /><Probe /></>} />
        <Route path="/pool-analysis/:groupId" element={<><div>池分析页桩</div><Probe /></>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  unifiedSearch.mockReset();
  fetchOverview.mockReset();
  library.mockReset().mockResolvedValue({});
  localStorage.clear();
  localStorage.setItem("token", "admin-token");
  localStorage.setItem("role", "admin");
  partInquiries.mockResolvedValue({ items: [], total: 0 });
  unifiedSearch.mockResolvedValue(emptyResp);
  fetchOverview.mockResolvedValue(ovFix());
  fetchMasterEditState.mockImplementation(async (id: number) => editorState({
    ...ovFix(id, id === 100 ? "SUB-002" : "SUB-001").part,
    description: id === 100 ? "第二型号描述" : "目标型号描述",
    category_major: "服务器配件", category_minor: "磁盘",
  }));
  masterCategories.mockResolvedValue({ data: { categories: [] } });
  masterEdit.mockResolvedValue({
    data: { id: 99, pn_std: "SUB-001", updated: ["description"], locked_fields: ["description"] },
  });
  fetchPoolReference.mockResolvedValue({
    part_id: 42, pn_std: "02311DYQ", pool: null,
    window: { range: "90d", date_from: null, date_to: null }, basis: "ex_tax",
    purchase_reference: { restricted: false, pool_stats: null, part_stats: null,
      constraint: { status: "unset", value: null }, delta_to_pool_avg: null,
      delta_to_constraint: null, relation_to_constraint: "unset" },
    sales_reference: { restricted: false, pool_stats: null, part_stats: null,
      constraint: { status: "unset", value: null }, delta_to_pool_avg: null,
      delta_to_constraint: null, relation_to_constraint: "unset" },
  });
});
afterEach(async () => {
  await cleanupAntd();
  vi.restoreAllMocks();
});
