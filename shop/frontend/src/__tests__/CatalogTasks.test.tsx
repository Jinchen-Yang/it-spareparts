// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ConfigProvider } from "antd";
import { focusManager } from "@tanstack/react-query";
import CatalogTasksPage from "../pages/CatalogTasksPage";
import ProductDetailPage from "../pages/ProductDetailPage";
import { onUnauthorized, setCsrfToken, type Pn } from "../api";
import { listCatalogTasks } from "../api/catalogTasks";

vi.mock("../auth/AuthContext", () => ({ useWarehouseRole: () => null, useAuth: () => ({ user: { id: "staff", display_name: "员工甲" } }) }));
const aiPanel = vi.hoisted(() => ({ update: undefined as undefined | ((pn: Pn) => boolean) }));
vi.mock("../components/PnAiPanel", () => ({ default: ({ onPnChange }: { onPnChange: (pn: Pn) => boolean }) => { aiPanel.update = onPnChange; return null; } }));
vi.mock("../components/PnGallery", () => ({ default: () => null }));
const stockPanel = vi.hoisted(() => ({ reload: undefined as undefined | ((signal: AbortSignal) => Promise<void>) }));
vi.mock("../components/StockPanel", () => ({ default: ({ onReload }: { onReload: (signal: AbortSignal) => Promise<void> }) => { stockPanel.reload = onReload; return null; } }));
vi.mock("../components/PriceReference", () => ({ default: () => null }));
vi.mock("../components/ProductProvenance", () => ({ default: () => null }));
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const task = { pn_id: "pn-1", pn_display: "PN-ONE", summary: "人工确认过仍缺参数", catalog_revision: 3, assignment_revision: 0, assignee: null, completeness: { complete: false, rule: "cpu", missing_fields: [{ field: "specs.核数", label: "核数", reason: "missing" }], conflicts: [] }, updated_at: "2026-10-12T00:00:00Z" };
const pn: Pn = { id: "pn-1", pn_display: "PN-ONE", pn_norm: "PN-ONE", catalog_revision: 3, source: "self", fill_status: "confirmed", confidence: null, brand: "旧品牌", manufacturer: "", category_major: "处理器", category_minor: "", summary: "旧简介", specs: { 核数: "24" }, has_image: false, gallery_revision: 0, images: [], candidates: [], main_image: null, created_at: "2026-10-12T00:00:00Z", updated_at: "2026-10-12T00:00:00Z", skus: ["good", "bad"].map((grade) => ({ id: grade, pn_id: "pn-1", grade: grade as "good" | "bad", qty_on_hand: 0, stock_revision: 0, title: "", description: "", desc_status: "pending", desc_confidence: null })) };
function mount(element: React.ReactNode, path = "/catalog-tasks") { return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={[path]}><Routes><Route path="/catalog-tasks" element={element} /><Route path="/pn/:id" element={element} /></Routes></MemoryRouter></ConfigProvider>); }
beforeEach(() => { vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }))); setCsrfToken("offline"); const original = window.getComputedStyle.bind(window); vi.spyOn(window, "getComputedStyle").mockImplementation((element) => original(element)); });
afterEach(() => { cleanup(); setCsrfToken(null); onUnauthorized(null); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("打开编辑后迟到的库存刷新只更新库存，不能抬高旧表单的CAS版本", async () => {
  let reads = 0, release: ((value: Response) => void) | undefined;
  const writes: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "PATCH") { writes.push(JSON.parse(String(init.body))); return json({ detail: "商品资料已被其他人更新" }, 409); }
    if (++reads === 1) return json(pn);
    return new Promise<Response>((resolve) => { release = resolve; });
  }));
  mount(<ProductDetailPage />, "/pn/pn-1");
  await screen.findByRole("heading", { name: "PN-ONE" });
  const refreshing = stockPanel.reload!(new AbortController().signal);
  fireEvent.click(screen.getByRole("button", { name: "编辑商品资料" }));
  const dialog = await screen.findByRole("dialog", { name: "编辑商品资料" });
  fireEvent.change(within(dialog).getByLabelText("商品简介"), { target: { value: "仅改简介" } });
  await act(async () => { release!(json({ ...pn, brand: "他人新品牌", catalog_revision: 4, skus: pn.skus.map((sku) => ({ ...sku, qty_on_hand: 2, stock_revision: 1 })) })); await refreshing; });
  fireEvent.click(within(dialog).getByRole("button", { name: /保存/ }));
  await screen.findByText("保存遇到版本冲突，你的输入仍保留");
  expect(writes).toEqual([{ summary: "仅改简介", expected_catalog_revision: 3 }]);
}, 20_000);

