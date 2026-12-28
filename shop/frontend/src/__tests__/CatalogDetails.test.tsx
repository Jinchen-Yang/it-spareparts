// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import ProductProvenance from "../components/ProductProvenance";
import ImportArchivesPage from "../pages/ImportArchivesPage";
import ProductListPage from "../pages/ProductListPage";
import ProductDetailPage from "../pages/ProductDetailPage";
import { product, json } from "./export-fixtures";

beforeEach(() => {
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  const computed = window.getComputedStyle.bind(window); vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const view = (child: React.ReactNode) => <ConfigProvider theme={{ token: { motion: false } }}>{child}</ConfigProvider>;

it("来源显示原描述、来源坐标、冲突和独立盘点；实收空白明确保留", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input) => {
    if (String(input).endsWith("/sources")) return json({ field_sources: { brand: { source: "itsp", value: "H3C" }, "specs.容量": { source: "excel", value: "32 GB" } }, source_conflicts: { "specs.频率": [{ value: 2400, source: "excel", count: 2 }, { value: 2666, source: "excel", count: 1 }] }, excel_descriptions: [{ description: "内存-Samsung-32GB-DDR4-2666P-R", parsed: { fields: {}, conflicts: {}, unparsed: ["2666P-R"] }, sources: [{ sheet: "备件明细", row_number: 21, batch_id: "batch-1", ordered_pn: "ORDER-A", received_pn: "" }] }], itsp_snapshot: { status: "exact" } });
    return json({ items: [{ ordered_pn: "ORDER-A", received_pn: "", grade: "good", quantity: 3, batch_id: "batch-1", batch_name: "合成回收台账.xlsx" }], adjustments: [{ grade: "good", qty: -1, reason: "盘点复核" }], total_quantity: 3 });
  }));
  render(view(<ProductProvenance pnId="pn-1" revision="r1" />));
  fireEvent.click(screen.getByRole("button", { name: "查看来源明细" }));
  expect(await screen.findByText("内存-Samsung-32GB-DDR4-2666P-R")).toBeTruthy();
  expect(screen.getByText("未识别片段：2666P-R")).toBeTruthy();
  expect(screen.getByText("部分资料存在冲突，待人工核对")).toBeTruthy();
  expect(screen.getByText("实收 PN 未填写", { selector: "td" })).toBeTruthy();
  expect(screen.getByText("盘点复核")).toBeTruthy();
  expect(screen.getByText("下单／实收明细 · 有效入库 3 件")).toBeTruthy();
}, 30_000);

it("管理员档案显示无表头列、公式、缓存与数字格式", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ archive: { id: "archive-1", file_name: "合成工作簿.xlsx", file_sha256: "a".repeat(64), status: "rejected", error: "缺少模板列", sheets: [{ name: "备件明细" }] }, items: [{ sheet_name: "备件明细", row_number: 5, cells: [{ column: 20, coordinate: "T5", header: null, value: "=1+1", data_type: "f", number_format: "0.00", formula: "=1+1", cached_value: 2 }] }], total: 1, page: 1, page_size: 20 })));
  render(view(<MemoryRouter initialEntries={["/import-archives?archive=archive-1"]}><ImportArchivesPage /></MemoryRouter>));
  expect(await screen.findByText("合成工作簿.xlsx")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /expand row/i }));
  expect(await screen.findByText("无表头")).toBeTruthy();
  expect(screen.getByText("T5")).toBeTruthy(); expect(screen.getByText("0.00")).toBeTruthy();
  const table = screen.getAllByRole("table").find((item) => item.textContent?.includes("公式缓存值"))!;
  expect(within(table).getAllByText("=1+1")).toHaveLength(2);
  expect(within(table).getByText("2")).toBeTruthy();
}, 30_000);

it("列表输入后自动查询并显示描述和辅助 PN；保留完整参数不要求点击搜索", async () => {
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.startsWith("/api/pn/suggest")) return json({ query: "DDR4 32GB", items: [] });
    return json({ items: [{ ...product, summary: "Server memory 32GB", display_summary: "服务器内存 32GB", category_major: "memory", ordered_pns: ["ORDER-A", "ORDER-C"], specs: { generation: "DDR4", capacity: "32 GB", interface: "SAS" } }], total: 1 });
  });
  vi.stubGlobal("fetch", mock);
  render(view(<MemoryRouter initialEntries={["/pn"]}><ProductListPage /></MemoryRouter>));
  expect(await screen.findByText("服务器内存 32GB")).toBeTruthy();
  expect(screen.queryByText("Server memory 32GB")).toBeNull();
  expect(screen.getByText(/容量：32 GB · 接口：SAS · 代际：DDR4/)).toBeTruthy();
  expect(screen.getByText("下单 PN：ORDER-A、ORDER-C")).toBeTruthy();
  fireEvent.change(screen.getByRole("combobox", { name: "搜索商品" }), { target: { value: "DDR4 32GB" } });
  await screen.findByText("服务器内存 32GB");
  await waitFor(() => expect(mock.mock.calls.some(([url]) => String(url).startsWith("/api/pn?") && String(url).includes("q=DDR4+32GB"))).toBe(true));
}, 30_000);

it("只作为辅助下单编号的旧详情不显示零库存编辑上传入口", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ ...product, catalog_active: false })));
  render(view(<MemoryRouter initialEntries={[`/pn/${product.id}`]}><Routes><Route path="/pn/:id" element={<ProductDetailPage />} /></Routes></MemoryRouter>));
  expect(await screen.findByText("此编号作为下单 PN 使用")).toBeTruthy();
  expect(screen.getByRole("link", { name: "查看关联的实收商品" }).getAttribute("href")).toContain(`q=${product.pn_display}`);
  expect(screen.queryByRole("button", { name: "编辑商品资料" })).toBeNull();
  expect(screen.queryByRole("button", { name: "盘点改数" })).toBeNull();
}, 30_000);

it("手机切换好坏件时保留尚在输入的搜索词并继续实时查询", async () => {
  const mock = vi.fn(async (input: RequestInfo | URL) => String(input).startsWith("/api/pn/suggest") ? json({ query: "内存", items: [] }) : json({ items: [product], total: 1 }));
  vi.stubGlobal("fetch", mock);
  render(view(<MemoryRouter initialEntries={["/m/pn?grade=good"]}><ProductListPage mobile /></MemoryRouter>));
  await screen.findByRole("link", { name: `查看 ${product.pn_display}` });
  const input = screen.getByRole("combobox", { name: "搜索商品" }) as HTMLInputElement;
  fireEvent.change(input, { target: { value: "内存" } });
  fireEvent.click(screen.getByRole("radio", { name: "坏件" }));
  expect(input.value).toBe("内存");
  await waitFor(() => expect(mock.mock.calls.some(([url]) => String(url).startsWith("/api/pn?") && new URL(String(url), "https://example.invalid").searchParams.get("q") === "内存")).toBe(true));
}, 30_000);
