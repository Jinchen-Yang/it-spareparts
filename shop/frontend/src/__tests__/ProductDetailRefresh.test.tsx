// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { PageCacheProvider } from "../cache/PageCache";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import ProductDetailPage from "../pages/ProductDetailPage";
import { json, product } from "./export-fixtures";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}
function AuthenticatedDetail({ mobile }: { mobile: boolean }) {
  const auth = useAuth();
  return auth.status === "authenticated" ? <ProductDetailPage mobile={mobile} /> : null;
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it.each([false, true])("详情 PageCache 的15秒轮询只更新摘要内状态，不新增行或反复播报（手机=%s）", async (mobile) => {
  const first = deferred<Response>();
  const refresh = deferred<Response>();
  const fetcher = vi.fn().mockImplementationOnce(() => first.promise).mockImplementationOnce(() => refresh.promise);
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    if (String(input) === "/api/pn/pn-export") return fetcher();
    if (String(input) === "/api/auth/me") return json({ user: { id: "refresh-employee", role: "user", display_name: "测试员工" }, csrf_token: "offline-csrf" });
    if (String(input).includes("/runs?")) return json({ items: [], runs: [], requests: [], latest_job: null, threshold: 0.7 });
    throw new Error(`意外请求：${String(input)}`);
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}><AuthProvider><PageCacheProvider><MemoryRouter initialEntries={["/pn/pn-export"]}><Routes><Route path="/pn/:id" element={<AuthenticatedDetail mobile={mobile} />} /></Routes></MemoryRouter></PageCacheProvider></AuthProvider></ConfigProvider>);
  expect((await screen.findByText("正在加载商品…")).closest("[role=status]")).not.toBeNull();
  await act(async () => { first.resolve(json(product)); });
  const heading = await screen.findByRole("heading", { name: product.pn_display });
  const section = heading.closest("section")!;
  const rowCount = section.children.length;
  const summary = section.querySelector(".page-header .sub")!;
  expect(section.querySelector(":scope > [role=status]")).toBeNull();

  await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(section.querySelector(":scope > [role=status]")).toBeNull());
  expect(section.children.length).toBe(rowCount);
  expect(section.querySelector(".page-header .sub")).toBe(summary);
  expect(summary.textContent).toContain("更新中");
  expect(summary.querySelector("[aria-live], [role=status]")).toBeNull();

  await act(async () => { refresh.resolve(json({ ...product, brand: "已核对品牌" })); });
  await waitFor(() => expect(summary.textContent).toContain("已核对品牌"));
  expect(section.children.length).toBe(rowCount);
  expect(section.querySelector(":scope > [role=status]")).toBeNull();
});