it("共享缺项独立展示，并使用所见负责人版本认领，409保留待办", async () => {
  let submitted: unknown;
  vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    const path = String(url);
    if (path === "/api/catalog-tasks/assignees") return json({ items: [{ id: "staff", display_name: "员工甲" }] });
    if (path.startsWith("/api/catalog-tasks?")) return json({ items: [task], total: 1, page: 1, page_size: 20 });
    if (path.endsWith("/catalog-assignment")) { submitted = JSON.parse(String(init?.body)); return json({ detail: "负责人已变更，请刷新待办后重新核对" }, 409); }
    throw new Error("Unexpected request");
  }));
  mount(<CatalogTasksPage />);
  fireEvent.click(await screen.findByLabelText("展开 PN-ONE"));
  expect(await screen.findByText("核数")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "我来处理" }));
  await screen.findByText("负责人已变更，请刷新待办后重新核对");
  expect(submitted).toEqual({ expected_revision: 0, assignee_id: "staff" });
  expect(screen.getByText("核数")).toBeTruthy();
}, 15_000);

it("默认人口排除零库存 PN；切换「全部 PN」带 scope 参数并保持 URL", async () => {
  const requests: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL) => {
    const path = String(url);
    if (path.endsWith("/assignees")) return json({ items: [] });
    if (path.startsWith("/api/catalog-tasks?")) {
      requests.push(path);
      const all = new URL(path, "https://test.example").searchParams.get("scope") === "all";
      const zero = { ...task, pn_id: "pn-zero", pn_display: "ZERO-PN" };
      return json(all ? { items: [task, zero], total: 2, page: 1, page_size: 20 } : { items: [task], total: 1, page: 1, page_size: 20 });
    }
    throw new Error(`Unexpected request ${path}`);
  }));
  mount(<CatalogTasksPage />);
  expect(await screen.findByText("PN-ONE")).toBeTruthy();
  expect(screen.queryByText("ZERO-PN")).toBeNull();
  expect(requests.at(-1)).toContain("scope=default");
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "待办范围" }), { button: 0 });
  fireEvent.click(await screen.findByTitle("全部 PN"));
  expect(await screen.findByText("ZERO-PN")).toBeTruthy();
  expect(requests.at(-1)).toContain("scope=all");
}, 30_000);

it("资料待办客户端翻页保留服务端库存和销售记录排序，不按PN重新排列", async () => {
  const firstPage = ["Z-STOCK", "B-SALES"];
  const secondPage = ["Y-ZERO", "A-UNKNOWN"];
  const reads: number[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL) => {
    const params = new URL(String(url), "https://test.example").searchParams;
    expect(params.get("page_size")).toBe("2");
    expect(params.get("q")).toBe("QUERY");
    const page = Number(params.get("page"));
    reads.push(page);
    return json({ items: (page === 2 ? secondPage : firstPage).map((name) => ({ ...task, pn_id: name, pn_display: name })), total: 4, page, page_size: 2 });
  }));
  for (const [index, names] of [firstPage, secondPage].entries()) {
    const result = await listCatalogTasks({ q: "QUERY", page: index + 1, page_size: 2 });
    expect(result.items.map((item) => item.pn_display)).toEqual(names);
    expect({ total: result.total, page: result.page, page_size: result.page_size }).toEqual({ total: 4, page: index + 1, page_size: 2 });
  }
  expect(reads).toEqual([1, 2]);
});

