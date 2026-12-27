// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import { ConfigProvider } from "antd";
import { MemoryRouter, useLocation } from "react-router-dom";
import ProductListPage from "../pages/ProductListPage";
import { json, product } from "./export-fixtures";

const result = { items: [product], total: 1, page: 1, page_size: 20 };
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; }
function Location() { const location = useLocation(); return <div aria-label="当前地址">{location.pathname}{location.search}</div>; }
function view(path = "/m/pn", mobile = true) {
  return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={[path]}><ProductListPage mobile={mobile} /><Location /></MemoryRouter></ConfigProvider>);
}
beforeEach(() => {
  focusManager.setFocused(true);
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  // jsdom 的 getComputedStyle 要遍历 AntD cssinjs 注入的全部样式表，抽屉打开后每次 getByRole 的可见性判断都很慢（单用例 24–36s）。
  // 改为只读内联样式，并把 AntD 以 *-hidden 类隐藏的节点（如关闭后的抽屉 ant-drawer-content-wrapper-hidden）视为 display:none；
  // 可见性判断仍然生效，本文件不断言任何样式表计算值。
  // 注意：此桩只看得到元素内联样式和 *-hidden 类；样式表规则（CSS 类、媒体查询）造成的隐藏它看不到。新增依赖样式表可见性的断言时，须去掉此桩或改用真实 getComputedStyle。
  const hiddenStyle = document.createElement("div").style;
  hiddenStyle.display = "none";
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) =>
    Array.from(element.classList).some((name) => name.endsWith("-hidden")) ? hiddenStyle : (element as HTMLElement).style);
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    if (String(input).startsWith("/api/pn/suggest")) return json({ items: [] });
    if (String(input).startsWith("/api/pn?")) return json(result);
    throw new Error(`未登记请求：${input}`);
  }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); focusManager.setFocused(undefined); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("列表 15 秒后台刷新保留摘要和结果行，不插入额外行或读屏播报", async () => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  const refreshed = deferred<Response>();
  const fetcher = vi.fn().mockResolvedValueOnce(json(result)).mockImplementationOnce(() => refreshed.promise);
  vi.stubGlobal("fetch", fetcher);
  view("/pn", false);
  expect(screen.getByRole("status").textContent).toContain("正在加载商品");
  const link = await screen.findByRole("link", { name: "查看 PN-EXPORT" });
  const section = screen.getByRole("region", { name: "商品列表" });
  const summary = screen.getByText("共 1 个有库存 PN").parentElement;
  const rows = Array.from(section.children);
  await act(async () => { await vi.advanceTimersByTimeAsync(14_999); });
  expect(fetcher).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  expect(screen.queryByRole("status")).toBeNull();
  expect(Array.from(section.children)).toEqual(rows);
  expect(screen.getByText("共 1 个有库存 PN").parentElement).toBe(summary);
  expect(screen.getByRole("link", { name: "查看 PN-EXPORT" })).toBe(link);
  await act(async () => { refreshed.resolve(json(result)); });
  await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
}, 30_000);

it("刷新后的 URL 恢复筛选与 Tag，逐项移除只清除对应条件并回到第一页", async () => {
  const opened = view("/m/pn?q=测试&grade=bad&category=网卡&fill_status=confirmed&missing_image=true&stock=all&page=2");
  await screen.findByRole("link", { name: "查看 PN-EXPORT" });
  expect(screen.getByRole("button", { name: "筛选（已选 4 项）" })).toBeTruthy();
  const tags = screen.getByRole("group", { name: "已选筛选条件" });
  expect(within(tags).getAllByRole("button")).toHaveLength(4);
  fireEvent.click(screen.getByRole("button", { name: "筛选（已选 4 项）" }));
  const drawer = await screen.findByRole("dialog", { name: "筛选商品" });
  expect((within(drawer).getByRole("textbox", { name: "品类" }) as HTMLInputElement).value).toBe("网卡");
  expect(within(drawer).getByText("已确认")).toBeTruthy();
  expect((within(drawer).getByRole("checkbox", { name: "仅看缺图" }) as HTMLInputElement).checked).toBe(true);
  expect((within(drawer).getByRole("radio", { name: "全部" }) as HTMLInputElement).checked).toBe(true);
  fireEvent.click(within(drawer).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "筛选商品" })).toBeNull());

  fireEvent.click(within(tags).getByRole("button", { name: "移除品类：网卡" }));
  expect(screen.getByRole("button", { name: "筛选（已选 3 项）" })).toBeTruthy();
  const remaining = new URLSearchParams(screen.getByLabelText("当前地址").textContent!.split("?")[1]);
  expect(Object.fromEntries(remaining)).toEqual({ q: "测试", grade: "bad", fill_status: "confirmed", missing_image: "true", stock: "all" });
  const restoredPath = screen.getByLabelText("当前地址").textContent!;
  opened.unmount();
  view(restoredPath);
  await screen.findByRole("link", { name: "查看 PN-EXPORT" });
  expect(screen.getByRole("button", { name: "筛选（已选 3 项）" })).toBeTruthy();
  expect((screen.getByRole("combobox", { name: "搜索商品" }) as HTMLInputElement).value).toBe("测试");
  expect((screen.getByRole("radio", { name: "坏件" }) as HTMLInputElement).checked).toBe(true);
  for (const name of ["移除补全状态：已确认", "移除仅看缺图", "移除库存：全部"]) {
    fireEvent.click(screen.getByRole("button", { name }));
  }
  expect(screen.getByRole("button", { name: "筛选（已选 0 项）" })).toBeTruthy();
  expect(screen.queryByRole("group", { name: "已选筛选条件" })).toBeNull();
  const cleared = new URLSearchParams(screen.getByLabelText("当前地址").textContent!.split("?")[1]);
  expect(Object.fromEntries(cleared)).toEqual({ q: "测试", grade: "bad" });
}, 60_000);

