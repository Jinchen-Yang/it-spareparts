// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import ProductListPage from "../pages/ProductListPage";
import { product, json } from "./export-fixtures";
import type { Pn } from "../api";

const stocked = product;
const zeroStock: Pn = {
  ...product, id: "pn-zero", pn_norm: "ZERO-PN", pn_display: "ZERO-PN",
  skus: product.skus.map((sku) => ({ ...sku, id: `zero-${sku.id}`, pn_id: "pn-zero", qty_on_hand: 0 })),
};
const requests: string[] = [];
const listUrls = () => requests.filter((path) => path.startsWith("/api/pn?"));

beforeEach(() => {
  requests.length = 0;
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), onchange: null })));
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.startsWith("/api/pn/suggest")) return json({ query: "", items: [] });
    if (path.startsWith("/api/pn?")) {
      requests.push(path);
      const all = new URL(path, "https://test.example").searchParams.get("stock") === "all";
      return json({ items: all ? [stocked, zeroStock] : [stocked], total: all ? 2 : 1, page: 1, page_size: 20 });
    }
    throw new Error(`未登记请求：${path}`);
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const view = (path: string) => render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={[path]}><ProductListPage /></MemoryRouter></ConfigProvider>);

it("默认只请求有库存；切换全部后带 stock 参数、显示零库存商品并可进入详情", async () => {
  view("/pn");
  expect(await screen.findByText("共 1 个有库存 PN")).toBeTruthy();
  expect((screen.getByRole("radio", { name: "有库存" }) as HTMLInputElement).checked).toBe(true);
  expect(listUrls().at(-1)).toContain("stock=in_stock");
  expect(screen.queryByRole("link", { name: "查看 ZERO-PN" })).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "全部" }));
  expect(await screen.findByText("共 2 个 PN · 含零库存")).toBeTruthy();
  expect(listUrls().at(-1)).toContain("stock=all");
  expect(screen.getByRole("link", { name: "查看 ZERO-PN" })).toBeTruthy();
}, 30_000);

it("stock=all 写在 URL 时直接进入全部视图，重置回到默认有库存", async () => {
  view("/pn?stock=all");
  expect(await screen.findByText("共 2 个 PN · 含零库存")).toBeTruthy();
  expect(listUrls().every((path) => path.includes("stock=all"))).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: /重\s*置/ }));
  expect(await screen.findByText("共 1 个有库存 PN")).toBeTruthy();
  await waitFor(() => expect(listUrls().at(-1)).toContain("stock=in_stock"));
}, 30_000);

it("默认视图空结果提示切换全部，查询与重置在有库存与全部之间保持当前范围", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.startsWith("/api/pn/suggest")) return json({ query: "", items: [] });
    if (path.startsWith("/api/pn?")) {
      requests.push(path);
      const all = new URL(path, "https://test.example").searchParams.get("stock") === "all";
      return json({ items: all ? [zeroStock] : [], total: all ? 1 : 0, page: 1, page_size: 20 });
    }
    throw new Error(`未登记请求：${path}`);
  }));
  view("/pn");
  expect(await screen.findByText("暂无有库存 PN，可切换「全部」查看零库存商品")).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: "全部" }));
  expect(await screen.findByRole("link", { name: "查看 ZERO-PN" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "查询" }));
  await waitFor(() => expect(listUrls().at(-1)).toContain("stock=all"));
}, 30_000);