it("IME期间不查询，迟到的旧待办响应不覆盖新搜索", async () => {
  let release: ((value: Response) => void) | undefined;
  const paths: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL) => {
    const path = String(url); paths.push(path);
    if (path.endsWith("/assignees")) return json({ items: [] });
    const q = new URL(path, "https://test.example").searchParams.get("q");
    if (q === "OLD") return new Promise<Response>((resolve) => { release = resolve; });
    return json({ items: q === "NEW" ? [{ ...task, pn_display: "NEW-RESULT" }] : [], total: q === "NEW" ? 1 : 0, page: 1, page_size: 20 });
  }));
  mount(<CatalogTasksPage />);
  const input = screen.getByLabelText("搜索资料待办");
  fireEvent.compositionStart(input); fireEvent.change(input, { target: { value: "内" } });
  await new Promise((resolve) => setTimeout(resolve, 250));
  expect(paths.some((path) => path.includes(encodeURIComponent("内")))).toBe(false);
  fireEvent.compositionEnd(input, { data: "OLD", target: { value: "OLD" } }); fireEvent.change(input, { target: { value: "OLD" } });
  await waitFor(() => expect(release).toBeTruthy());
  fireEvent.change(input, { target: { value: "NEW" } });
  await screen.findByText("NEW-RESULT");
  release!(json({ items: [task], total: 1, page: 1, page_size: 20 }));
  await new Promise((resolve) => setTimeout(resolve, 10));
  expect(screen.queryByText("PN-ONE")).toBeNull();
});

it("人工保存CAS冲突保留输入，读取最新基线后仅保留自己的改动且再次明确保存", async () => {
  const writes: Record<string, unknown>[] = [];
  const latest = { ...pn, catalog_revision: 4, brand: "他人品牌", summary: "他人简介" };
  vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    const path = String(url);
    if (path === "/api/pn/pn-1" && init?.method === "PATCH") {
      const body = JSON.parse(String(init.body)); writes.push(body);
      return writes.length === 1 ? json({ detail: "商品资料已被其他人更新" }, 409) : json({ ...latest, summary: "继续修改后的简介", catalog_revision: 5 });
    }
    if (path === "/api/pn/pn-1") return json(writes.length ? latest : pn);
    throw new Error(`Unexpected request ${path}`);
  }));
  mount(<ProductDetailPage />, "/pn/pn-1");
  await screen.findByRole("heading", { name: "PN-ONE" });
  fireEvent.click(screen.getByRole("button", { name: "编辑商品资料" }));
  const dialog = await screen.findByRole("dialog", { name: "编辑商品资料" });
  fireEvent.change(within(dialog).getByLabelText("商品简介"), { target: { value: "我的简介" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /保存/ }));
  await screen.findByText("保存遇到版本冲突，你的输入仍保留");
  expect((within(dialog).getByLabelText("商品简介") as HTMLTextAreaElement).value).toBe("我的简介");
  expect(writes).toEqual([{ summary: "我的简介", expected_catalog_revision: 3 }]);
  fireEvent.change(within(dialog).getByLabelText("商品简介"), { target: { value: "继续修改后的简介" } });
  fireEvent.click(screen.getByRole("button", { name: "读取最新资料核对" }));
  const comparison = (await screen.findByText("最新资料（版本 4）", { selector: "caption" })).closest("table")!;
  expect(within(comparison).getByText("他人品牌")).toBeTruthy();
  expect(within(comparison).getByText("他人简介")).toBeTruthy();
  expect(within(comparison).getByText("参数 · 核数")).toBeTruthy();
  expect(within(comparison).getByText("好件标题")).toBeTruthy();
  expect(within(comparison).getByText("品类小类")).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "按最新版本继续编辑，保留我的改动" }));
  expect((within(dialog).getByLabelText("品牌") as HTMLInputElement).value).toBe("他人品牌");
  expect(writes).toHaveLength(1);
  fireEvent.click(within(dialog).getByRole("button", { name: /保存/ }));
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(writes[1]).toEqual({ summary: "继续修改后的简介", expected_catalog_revision: 4 });
}, 30_000);

