// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ConfigProvider } from "antd";
import CatalogTasksPage from "../pages/CatalogTasksPage";
import ProductDetailPage from "../pages/ProductDetailPage";
import { onUnauthorized, setCsrfToken, type Pn } from "../api";

vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "staff", display_name: "员工甲" } }) }));
vi.mock("../components/PnAiPanel", () => ({ default: () => null }));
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
  expect(await screen.findByText("核数")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "我来处理" }));
  await screen.findByText("负责人已变更，请刷新待办后重新核对");
  expect(submitted).toEqual({ expected_revision: 0, assignee_id: "staff" });
  expect(screen.getByText("核数")).toBeTruthy();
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
  fireEvent.click(await screen.findByRole("button", { name: "按最新版本继续编辑，保留我的改动" }));
  expect((within(dialog).getByLabelText("品牌") as HTMLInputElement).value).toBe("他人品牌");
  expect(writes).toHaveLength(1);
  fireEvent.click(within(dialog).getByRole("button", { name: /保存/ }));
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(writes[1]).toEqual({ summary: "继续修改后的简介", expected_catalog_revision: 4 });
}, 20_000);
