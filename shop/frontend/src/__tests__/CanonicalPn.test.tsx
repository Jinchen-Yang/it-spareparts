// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import ProductDetailPage from "../pages/ProductDetailPage";
import OriginalPhotosPage from "../pages/OriginalPhotosPage";
import { json, product } from "./export-fixtures";

vi.mock("../auth/AuthContext", () => ({ useWarehouseRole: () => null, useAuth: () => ({ user: { id: "detail-employee" } }) }));

function Location() { const current = useLocation(); return <output data-testid="location">{current.pathname}{current.search}</output>; }
beforeEach(() => { vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() }))); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
it.each(["", "/photos"])("旧PN书签%s读取到主PN后替换地址并保留好坏件，不在旧PN上继续操作", async (suffix) => {
  const mock = vi.fn(async (path: RequestInfo | URL) => String(path).includes("/runs?") ? json({ latest_job: null, runs: [], threshold: 0.7 }) : json({ ...product, images: product.images?.filter((image) => image.status === "gallery") }));
  vi.stubGlobal("fetch", mock);
  const page = <ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={[`/m/pn/old-alias${suffix}?grade=bad`]}><Location /><Routes><Route path="/m/pn/:id" element={<ProductDetailPage mobile />} /><Route path="/m/pn/:id/photos" element={<OriginalPhotosPage />} /></Routes></MemoryRouter></ConfigProvider>;
  // 原图入口先读取别名、导航后再读取主 PN；先冲刷这两轮模拟请求及渲染。
  if (suffix === "/photos") await act(async () => { render(page); });
  else render(page);
  await screen.findByRole("heading", { name: "PN-EXPORT" });
  expect(screen.getByTestId("location").textContent).toBe(`/m/pn/pn-export${suffix}?grade=bad`);
  expect(mock.mock.calls.some(([path]) => path === "/api/pn/old-alias")).toBe(true);
  expect(mock.mock.calls.some(([path]) => path === "/api/pn/pn-export")).toBe(true);
}, 30_000);

it("多次补全回写商品后只保留一张参考价卡片", async () => {
  let reads = 0, histories = 0;
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL) => {
    if (String(path).includes("/runs?")) return json({ latest_job: null, threshold: 0.7, runs: [{ id: `run-${++histories}`, job_id: "job", pn_id: product.id, attempt: 1, status: "done", threshold: 0.7, pn_revision: 1, steps: [], result: { applied_fields: ["summary"] }, models: {}, cost_tokens: 0, error: null, created_at: product.created_at, finished_at: product.updated_at }] });
    return json({ ...product, summary: `更新资料 ${++reads}` });
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={["/pn/pn-export"]}><Routes><Route path="/pn/:id" element={<ProductDetailPage />} /></Routes></MemoryRouter></ConfigProvider>);
  await screen.findByText("更新资料 2");
  expect(screen.getAllByText("历史参考价")).toHaveLength(1);
  for (const next of [3, 4, 5]) {
    fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
    await screen.findByText(`更新资料 ${next}`);
    expect(screen.getAllByText("历史参考价")).toHaveLength(1);
  }
}, 30_000);