it("手机筛选放入底部抽屉，应用后保留搜索和好坏件并写入 URL", async () => {
  view("/m/pn?q=测试&grade=bad");
  await screen.findByRole("link", { name: "查看 PN-EXPORT" });
  expect(screen.queryByRole("textbox", { name: "品类" })).toBeNull();
  expect(screen.queryByRole("radio", { name: "全部" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "筛选（已选 0 项）" }));
  const drawer = await screen.findByRole("dialog", { name: "筛选商品" });
  fireEvent.change(within(drawer).getByRole("textbox", { name: "品类" }), { target: { value: "网卡" } });
  fireEvent.click(within(drawer).getByRole("checkbox", { name: "仅看缺图" }));
  fireEvent.click(within(drawer).getByRole("radio", { name: "全部" }));
  fireEvent.click(within(drawer).getByRole("button", { name: "应用筛选" }));
  expect(await screen.findByRole("button", { name: "筛选（已选 3 项）" }, { timeout: 10_000 })).toBeTruthy();
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "筛选商品" })).toBeNull());
  const params = new URLSearchParams(screen.getByLabelText("当前地址").textContent!.split("?")[1]);
  expect(Object.fromEntries(params)).toEqual({ q: "测试", category: "网卡", missing_image: "true", stock: "all", grade: "bad" });
  expect(screen.getByRole("combobox", { name: "搜索商品" }).getAttribute("value")).toBe("测试");
  const summary = (await screen.findByText("共 1 个 PN · 含零库存")).closest(".list-summary")!;
  expect((within(summary as HTMLElement).getByRole("radio", { name: "坏件" }) as HTMLInputElement).checked).toBe(true);
}, 60_000);

it("手机列表加载中与加载失败时仍可切换好坏件", async () => {
  const pending = deferred<Response>();
  const fetcher = vi.fn().mockImplementationOnce(() => pending.promise).mockResolvedValue(new Response(JSON.stringify({ detail: "服务暂不可用" }), { status: 503, headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", fetcher);
  view("/m/pn?grade=good");
  expect(screen.getByRole("status").textContent).toContain("正在加载商品");
  fireEvent.click(screen.getByText("坏件"));
  await waitFor(() => expect(new URLSearchParams(screen.getByLabelText("当前地址").textContent!.split("?")[1]).get("grade")).toBe("bad"));
  await act(async () => { pending.resolve(new Response(JSON.stringify({ detail: "服务暂不可用" }), { status: 503, headers: { "Content-Type": "application/json" } })); });
  await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  fireEvent.click(screen.getByText("好件"));
  await waitFor(() => expect(new URLSearchParams(screen.getByLabelText("当前地址").textContent!.split("?")[1]).get("grade")).toBe("good"));
}, 30_000);

it("手机筛选按钮显示短标签与计数，应用与重置固定在抽屉底栏", async () => {
  view("/m/pn?category=网卡&missing_image=true");
  await screen.findByRole("link", { name: "查看 PN-EXPORT" });
  const button = screen.getByRole("button", { name: "筛选（已选 2 项）" });
  expect(button.textContent).toBe("筛选2");
  fireEvent.click(button);
  const drawer = await screen.findByRole("dialog", { name: "筛选商品" });
  const footer = drawer.querySelector(".ant-drawer-footer")!;
  expect(within(footer as HTMLElement).getByRole("button", { name: "应用筛选" })).toBeTruthy();
  expect(within(footer as HTMLElement).getByRole("button", { name: /^重\s?置$/ })).toBeTruthy();
  expect(drawer.querySelector(".ant-drawer-body .mobile-product-filter-actions")).toBeNull();
}, 30_000);
