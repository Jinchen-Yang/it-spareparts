// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ConfigProvider } from "antd";
import RequestError from "../components/RequestError";
import CatalogTasksPage from "../pages/CatalogTasksPage";
import ProductDetailPage from "../pages/ProductDetailPage";
import { json, product } from "./export-fixtures";

vi.mock("../auth/AuthContext", () => ({ useWarehouseRole: () => null, useAuth: () => ({ user: { id: "staff" } }) }));
vi.mock("../components/PnAiPanel", () => ({ default: () => null }));
vi.mock("../components/PnGallery", () => ({ default: () => null }));
vi.mock("../components/PriceReference", () => ({ default: () => null }));
vi.mock("../components/ProductProvenance", () => ({ default: () => null }));
beforeEach(() => {
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
function mount(child: React.ReactNode, route = "/catalog-tasks") {
  return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={[route]}><Routes><Route path="/catalog-tasks" element={child} /><Route path="/pn/:id" element={child} /></Routes></MemoryRouter></ConfigProvider>);
}
it("统一错误提示只有显式提供 onRetry 时显示重试", () => {
  const retry = vi.fn();
  const view = render(<RequestError message="读取失败" />);
  expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
  view.rerender(<RequestError message="读取失败" onRetry={retry} />);
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  expect(retry).toHaveBeenCalledOnce();
});
it("资料待办列表和员工读取失败可分别重试恢复，不重放分派", async () => {
  const counts = new Map<string, number>();
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    expect(init?.method || "GET").toBe("GET");
    const path = String(input), n = (counts.get(path) || 0) + 1; counts.set(path, n);
    return n === 1 ? json({ detail: path.endsWith("assignees") ? "员工读取失败" : "待办读取失败" }, 503)
      : json(path.endsWith("assignees") ? { items: [] } : { items: [], total: 0 });
  }));
  mount(<CatalogTasksPage />);
  await screen.findByText("待办读取失败");
  await screen.findByText("员工读取失败");
  for (const button of screen.getAllByRole("button", { name: "重试" })) fireEvent.click(button);
  await waitFor(() => expect(screen.queryByText("待办读取失败")).toBeNull());
  await waitFor(() => expect(screen.queryByText("员工读取失败")).toBeNull());
  expect([...counts.values()]).toEqual([2, 2]);
});
it("商品详情与人工修改记录读取失败均可重试", async () => {
  let details = 0, audits = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    if (String(input).endsWith("catalog-audit")) return ++audits === 1 ? json({ detail: "修改记录读取失败" }, 503) : json({ items: [] });
    return ++details === 1 ? json({ detail: "详情读取失败" }, 503) : json(product);
  }));
  mount(<ProductDetailPage />, "/pn/pn-export");
  await screen.findByText("详情读取失败");
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  fireEvent.click((await screen.findByText("查看人工修改记录", { selector: "button *" })).closest("button")!);
  await screen.findByText("修改记录读取失败");
  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  await screen.findByText("暂无人工修改记录");
  expect(audits).toBe(2);
}, 15_000);