it("人工修改记录逐字段显示中文名和前后值，未知字段保留原键", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input) => String(input).endsWith("/catalog-audit")
    ? json({ items: [
      { id: "a", field: "brand", before: "旧品牌", after: "新品牌" },
      { id: "b", field: "specs.cores", before: 16, after: 24 },
      { id: "c", field: "good_title", before: null, after: "合成好件" },
      { id: "d", field: "future_field", before: false, after: true },
    ].map((item) => ({ ...item, actor: { display_name: "合成员工" }, catalog_revision: 4, created_at: pn.updated_at })) })
    : json(pn)));
  mount(<ProductDetailPage />, "/pn/pn-1");
  fireEvent.click(await screen.findByRole("button", { name: "查看人工修改记录" }));
  const table = (await screen.findByText("最近人工修改记录", { selector: "caption" })).closest("table")!;
  expect(within(table).getByText("品牌").closest("tr")?.textContent).toContain("品牌旧品牌新品牌合成员工");
  expect(within(table).getByText("参数 · 核数").closest("tr")?.textContent).toContain("参数 · 核数16核24核");
  expect(within(table).getByText("好件标题").closest("tr")?.textContent).toContain("好件标题未填写合成好件");
  expect(within(table).getByText("future_field").closest("tr")?.textContent).toContain("future_field否是");
  expect(table.textContent).not.toContain('"旧品牌"');
});


it("页面缓存后台刷新不覆盖人工草稿和打开编辑时的资料版本", async () => {
  let reads = 0, release: ((value: Response) => void) | undefined;
  const writes: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "PATCH") { writes.push(JSON.parse(String(init.body))); return json({ detail: "商品资料已被其他人更新" }, 409); }
    if (++reads === 1) return json(pn);
    return new Promise<Response>((resolve) => { release = resolve; });
  }));
  mount(<ProductDetailPage />, "/pn/pn-1");
  await screen.findByRole("heading", { name: "PN-ONE" });
  fireEvent.click(screen.getByRole("button", { name: "编辑商品资料" }));
  const dialog = await screen.findByRole("dialog", { name: "编辑商品资料" });
  fireEvent.change(within(dialog).getByLabelText("商品简介"), { target: { value: "正在写的草稿" } });
  await act(async () => { focusManager.setFocused(false); focusManager.setFocused(true); });
  await waitFor(() => expect(release).toBeTruthy());
  await act(async () => { release!(json({ ...pn, brand: "其他人改的品牌", summary: "后台新描述", catalog_revision: 4, skus: pn.skus.map((sku) => ({ ...sku, qty_on_hand: 5, stock_revision: 2 })) })); });
  expect((within(dialog).getByLabelText("商品简介") as HTMLTextAreaElement).value).toBe("正在写的草稿");
  expect((within(dialog).getByLabelText("品牌") as HTMLInputElement).value).toBe("旧品牌");
  fireEvent.click(within(dialog).getByRole("button", { name: /保存/ }));
  await screen.findByText("保存遇到版本冲突，你的输入仍保留");
  expect(writes).toEqual([{ summary: "正在写的草稿", expected_catalog_revision: 3 }]);
  focusManager.setFocused(undefined);
}, 20_000);


it("人工保存成功后的迟到AI读取不能回退简介或下一次编辑版本", async () => {
  const writes: Record<string, unknown>[] = [];
  let server = pn;
  vi.stubGlobal("fetch", vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "PATCH") {
      const body = JSON.parse(String(init.body)); writes.push(body);
      server = { ...server, ...body, catalog_revision: 3 + writes.length };
    }
    return json(server);
  }));
  mount(<ProductDetailPage />, "/pn/pn-1");
  await screen.findByRole("heading", { name: "PN-ONE" });
  fireEvent.click(screen.getByRole("button", { name: "编辑商品资料" }));
  let dialog = await screen.findByRole("dialog", { name: "编辑商品资料" });
  fireEvent.change(within(dialog).getByLabelText("商品简介"), { target: { value: "刚刚人工保存的简介" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /保存/ }));
  await screen.findByText("本次人工修改已保存并受保护；资料完整度仍按实际缺项显示。");
  await act(async () => { expect(aiPanel.update!(pn)).toBe(true); });
  expect(screen.getByText("刚刚人工保存的简介")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "编辑商品资料" }));
  dialog = await screen.findByRole("dialog", { name: "编辑商品资料" });
  expect((within(dialog).getByLabelText("商品简介") as HTMLTextAreaElement).value).toBe("刚刚人工保存的简介");
  fireEvent.change(within(dialog).getByLabelText("品牌"), { target: { value: "新品牌" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /保存/ }));
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(writes[1]).toEqual({ brand: "新品牌", expected_catalog_revision: 4 });
}, 20_000);
