// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import { ConfigProvider } from "antd";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { setCsrfToken } from "../api";
import type { XgjInventoryItem } from "../api/xgj-listings";
import { PageCacheProvider } from "../cache/PageCache";
import XgjInventoryPage from "../pages/XgjInventoryPage";

const item: XgjInventoryItem = {
  sku_id: "sku-a",
  pn_id: "part-a",
  pn: "MZ7LH960",
  quality: "good",
  description: "480G SATA 企业级",
  listing_description: "好件 · MZ7LH960\n480G SATA 企业级",
  stock: 9,
  images: [{ id: "photo-a", url: "/photo-a.webp" }],
  category_id: "680108",
  category_locked: false,
  listing_id: null,
  listing_revision: null,
  publish_mode: "create",
  state: "unlisted",
  quantity: null,
  price: 1999,
  error: null,
};

// jsdom 反复遍历 AntD 样式表较慢。此处只验证交互，文本框自动测高沿用默认内边距。
const textareaStyle = window.getComputedStyle(document.createElement("textarea"));
beforeEach(() => {
  const hidden = document.createElement("div").style;
  hidden.display = "none";
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) =>
    Array.from(element.classList).some((name) => name.endsWith("-hidden")) ? hidden :
      element instanceof HTMLTextAreaElement ? textareaStyle : (element as HTMLElement).style);
  setCsrfToken("synthetic");
  vi.stubGlobal("matchMedia", vi.fn((media: string) => ({
    matches: false, media, onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })));
});

afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  setCsrfToken(null);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function openInventory(snapshot: XgjInventoryItem | XgjInventoryItem[], enabled = true,
  failure?: (sku: string) => Response | undefined | Promise<Response | undefined>, navigation = false,
  reference?: (url: string, signal?: AbortSignal | null) => Response | Promise<Response>) {
  const writes: { path: string; body: unknown }[] = [];
  let current = Array.isArray(snapshot) ? [...snapshot] : [snapshot];
  let readResponse: Response | undefined;
  vi.stubGlobal("fetch", vi.fn(async (url: string, options: RequestInit) => {
    if (url.endsWith("/price-ref") && reference) return reference(url, options.signal);
    if (url === "/api/cycle-sell/categories") return Response.json({ items: [
      { id: "680108", name: "固态硬盘" }, { id: "901", name: "内存" }, { id: "902", name: "内存" },
    ] });
    if (url.startsWith("/api/cycle-sell/inventory?")) return readResponse?.clone() ?? Response.json({ items: current, total: current.length, enabled });
    if (options.method === "POST" && url.startsWith("/api/cycle-sell/inventory/")) {
      const sku = url.split("/").at(-2) ?? "";
      const body = typeof options.body === "string" ? JSON.parse(options.body) : null;
      writes.push({ path: url, body });
      const fault = await failure?.(sku);
      if (fault) return fault;
      if (body?.expected_revision !== current.find((row) => row.sku_id === sku)?.listing_revision) {
        return Response.json({ detail: "挂牌状态已变化，请重新确认" }, { status: 409 });
      }
      current = current.map((row) => row.sku_id === sku ? { ...row, state: "queued" } : row);
      return Response.json({ job_id: `job-${sku}`, status: "queued" }, { status: 202 });
    }
    throw new Error(`未登记请求 ${url}`);
  }));

  render(<MemoryRouter initialEntries={["/xgj-inventory"]}><ConfigProvider theme={{ token: { motion: false } }}>
    {navigation ? <PageCacheProvider><Routes>
      <Route path="/xgj-inventory" element={<XgjInventoryPage />} />
      <Route path="/pn/:id" element={<Link to="/xgj-inventory">返回库存上架</Link>} />
    </Routes></PageCacheProvider> : <XgjInventoryPage />}
  </ConfigProvider></MemoryRouter>);
  return {
    writes,
    setSnapshot: (next: XgjInventoryItem | XgjInventoryItem[]) => { current = Array.isArray(next) ? [...next] : [next]; },
    setReadResponse: (response?: Response) => { readResponse = response; },
  };
}

it("从库存提交确认后的上架任务，金额转换为整数分", async () => {
  const { writes } = openInventory(item);
  expect(await screen.findByText("480G SATA 企业级")).toBeTruthy();
  expect(screen.getByRole("img", { name: "MZ7LH960 商品图 1" })).toBeTruthy();
  expect(screen.getByText("在手 9 件")).toBeTruthy();
  fireEvent.change(screen.getByRole("spinbutton", { name: "上架数量" }), { target: { value: "2" } });
  fireEvent.change(screen.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "28.65" } });
  const publish = screen.getByRole("button", { name: /^上\s*架$/ });
  await waitFor(() => expect((publish as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(publish);
  expect(writes).toEqual([]);
  fireEvent.click(await screen.findByRole("button", { name: "确认上架" }));
  expect(await screen.findByText("等待执行")).toBeTruthy();
  expect(writes).toEqual([{ path: "/api/cycle-sell/inventory/sku-a/publish", body: { quantity: 2, price: 2865, category_id: "680108", mode: "create", expected_revision: null } }]);
}, 30_000);

it.each([
  { reason: "零库存", stock: 0, legacy_conflict: false },
  { reason: "存在历史挂牌冲突", stock: 9, legacy_conflict: true },
])("已在售且$reason的商品仍能提交下架", async ({ stock, legacy_conflict }) => {
  const { writes } = openInventory({ ...item, state: "published", category_locked: true, stock, legacy_conflict, listing_id: "listing-a", listing_revision: "revision-a", publish_mode: "update", quantity: 3 });
  expect(await screen.findByText("在售")).toBeTruthy();
  expect((screen.getByRole("button", { name: "更新挂牌" }) as HTMLButtonElement).disabled).toBe(legacy_conflict);
  fireEvent.click(screen.getByRole("button", { name: /^下\s*架$/ }));
  fireEvent.click(await screen.findByRole("button", { name: "确认下架" }));
  expect(await screen.findByText("等待执行")).toBeTruthy();
  expect(writes).toEqual([{ path: "/api/cycle-sell/inventory/sku-a/delist", body: { expected_revision: "revision-a" } }]);
}, 30_000);

it("服务关闭时保留库存浏览并禁用上架", async () => {
  const { writes } = openInventory(item, false);
  expect(await screen.findByText("闲管家上架服务尚未启用")).toBeTruthy();
  fireEvent.click(screen.getByRole("checkbox", { name: "全选本页" }));
  expect(screen.getByText("本页已选 1 项")).toBeTruthy();
  const description = screen.getByRole("textbox", { name: "商品简介" });
  fireEvent.change(description, { target: { value: "本地预览的上架简介" } });
  expect((description as HTMLTextAreaElement).value).toBe("本地预览的上架简介");
  expect((screen.getByRole("button", { name: /^上\s*架$/ }) as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "批量上架" }) as HTMLButtonElement).disabled).toBe(true);
  expect(writes).toEqual([]);
}, 30_000);

it("按需读取店铺在售，并按店铺列表分页", async () => {
  const storePages: string[] = [];
  let resolveShops!: (value: Response) => void;
  const shops = new Promise<Response>(resolve => { resolveShops = resolve; });
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url === "/api/cycle-sell/shops") return shops;
    if (url === "/api/cycle-sell/categories") return Response.json({ items: [] });
    if (url.startsWith("/api/cycle-sell/inventory?")) {
      return Response.json({ items: [], total: 0, enabled: true });
    }
    if (url.startsWith("/api/cycle-sell/store-listings?")) {
      const page = new URL(url, "https://shop.example").searchParams.get("page");
      storePages.push(page ?? "");
      return Response.json({
        items: [{
          product_id: `product-${page}`,
          item_id: `item-${page}`,
          title: `在售服务器 ${page}`,
          price: 159999,
          quantity: 3,
          image_url: null,
        }],
        total: 21,
        shop: "shopA",
      });
    }
    throw new Error(`未登记请求 ${url}`);
  }));
  render(<MemoryRouter><ConfigProvider theme={{ token: { motion: false } }}>
    <XgjInventoryPage />
  </ConfigProvider></MemoryRouter>);

  expect(await screen.findByText("没有符合条件的库存")).toBeTruthy();
  expect(storePages).toEqual([]);
  fireEvent.click(screen.getByRole("tab", { name: "店铺在售" }));
  expect(await screen.findByText("在售服务器 1")).toBeTruthy();
  expect(document.body.textContent).not.toContain("shopA");
  resolveShops(Response.json({ items: [
    { login: "shopA", name: "京广回收服务器", default: true, enabled: true, valid: true },
    { login: "shopB", name: "二店", default: false, enabled: true, valid: true },
  ] }));
  expect(await screen.findByText("京广回收服务器 · 在售 21 件商品")).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/shopA|shopB/);
  expect(screen.getByText("¥ 1599.99")).toBeTruthy();
  expect(screen.getByText("库存 3 件")).toBeTruthy();
  fireEvent.click(screen.getByTitle("2"));
  expect(await screen.findByText("在售服务器 2")).toBeTruthy();
  expect(storePages).toEqual(["1", "2"]);
}, 30_000);

it("仅改价时提交挂牌版本，确认文案只显示新单价", async () => {
  const { writes } = openInventory({ ...item, state: "published", category_locked: true, stock: 1, listing_id: "listing-a", listing_revision: "revision-a", publish_mode: "update", quantity: 3 });
  expect(await screen.findByText("在售")).toBeTruthy();
  fireEvent.change(screen.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "28.65" } });
  const update = screen.getByRole("button", { name: "更新挂牌" });
  await waitFor(() => expect((update as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(update);
  expect(await screen.findByText("新单价 ¥ 28.65 / 件")).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "确认更新挂牌" }));
  expect(await screen.findByText("等待执行")).toBeTruthy();
  expect(writes).toEqual([{ path: "/api/cycle-sell/inventory/sku-a/publish", body: {
    quantity: 3, price: 2865, category_id: "680108", mode: "update", expected_revision: "revision-a",
  } }]);
}, 30_000);

it("确认更新期间后台变为已下架时，保留原确认文案和请求版本", async () => {
  const published: XgjInventoryItem = {
    ...item, state: "published", category_locked: true, listing_id: "listing-a",
    listing_revision: "revision-a", publish_mode: "update", quantity: 3,
  };
  const { writes, setSnapshot } = openInventory(published);
  expect(await screen.findByText("在售")).toBeTruthy();
  fireEvent.change(screen.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "28.65" } });
  fireEvent.click(screen.getByRole("button", { name: "更新挂牌" }));
  expect(await screen.findByText("新单价 ¥ 28.65 / 件")).toBeTruthy();

  setSnapshot({ ...published, state: "offline", listing_revision: "revision-b", publish_mode: "relist", quantity: 2 });
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  expect(await screen.findByText("已下架")).toBeTruthy();
  expect(screen.getByText("确认更新闲鱼挂牌？")).toBeTruthy();
  expect(screen.getByText("新单价 ¥ 28.65 / 件")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "确认更新挂牌" }));
  expect(await screen.findByText("挂牌状态已变化，请重新确认")).toBeTruthy();
  expect(writes).toEqual([{ path: "/api/cycle-sell/inventory/sku-a/publish", body: {
    quantity: 3, price: 2865, category_id: "680108", mode: "update", expected_revision: "revision-a",
  } }]);
}, 30_000);

it("编辑期间挂牌版本变化后保留草稿，载入最新值后才可提交", async () => {
  const published: XgjInventoryItem = {
    ...item, state: "published", category_locked: true, listing_id: "listing-a",
    listing_revision: "revision-a", publish_mode: "update", quantity: 3,
  };
  const { writes, setSnapshot } = openInventory(published);
  expect(await screen.findByText("在售")).toBeTruthy();
  const price = screen.getByRole("spinbutton", { name: "单价（元）" }) as HTMLInputElement;
  const quantity = screen.getByRole("spinbutton", { name: "上架数量" }) as HTMLInputElement;
  const update = screen.getByRole("button", { name: "更新挂牌" }) as HTMLButtonElement;
  fireEvent.change(price, { target: { value: "28.65" } });
  expect(update.disabled).toBe(false);

  setSnapshot({ ...published, listing_revision: "revision-b", price: 2449, quantity: 2 });
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  expect(await screen.findByText("挂牌已变化。载入最新值后可重新编辑，当前草稿会被替换。")).toBeTruthy();
  expect(price.value).toBe("28.65");
  expect(quantity.value).toBe("3");
  expect(update.disabled).toBe(true);
  fireEvent.click(update);
  expect(screen.queryByRole("button", { name: "确认更新挂牌" })).toBeNull();
  expect(writes).toEqual([]);

  fireEvent.click(screen.getByRole("button", { name: "载入最新值" }));
  expect(price.value).toBe("24.49");
  expect(quantity.value).toBe("2");
  expect(price.disabled).toBe(false);

  fireEvent.change(price, { target: { value: "27.35" } });
  fireEvent.click(update);
  expect(await screen.findByText("新单价 ¥ 27.35 / 件")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "确认更新挂牌" }));
  expect(await screen.findByText("等待执行")).toBeTruthy();
  expect(writes).toEqual([{ path: "/api/cycle-sell/inventory/sku-a/publish", body: {
    quantity: 2, price: 2735, category_id: "680108", mode: "update", expected_revision: "revision-b",
  } }]);
}, 30_000);

it("首次上架提交人工修改的简介全文", async () => {
  const { writes } = openInventory(item);
  const description = await screen.findByRole("textbox", { name: "商品简介" });
  expect((description as HTMLTextAreaElement).value).toBe(item.listing_description);
  fireEvent.change(description, { target: { value: "样品实拍，适用于原厂阵列。" } });
  const publish = screen.getByRole("button", { name: /^上\s*架$/ });
  await waitFor(() => expect((publish as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(publish);
  expect(within(await screen.findByRole("dialog")).getByText("样品实拍，适用于原厂阵列。")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "确认上架" }));
  await screen.findByText("等待执行");
  expect(writes[0]).toEqual({ path: "/api/cycle-sell/inventory/sku-a/publish", body: {
    quantity: 1, price: 1999, category_id: "680108", mode: "create", expected_revision: null,
    description: "样品实拍，适用于原厂阵列。",
  } });
}, 30_000);

it("保存已有挂牌的简介不会提交未确认的价量草稿", async () => {
  const published: XgjInventoryItem = { ...item, state: "published", category_locked: true,
    listing_id: "listing-a", listing_revision: "revision-a", publish_mode: "update", quantity: 3 };
  const { writes, setSnapshot } = openInventory(published);
  fireEvent.change(await screen.findByRole("textbox", { name: "商品简介" }), { target: { value: "实拍商品，质保一个月。" } });
  fireEvent.change(screen.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "28.65" } });
  fireEvent.click(screen.getByRole("button", { name: "保存简介" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认提交简介" }));
  await screen.findByText("等待执行");
  expect(writes).toEqual([{ path: "/api/cycle-sell/inventory/sku-a/description", body: {
    description: "实拍商品，质保一个月。", expected_revision: "revision-a",
  } }]);
  setSnapshot({ ...published, listing_revision: "revision-b", error: "上游没有确认商品简介" });
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  expect(await screen.findByText("上游没有确认商品简介")).toBeTruthy();
  expect((screen.getByRole("textbox", { name: "商品简介" }) as HTMLTextAreaElement).value).toBe("实拍商品，质保一个月。");
  fireEvent.click(screen.getByRole("button", { name: "核对最新值并保留草稿" }));
  expect((screen.getByRole("button", { name: "保存简介" }) as HTMLButtonElement).disabled).toBe(false);
  expect((screen.getByRole("spinbutton", { name: "单价（元）" }) as HTMLInputElement).value).toBe("28.65");
}, 30_000);

it("批量上架逐项提交，仅执行可上架商品并保留失败的简介", async () => {
  const { writes } = openInventory([
    item,
    { ...item, sku_id: "sku-b", pn: "SECOND-PN" },
    { ...item, sku_id: "sku-c", pn: "LIVE-PN", state: "published", category_locked: true, listing_id: "listing-c",
      listing_revision: "revision-c", publish_mode: "update", quantity: 2 },
  ], true, (sku) => sku === "sku-b" ? Response.json({ detail: "在手量已变化" }, { status: 409 }) : undefined);
  const failedRow = await screen.findByRole("article", { name: "SECOND-PN 好件" });
  fireEvent.change(within(failedRow).getByRole("textbox", { name: "商品简介" }), { target: { value: "独立编辑的简介文本" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "全选本页" }));
  const publish = screen.getByRole("button", { name: "批量上架" });
  await waitFor(() => expect((publish as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(publish);
  expect(writes).toEqual([]);
  expect(within(await screen.findByRole("dialog")).getByText(/另有 1 项/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "确认批量上架" }));
  expect(await screen.findByText(/已提交 1 项/)).toBeTruthy();
  expect(await screen.findByText(/SECOND-PN.*在手量已变化/)).toBeTruthy();
  expect(writes.map(({ path }) => path)).toEqual(["/api/cycle-sell/inventory/sku-a/publish", "/api/cycle-sell/inventory/sku-b/publish"]);
  expect((within(failedRow).getByRole("textbox", { name: "商品简介" }) as HTMLTextAreaElement).value).toBe("独立编辑的简介文本");
}, 30_000);

it.each(["连接中断", "HTTP 408"])("批量下架遇到%s时区分结果未知和未发送", async (failure) => {
  const published: XgjInventoryItem = { ...item, state: "published", listing_id: "listing-a", listing_revision: "revision-a", publish_mode: "update" };
  const { writes, setReadResponse } = openInventory([published, { ...published, pn: "SECOND-PN", sku_id: "sku-b" }], true, () => {
    if (failure === "HTTP 408") return Response.json({ detail: "请求超时" }, { status: 408 });
    throw new TypeError("socket closed");
  });
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  fireEvent.click(screen.getByRole("button", { name: "批量下架" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认批量下架" }));
  expect(await screen.findByText(/MZ7LH960.*结果未知/)).toBeTruthy();
  expect(await screen.findByText(/SECOND-PN.*未提交/)).toBeTruthy();
  expect(writes).toEqual([{ path: "/api/cycle-sell/inventory/sku-a/delist", body: { expected_revision: "revision-a" } }]);
  const reload = screen.getByRole("button", { name: /^刷\s*新$/ }) as HTMLButtonElement;
  const first = within(screen.getByRole("article", { name: "MZ7LH960 好件" }));
  const delist = first.getByRole("button", { name: /^下\s*架$/ }) as HTMLButtonElement;
  await waitFor(() => expect(reload.disabled).toBe(false));
  setReadResponse(Response.json({ detail: "回读库存失败" }, { status: 503 }));
  fireEvent.click(reload);
  expect(await screen.findByText("回读库存失败")).toBeTruthy();
  expect(first.getByText("提交结果未知，请刷新核对后再操作")).toBeTruthy();
  expect(delist.disabled).toBe(true);
  setReadResponse();
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  await waitFor(() => expect(screen.queryByText("回读库存失败")).toBeNull());
  expect(delist.disabled).toBe(true);
  fireEvent.click(reload);
  await waitFor(() => expect(delist.disabled).toBe(false));
}, 30_000);

it("待确认批量操作遇到后台挂牌状态变化时要求重新确认", async () => {
  const { writes, setSnapshot } = openInventory(item);
  const select = await screen.findByRole("checkbox", { name: "全选本页" });
  fireEvent.click(select);
  const publish = screen.getByRole("button", { name: "批量上架" });
  await waitFor(() => expect((publish as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(publish);
  const approve = await screen.findByRole("button", { name: "确认批量上架" }) as HTMLButtonElement;
  setSnapshot({ ...item, listing_revision: "concurrent-revision", category_locked: true, state: "offline", publish_mode: "relist" });
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  await waitFor(() => expect(approve.disabled).toBe(true));
  expect(screen.getByText("库存或挂牌信息已变化，请取消后重新确认")).toBeTruthy();
  expect(writes).toEqual([]);
}, 30_000);

it("批量提交期间不切换当前页的商品链接或在售页签", async () => {
  let finish: (value?: Response) => void = () => undefined;
  const pending = new Promise<Response | undefined>((resolve) => { finish = resolve; });
  const { writes } = openInventory(item, true, () => pending, true);
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  const publish = screen.getByRole("button", { name: "批量上架" }) as HTMLButtonElement;
  await waitFor(() => expect(publish.disabled).toBe(false));
  fireEvent.click(publish);
  fireEvent.click(await screen.findByRole("button", { name: "确认批量上架" }));
  await waitFor(() => expect(writes).toHaveLength(1));
  fireEvent.click(screen.getByRole("link", { name: "MZ7LH960" }));
  fireEvent.click(screen.getByRole("tab", { name: "店铺在售" }));
  expect(screen.getByRole("tab", { name: "商城库存" }).getAttribute("aria-selected")).toBe("true");
  expect(screen.queryByRole("link", { name: "返回库存上架" })).toBeNull();
  finish();
  expect(await screen.findByText(/已提交 1 项/)).toBeTruthy();
}, 30_000);

it("在同一登录会话从商品详情回来时保留简介和单价草稿", async () => {
  openInventory(item, true, undefined, true);
  const input = await screen.findByRole("textbox", { name: "商品简介" });
  fireEvent.change(input, { target: { value: "返回后应保留的简介" } });
  fireEvent.change(screen.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "28.65" } });
  fireEvent.click(screen.getByRole("link", { name: "MZ7LH960" }));
  fireEvent.click(await screen.findByRole("link", { name: "返回库存上架" }));
  expect((await screen.findByRole("textbox", { name: "商品简介" }) as HTMLTextAreaElement).value).toBe("返回后应保留的简介");
  expect((screen.getByRole("spinbutton", { name: "单价（元）" }) as HTMLInputElement).value).toBe("28.65");
}, 30_000);

const available: XgjInventoryItem = {
  ...item, sku_id: "00000000-0000-4000-8000-000000000001", title: "固态硬盘 好件",
  stock_known: true, stock: 4, on_hand: 9, content_revision: "a".repeat(64),
  listing_description: "好件可售，按照片发货。",
};
const damaged: XgjInventoryItem = {
  ...available, sku_id: "00000000-0000-4000-8000-000000000002", title: "固态硬盘 坏件",
  quality: "bad", listing_description: "坏件，仅供维修参考。", price: 555, stock: 2, on_hand: 2,
  content_revision: "b".repeat(64),
};

function openWarehouse(rows: XgjInventoryItem[], warehouseEnabled = true, shops?: { login: string; name: string; is_pro?: boolean | null }[],
  reference?: (url: string) => Promise<Response>) {
  const posts: { request_id: string; items: { sku_id: string; action: string; payload: unknown }[] }[] = [];
  const reads: string[] = [];
  const inventoryUrls: string[] = [];
  const results = new Map<string, unknown>();
  const modes = { interrupt: false, drop: false, rejectLast: false, legacy: false, allPages: undefined as Promise<void> | undefined };
  const path = "/api/cycle-sell/inventory/batches";
  vi.stubGlobal("fetch", vi.fn(async (url: string, options: RequestInit) => {
    if (url.endsWith("/price-ref") && reference) return reference(url);
    if (url === "/api/cycle-sell/categories") return Response.json({ items: [{ id: "680108", name: "固态硬盘" }] });
    if (url.startsWith("/api/cycle-sell/inventory?")) {
      inventoryUrls.push(url);
      const params = new URL(url, "https://example.org").searchParams;
      const start = (Number(params.get("page")) - 1) * Number(params.get("page_size"));
      const data = params.get("page_size") === "20" ? rows.slice(start, start + 2) : rows.slice(start, start + 50);
      const response = Response.json({ items: data, total: rows.length, enabled: true, shops, warehouse_enabled: warehouseEnabled });
      if (params.get("page_size") === "50") await modes.allPages;
      return response;
    }
    if (url === path && options.method === "POST") {
      const body = JSON.parse(String(options.body));
      posts.push(body);
      const posted = posts.at(-1)!;
      if (!modes.drop) results.set(posted.request_id, {
        request_id: posted.request_id, created_at: "2026-01-01T00:00:00Z",
        items: posted.items.map(({ sku_id, action, payload }, i) => {
          const rejected = modes.rejectLast && i === posted.items.length - 1;
          const product = rows.find((row) => row.sku_id === sku_id)!;
          const shop = (payload as { shop?: string } | undefined)?.shop ?? null;
          return { sku_id, shop: modes.legacy ? null : shop, action, pn: product.pn, quality: product.quality,
            job_id: rejected ? null : "job-" + i, status: rejected ? "rejected" : "queued", awaiting_readback: false,
            error: rejected ? "批次版本冲突" : null };
        }),
      });
      if (modes.interrupt) throw new TypeError("socket closed");
      return Response.json(results.get(posted.request_id), { status: 202 });
    }
    if (url === path + "?limit=10") return Response.json({ items: Array.from(results.values()) });
    if (url.startsWith(path + "/")) {
      const id = url.slice(path.length + 1);
      reads.push(id);
      return results.has(id) ? Response.json(results.get(id)) : Response.json({ detail: "批次不存在" }, { status: 404 });
    }
    throw new Error("未知请求 " + url);
  }));
  const mount = () => render(<MemoryRouter initialEntries={["/xgj-inventory?q=MZ7LH960"]}><ConfigProvider theme={{ token: { motion: false } }}>
    <XgjInventoryPage />
  </ConfigProvider></MemoryRouter>);
  const view = mount();
  return { posts, reads, inventoryUrls, modes, results, remount: () => { view.unmount(); mount(); } };
}

async function confirmSelected() {
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  const publish = screen.getByRole("button", { name: "批量上架" }) as HTMLButtonElement;
  await waitFor(() => expect(publish.disabled).toBe(false));
  fireEvent.click(publish);
  return await screen.findByRole("button", { name: "确认批量上架" });
}

it("独立库存按可售数量和各档价格预填，未知不发帖，仍可下架", async () => {
  const unknown = { ...damaged, stock_known: false, stock: 0, on_hand: null, publish_blocked: "库存服务暂不可用",
    state: "published" as const, category_locked: true, listing_revision: "current", publish_mode: "update" as const };
  const { posts } = openWarehouse([available, unknown]);
  const good = within(await screen.findByRole("article", { name: "MZ7LH960 好件" }));
  expect((screen.getByLabelText("搜索库存") as HTMLInputElement).value).toBe("MZ7LH960");
  expect(good.getByRole("link", { name: "维护库存、图文和默认价" }).getAttribute("href")).toBe("/warehouse?q=MZ7LH960");
  expect(good.getByText("可售 4 件（参考）")).toBeTruthy();
  expect(good.getByText("在手 9 件")).toBeTruthy();
  expect((good.getByRole("spinbutton", { name: "上架数量" }) as HTMLInputElement).value).toBe("4");
  const bad = within(screen.getByRole("article", { name: "MZ7LH960 坏件" }));
  expect(bad.getByText("可售库存未知（参考）")).toBeTruthy();
  expect(bad.getByText("库存服务暂不可用")).toBeTruthy();
  expect((bad.getByRole("button", { name: "更新挂牌" }) as HTMLButtonElement).disabled).toBe(true);
  expect((bad.getByRole("button", { name: /^下\s*架$/ }) as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(bad.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", { name: "批量下架" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认批量下架" }));
  await screen.findByText("已排队");
  expect(posts[0].items).toEqual([{ sku_id: damaged.sku_id, action: "delist", payload: { expected_revision: "current" } }]);
}, 30_000);

it("跨页选择保留两档草稿和版本，单个请求提交，已入队和拒绝可以关页回查", async () => {
  const rows = [
    available,
    { ...damaged, pn: "BLOCKED", stock_known: false, publish_blocked: "需要仓库绑定", sku_id: "blocked" },
    ...Array.from({ length: 18 }, (_, i) => ({ ...available, sku_id: "other-" + i })),
    damaged,
  ];
  const { posts, modes, remount } = openWarehouse(rows);
  modes.rejectLast = true;
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  fireEvent.click(screen.getByTitle("2"));
  const bad = within(await screen.findByRole("article", { name: "MZ7LH960 坏件" }));
  await screen.findByText("可售 2 件（参考）");
  fireEvent.change(bad.getByRole("textbox", { name: "商品简介" }), { target: { value: "坏件单独修改，按图发货。" } });
  const confirm = await confirmSelected();
  const preview = within(screen.getByRole("dialog"));
  expect(preview.getByText("固态硬盘 好件")).toBeTruthy();
  expect(preview.getByText(available.listing_description)).toBeTruthy();
  expect(preview.getByText("坏件单独修改，按图发货。")).toBeTruthy();
  expect(preview.getByText(/跳过.*需要仓库绑定/)).toBeTruthy();
  expect(posts).toHaveLength(0);
  fireEvent.click(confirm);
  const history = within(await screen.findByRole("region", { name: "最近批次" }));
  expect(history.getByText("已排队")).toBeTruthy();
  expect(history.getByText("批次版本冲突")).toBeTruthy();
  expect(posts).toHaveLength(1);
  expect(posts[0].items).toEqual([
    { sku_id: available.sku_id, action: "publish", payload: {
      quantity: 4, price: 1999, category_id: "680108", mode: "create", expected_revision: null,
      content_revision: available.content_revision,
    } },
    { sku_id: damaged.sku_id, action: "publish", payload: {
      quantity: 2, price: 555, category_id: "680108", mode: "create", expected_revision: null,
      content_revision: damaged.content_revision, description: "坏件单独修改，按图发货。",
    } },
  ]);
  expect((bad.getByRole("textbox", { name: "商品简介" }) as HTMLTextAreaElement).value).toBe("坏件单独修改，按图发货。");
  remount();
  fireEvent.click(await screen.findByRole("button", { name: "查看明细" }));
  expect(await screen.findByText("批次版本冲突")).toBeTruthy();
  expect(posts).toHaveLength(1);
}, 30_000);

it.each([false, true])("批次响应丢失后先按原编号回查，只有明确未找到才允许原样重试。丢请求 %s", async (drop) => {
  const { posts, reads, modes } = openWarehouse([available]);
  modes.interrupt = true;
  modes.drop = drop;
  fireEvent.click(await confirmSelected());
  const check = await screen.findByRole("button", { name: "核对批次" });
  expect((screen.getByRole("button", { name: "批量上架" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.queryByText("按原编号重试")).toBeNull();
  modes.interrupt = modes.drop = false;
  fireEvent.click(check);
  if (drop) fireEvent.click(await screen.findByRole("button", { name: "按原编号重试" }));
  expect(await screen.findByText("已排队")).toBeTruthy();
  expect(reads[0]).toBe(posts[0].request_id);
  expect(posts).toHaveLength(drop ? 2 : 1);
  if (drop) expect(posts[1]).toEqual(posts[0]);
}, 30_000);

it("确认期间资料或库存版本刷新，阻止按旧快照提交", async () => {
  const rows = [available];
  const { posts } = openWarehouse(rows);
  const confirm = await confirmSelected() as HTMLButtonElement;
  rows[0] = { ...available, content_revision: "c".repeat(64) };
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  await waitFor(() => expect(confirm.disabled).toBe(true));
  expect(posts).toHaveLength(0);
}, 30_000);

it("按搜索范围选择所有页，核对每页的 SKU，跳过无法发布的项", async () => {
  const rows = [
    available,
    ...Array.from({ length: 49 }, (_, i) => ({ ...damaged, sku_id: "other-" + i, pn: "BLOCKED-" + i, publish_blocked: "请完善商品资料" })),
    damaged,
  ];
  const { posts } = openWarehouse(rows);
  fireEvent.click(await screen.findByRole("button", { name: "选择全部 51 项" }));
  await screen.findByText("共选 51 项");
  fireEvent.click(screen.getByRole("button", { name: "批量上架" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText(/本次提交 2 项，另有 49 项/)).toBeTruthy();
  fireEvent.click(dialog.getByRole("button", { name: "确认批量上架" }));
  await screen.findByRole("region", { name: "最近批次" });
  expect(posts).toHaveLength(1);
  expect(posts[0].items.map((row) => row.sku_id)).toEqual([available.sku_id, damaged.sku_id]);
}, 30_000);

it("关闭独立库存后按原在手量和单件预填，仍可使用持久批次", async () => {
  const { posts } = openWarehouse([item], false);
  fireEvent.click(await confirmSelected());
  await screen.findByText("已排队");
  expect(posts[0].items[0].payload).toEqual({
    quantity: 1, price: 1999, category_id: "680108", mode: "create", expected_revision: null,
  });
}, 30_000);

it("回查区分待回读和待核对，筛选仅保留需人工处理的项", async () => {
  const { results, posts } = openWarehouse([available, damaged]);
  const recent = { request_id: "previous", created_at: "2026-01-01T00:00:00Z", items: [
    { sku_id: available.sku_id, pn: available.pn, quality: "good", action: "publish", status: "running", awaiting_readback: true },
    { sku_id: damaged.sku_id, pn: damaged.pn, quality: "bad", action: "publish", status: "needs_review", error: "平台结果未知" },
  ] };
  results.set(recent.request_id, recent);
  fireEvent.click(await screen.findByRole("button", { name: "查看明细" }));
  const history = within(screen.getByRole("region", { name: "最近批次" }));
  expect(history.getByText("待回读")).toBeTruthy();
  fireEvent.click(history.getByRole("checkbox", { name: "仅看需处理" }));
  expect(history.queryByText("待回读")).toBeNull();
  expect(history.getByText("待核对")).toBeTruthy();
  expect(history.getByText("平台结果未知")).toBeTruthy();
  expect(posts).toHaveLength(0);
}, 30_000);

it("售罄后补货按新可售量预填重上，预览原挂牌文案，不夹带未保存的简介", async () => {
  const { posts } = openWarehouse([{
    ...available, state: "offline", publish_mode: "relist", quantity: 0, category_locked: true,
    listing_id: "existing", listing_revision: "offline",
  }]);
  const input = await screen.findByRole("spinbutton", { name: "上架数量" });
  expect((input as HTMLInputElement).value).toBe("4");
  fireEvent.change(screen.getByRole("textbox", { name: "商品简介" }), { target: { value: "尚未保存的挂牌简介" } });
  const confirm = await confirmSelected();
  const preview = within(screen.getByRole("dialog"));
  expect(preview.getByText(available.listing_description)).toBeTruthy();
  expect(preview.queryByText("尚未保存的挂牌简介")).toBeNull();
  fireEvent.click(confirm);
  await screen.findByText("已排队");
  expect(posts[0].items[0].payload).toEqual({
    quantity: 4, price: 1999, category_id: "680108", mode: "relist", expected_revision: "offline",
    content_revision: available.content_revision,
  });
}, 30_000);

it("首次上架简介清空或过短时，批量预览和请求使用同一 PN，仍要求有效图片和单价", async () => {
  const { posts } = openWarehouse([
    { ...available, price: null, title: "A1 内存", pn: "A1", category_source: "rule" },
    { ...damaged, images: [], publish_blocked: null },
  ], true, undefined, () => new Promise<Response>(() => {}));
  const row = within(await screen.findByRole("article", { name: "A1 好件" }));
  const description = row.getByRole("textbox", { name: "商品简介" });
  const publish = row.getByRole("button", { name: /^上\s*架$/ }) as HTMLButtonElement;
  fireEvent.change(description, { target: { value: "" } });
  expect(publish.disabled).toBe(true);
  fireEvent.change(row.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "37.95" } });
  expect(publish.disabled).toBe(false);
  fireEvent.change(description, { target: { value: "短" } });
  expect(row.getByText(/上架时使用 PN：A1/)).toBeTruthy();
  expect(screen.getByText("请补充商品图片")).toBeTruthy();
  const confirm = await confirmSelected();
  expect(within(screen.getByRole("dialog")).getByText("PN：A1")).toBeTruthy();
  fireEvent.click(confirm);
  await waitFor(() => expect(posts[0]?.items).toHaveLength(1));
  expect(posts[0].items[0].payload).toMatchObject({ description: "PN：A1", price: 3795 });
}, 30_000);

it("类目未匹配时可在上架行手选，手填价格后无需等采购价", async () => {
  const { writes } = openInventory({
    ...item, category_source: "missing", category_id: null, title: item.pn,
    listing_description: item.pn, description: "", price: null,
  }, true, undefined, false, () => new Promise<Response>(() => {}));
  const price = await screen.findByRole("spinbutton", { name: "单价（元）" });
  const publish = screen.getByRole("button", { name: /^上\s*架$/ }) as HTMLButtonElement;
  expect(publish.disabled).toBe(true);
  fireEvent.change(price, { target: { value: "28.65" } });
  expect(publish.disabled).toBe(true);
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "闲鱼类目" }));
  expect(await screen.findByText("固态硬盘")).toBeTruthy();
  expect(screen.getByText("内存（901）")).toBeTruthy();
  fireEvent.click(screen.getByText("内存（902）"));
  await waitFor(() => expect(publish.disabled).toBe(false));
  fireEvent.click(publish);
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getAllByText(item.pn)).toHaveLength(2);
  fireEvent.click(dialog.getByText("确认上架"));
  await waitFor(() => expect(writes[0]?.body).toMatchObject({ price: 2865, category_id: "902" }));
}, 30_000);

it("按真实类目和成交价预填，可修改单价并保留店铺", async () => {
  const { writes } = openInventory({ ...item, category_source: "rule", category_name: "固态硬盘",
    shop: "shopB", shop_name: "二店", title: "MZ7LH960 480G", price_source: "last_sale" });
  expect(await screen.findByText("固态硬盘")).toBeTruthy();
  expect(screen.queryByRole("combobox", { name: "闲鱼类目" })).toBeNull();
  expect(screen.getByText(/上次成交 ¥19.99/)).toBeTruthy();
  fireEvent.change(screen.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "18" } });
  fireEvent.click(screen.getByRole("button", { name: /^上\s*架$/ }));
  const modal = await screen.findByRole("dialog");
  expect(within(modal).getByText("店铺 · 二店")).toBeTruthy();
  fireEvent.click(within(modal).getByText("确认上架"));
  await waitFor(() => expect(writes[0]?.body).toMatchObject({ shop: "shopB", price: 1800, category_id: "680108" }));
}, 30_000);

it("已有挂牌套用标准标题和简介，需再次确认才替换旧文案", async () => {
  const { writes } = openInventory({ ...item, state: "published", category_locked: true, listing_id: "l-a",
    listing_revision: "revision-a", publish_mode: "update", title: "坏件 · 00WG691", listing_description: "具体故障情况未知",
    suggested_title: "00WG691 IBM 硬盘", suggested_description: "00WG691 IBM 硬盘 600GB\n细节详聊。", shop: "shopB", shop_locked: true });
  fireEvent.click(await screen.findByText("套用标准标题和简介"));
  fireEvent.click(screen.getByText("保存简介"));
  const modal = await screen.findByRole("dialog");
  expect(modal.textContent).not.toContain("坏件 ·");
  expect(modal.textContent).not.toContain("故障");
  expect(writes).toEqual([]);
  fireEvent.click(within(modal).getByText("确认提交简介"));
  await waitFor(() => expect(writes[0]?.body).toEqual({ shop: "shopB", expected_revision: "revision-a",
    title: "00WG691 IBM 硬盘", description: "00WG691 IBM 硬盘 600GB\n细节详聊。" }));
}, 30_000);

it("同步店铺后按长整型授权号添加，已售页分别显示单价、实付和运费", async () => {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    calls.push(url);
    if (url.startsWith("/api/cycle-sell/shops")) {
      const entries = [{ login: "shopB", name: "测试二店", default: false, valid: true, enabled: url.endsWith("/enable"),
        authorize_id: "9007199254740995", valid_until: 1950000000, checked_at: "2026-12-20" }];
      return Response.json({ read_enabled: true, items: url.endsWith("/shops") ? [] : entries });
    }
    if (url.startsWith("/api/xgj/orders?")) return Response.json({ enabled: true, total: 1, page_size: 20, items: [{
      shop: "shopB", order_no: "123", pn: "00WG691", quantity: 2, unit_price_cents: 7000, paid_cents: 14200, express_cents: 200,
      sync_status: "done", stock_status: "shipped", order_status: 22, refund_status: 0, updated_at: "2026-12-20",
    }] });
    throw new Error(url);
  }));
  render(<MemoryRouter initialEntries={["/xgj-inventory?tab=shops"]}><ConfigProvider theme={{ token: { motion: false } }}>
    <PageCacheProvider><XgjInventoryPage /></PageCacheProvider>
  </ConfigProvider></MemoryRouter>);
  await waitFor(() => expect((screen.getByRole("button", { name: "同步授权店铺" }) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "同步授权店铺" }));
  fireEvent.click(await screen.findByText("添加店铺"));
  expect(await screen.findByText("已添加")).toBeTruthy();
  expect(calls).toContain("/api/cycle-sell/shops/9007199254740995/enable");
  fireEvent.click(screen.getByRole("tab", { name: "已售订单" }));
  expect(await screen.findByText("成交单价 ¥70.00")).toBeTruthy();
  expect(calls.some(url => url.includes("sold_only=true"))).toBe(true);
  expect(screen.getByText("实付 ¥142.00")).toBeTruthy();
  expect(screen.getByText("运费 ¥2.00")).toBeTruthy();
}, 30_000);

it("店铺账号读取失败后可重试，成功恢复再允许同步", async () => {
  let failed = true;
  vi.stubGlobal("fetch", vi.fn(async () => failed
    ? Response.json({ detail: "授权列表读取失败" }, { status: 503 })
    : Response.json({ read_enabled: true, items: [] })));
  render(<MemoryRouter initialEntries={["/xgj-inventory?tab=shops"]}>
    <PageCacheProvider><XgjInventoryPage /></PageCacheProvider>
  </MemoryRouter>);
  const retry = await screen.findByRole("button", { name: "重新读取店铺" });
  const sync = screen.getByRole("button", { name: "同步授权店铺" }) as HTMLButtonElement;
  expect(sync.disabled).toBe(true);
  failed = false;
  fireEvent.click(retry);
  await waitFor(() => expect(sync.disabled).toBe(false));
  expect(screen.queryByText("授权列表读取失败")).toBeNull();
}, 30_000);

it("草稿店铺失效时须手动重选唯一可用店铺，并保留手填价格", async () => {
  const shops = [{ login: "A", name: "一店" }, { login: "B", name: "二店" }];
  const { posts } = openWarehouse([{ ...available, shop: "A" }], true, shops);
  const choose = async (name: string) => {
    fireEvent.mouseDown(await screen.findByRole("combobox", { name: "当前操作店铺" }));
    fireEvent.click((await screen.findAllByText(name)).find(node => node.classList.contains("ant-select-item-option-content"))!);
  };
  fireEvent.change(await screen.findByRole("spinbutton", { name: "单价（元）" }), { target: { value: "45.67" } });
  await choose("二店");
  await screen.findByRole("spinbutton", { name: "单价（元）" });
  shops.pop();
  fireEvent.click(screen.getByRole("button", { name: /^刷\s*新$/ }));
  expect(await screen.findByText("所选店铺已不可用，请重新选择上架店铺")).toBeTruthy();
  expect((screen.getByRole("button", { name: /^上\s*架$/ }) as HTMLButtonElement).disabled).toBe(true);
  await choose("一店");
  expect(((await screen.findByRole("spinbutton", { name: "单价（元）" })) as HTMLInputElement).value).toBe("45.67");
  fireEvent.click(await confirmSelected());
  await waitFor(() => expect(posts[0]?.items).toMatchObject([{ payload: { shop: "A", price: 4567 } }]));
}, 30_000);

it("追加选中行后再次选择同一店铺，批次每项均锁定该店", async () => {
  const { posts } = openWarehouse([{ ...available, shop: "A" }, { ...damaged, shop: "A" }], true,
    [{ login: "A", name: "一店" }, { login: "B", name: "二店" }]);
  const pick = async () => {
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "批量目标店铺" }));
    fireEvent.click((await screen.findAllByText("二店")).find(node => node.classList.contains("ant-select-item-option-content"))!);
  };
  const targets = await screen.findAllByRole("checkbox", { name: /^选择 / });
  fireEvent.click(targets[0]);
  await pick();
  fireEvent.click(targets[1]);
  fireEvent.click(screen.getByRole("button", { name: "批量上架" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认批量上架" }));
  await waitFor(() => expect(posts[0]?.items).toMatchObject([{ payload: { shop: "B" } }, { payload: { shop: "B" } }]));
}, 30_000);

it("展示同档历史成交价但不直接改动在售价格", async () => {
  const { writes } = openInventory({ ...item, state: "published", listing_id: "l-a", quantity: 1,
    category_locked: true, listing_revision: "revision-a", publish_mode: "update", price: 9500, last_sale_price_cents: 8000 });
  expect(await screen.findByText("同档上次成交 ¥80.00")).toBeTruthy();
  const input = screen.getByRole("spinbutton", { name: "单价（元）" }) as HTMLInputElement;
  expect(Number(input.value)).toBe(95);
  fireEvent.click(screen.getByText("采用成交价"));
  expect(Number(input.value)).toBe(80);
  expect(writes).toEqual([]);
}, 30_000);

function referenceFor(amount: string) {
  return Response.json({ pn: item.pn, reference_only: true, purchase_restricted: false, prices: [
    { kind: "sale", tax_basis: "ex_tax", amount: "900.00", currency: "CNY" },
    { kind: "purchase", tax_basis: "inc_tax", amount: "98.88", currency: "CNY" },
    { kind: "purchase", tax_basis: "ex_tax", amount, currency: "CNY" },
  ] });
}

it("未税采购均价乘 60% 四舍五入到元，优先于同档成交价，只提交确认的分值", async () => {
  const lookup = vi.fn(() => referenceFor("87.50"));
  const { writes } = openInventory({ ...item, price_source: "last_sale" }, true, undefined, false, lookup);
  expect(await screen.findByText(/未税采购均价 × 60%.*53/)).toBeTruthy();
  const input = screen.getByRole("spinbutton", { name: "单价（元）" }) as HTMLInputElement;
  expect(Number(input.value)).toBe(53);
  expect(lookup).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText("采用成交价"));
  expect(Number(input.value)).toBe(19.99);
  fireEvent.click(screen.getByText("采用建议价"));
  fireEvent.click(screen.getByRole("button", { name: /^上\s*架$/ }));
  const modal = await screen.findByRole("dialog");
  expect(modal.textContent).toContain("53.00");
  fireEvent.click(within(modal).getByText("确认上架"));
  await waitFor(() => expect(writes[0]?.body).toEqual({
    quantity: 1, price: 5300, category_id: "680108", mode: "create", expected_revision: null,
  }));
}, 30_000);

it("同 PN 两档只查一次，回价时保留手改价，编辑其他字段不妨碍预填，清空后刷新不回填", async () => {
  let release!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  const lookup = vi.fn().mockReturnValueOnce(pending).mockImplementation(() => referenceFor("150"));
  openInventory([{ ...available, price: null }, { ...damaged, price: null }], true, undefined, false, lookup);
  const prices = await screen.findAllByRole("spinbutton", { name: "单价（元）" }) as HTMLInputElement[];
  const quantities = screen.getAllByRole("spinbutton", { name: "上架数量" }) as HTMLInputElement[];
  fireEvent.change(prices[0], { target: { value: "42.55" } });
  fireEvent.change(quantities[1], { target: { value: "1" } });
  await act(async () => release(referenceFor("100")));
  await waitFor(() => expect(Number(prices[1].value)).toBe(60));
  expect(lookup).toHaveBeenCalledTimes(1);
  expect(Number(prices[0].value)).toBe(42.55);
  expect(quantities[1].value).toBe("1");
  fireEvent.change(prices[1], { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: /^刷\s*新$/ }));
  await waitFor(() => expect(screen.getAllByText(/建议 ¥90/)).toHaveLength(2));
  expect(prices[1].value).toBe("");
  expect(Number(prices[0].value)).toBe(42.55);
  expect(lookup).toHaveBeenCalledTimes(2);
}, 30_000);

it("无未税采购价时沿用成交价，连成交价也没有时留空", async () => {
  const reference = () => Response.json({ pn: item.pn, reference_only: true, purchase_restricted: false,
    prices: [{ kind: "purchase", amount: "150.00", currency: "CNY", tax_basis: "inc_tax" }] });
  openInventory([{ ...available, price_source: "last_sale" }, { ...damaged, price: null }], true, undefined, false, reference);
  await screen.findAllByText("暂无可用未税采购价");
  const prices = screen.getAllByRole("spinbutton", { name: "单价（元）" }) as HTMLInputElement[];
  expect(Number(prices[0].value)).toBe(19.99);
  expect(prices[1].value).toBe("");
}, 30_000);

it("查询出错仍允许沿用成交价，库房定价和在售商品不自动取价", async () => {
  const lookup = vi.fn(() => Response.json({ detail: "价格暂不可用" }, { status: 503 }));
  openInventory([available, { ...damaged, state: "published", publish_mode: "update", listing_id: "listed" },
    { ...item, pn_id: "pn-2", price_source: "last_sale" }], true, undefined, false, lookup);
  await screen.findByText("采购价暂不可用");
  const prices = screen.getAllByRole("spinbutton", { name: "单价（元）" }) as HTMLInputElement[];
  expect(prices.map(input => Number(input.value))).toEqual([19.99, 5.55, 19.99]);
  expect(lookup).toHaveBeenCalledTimes(1);
  expect(lookup).toHaveBeenCalledWith("/api/pn/pn-2/price-ref", expect.anything());
}, 30_000);

it("跨页全选按 PN 限制并发，等建议价到齐再确认批量上架", async () => {
  const rows = Array.from({ length: 21 }, (_, i) => ({
    ...available, sku_id: "sku-" + i, pn_id: "pn-" + i, price: null,
  }));
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  let running = 0, peak = 0;
  const lookup = vi.fn(async (url: string) => {
    peak = Math.max(peak, ++running);
    await pending;
    running--;
    return referenceFor(url === "/api/pn/pn-20/price-ref" ? "102.5000" : "102.4999");
  });
  const { posts } = openWarehouse(rows, true, undefined, lookup);
  fireEvent.click(await screen.findByRole("button", { name: "选择全部 21 项" }));
  await screen.findByText("共选 21 项");
  const button = screen.getByRole("button", { name: "批量上架" }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  await act(async () => release());
  await waitFor(() => expect(button.disabled).toBe(false));
  expect(peak).toBe(3);
  expect(lookup).toHaveBeenCalledTimes(21);
  fireEvent.click(button);
  fireEvent.click(await screen.findByRole("button", { name: "确认批量上架" }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0].items).toHaveLength(21);
  expect(posts[0].items[0].payload).toMatchObject({ price: 6100 });
  expect(posts[0].items[20].payload).toMatchObject({ price: 6200 });
}, 30_000);

it("逐项批量提交也沿用确认的建议价，不能回退至原空单价", async () => {
  const { writes } = openInventory({ ...item, price: null }, true, undefined, false, () => referenceFor("108.80"));
  await screen.findByText(/建议 ¥65/);
  const approve = await confirmSelected();
  fireEvent.click(approve);
  await waitFor(() => expect(writes[0]?.body).toMatchObject({ price: 6500 }));
}, 30_000);

it("跳过慢查询后回退同档成交价，迟到的采购价不能替换确认单价", async () => {
  let release!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  const { writes } = openInventory({ ...item, price_source: "last_sale" }, true, undefined, false, () => pending);
  await screen.findByText("正在查询采购价…");
  fireEvent.click(screen.getByRole("checkbox", { name: "全选本页" }));
  fireEvent.click(screen.getByRole("button", { name: /跳过 1 项查询/ }));
  fireEvent.click(screen.getByRole("button", { name: "批量上架" }));
  await act(async () => release(referenceFor("155")));
  fireEvent.click(await screen.findByRole("button", { name: "确认批量上架" }));
  await waitFor(() => expect(writes[0]?.body).toMatchObject({ price: 1999 }));
}, 30_000);

const galleryPhotos = [
  { id: "img-1", url: "/img-1.webp" },
  { id: "img-2", url: "/img-2.webp" },
];

const multiShopItem: XgjInventoryItem = {
  ...available,
  shop: "shopA",
  shop_name: "一店",
  price: 1500,
  images: galleryPhotos,
  image_ids: ["img-1", "img-2"],
  gallery_images: galleryPhotos,
  listings: [
    {
      shop: "shopA",
      shop_name: "一店",
      listing_id: "listing-a",
      listing_revision: "rev-a",
      publish_mode: "update",
      state: "published",
      price: 1500,
      quantity: 2,
      title: "一店在售标题",
      listing_description: "一店在售简介全文",
      images: galleryPhotos,
      image_ids: ["img-1", "img-2"],
      category_id: "680108",
      category_locked: true,
      error: null,
      content_revision: available.content_revision,
    },
  ],
};

it("单店视图显示他店状态摘要，支持原地展开多店与含零库存筛选", async () => {
  const shops = [
    { login: "shopA", name: "一店", is_pro: true },
    { login: "shopB", name: "二店", is_pro: true },
  ];
  // 将二店设为默认店，检查其他店铺摘要中的一店。
  const { inventoryUrls } = openWarehouse([{ ...multiShopItem, shop: "shopB", state: "unlisted", publish_mode: "create", listing_id: null, listing_revision: null }], true, [shops[1], shops[0]]);
  expect(await screen.findByLabelText("其他店铺状态")).toBeTruthy();
  expect(screen.getByText(/一店 在售/)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "展开多店（已挂 1/2）" }));
  expect(await screen.findByRole("button", { name: "收起多店" })).toBeTruthy();
  expect(screen.getByLabelText("MZ7LH960 好件 一店")).toBeTruthy();
  expect(screen.getByLabelText("MZ7LH960 好件 二店")).toBeTruthy();

  fireEvent.click(screen.getByRole("checkbox", { name: "含零库存" }));
  await waitFor(() => expect(inventoryUrls.some((u) => u.includes("include_zero_stock=true"))).toBe(true));
}, 30_000);

it("多店矩阵支持各店独立编辑价量、标题、简介和首图顺序", async () => {
  const shops = [
    { login: "shopA", name: "一店", is_pro: true },
    { login: "shopB", name: "二店", is_pro: true },
  ];
  const writes: { path: string; body: unknown }[] = [];
  const row: XgjInventoryItem = {
    ...available,
    shop: "shopA",
    shop_name: "一店",
    price: 1500,
    images: galleryPhotos,
    image_ids: ["img-1", "img-2"],
    gallery_images: galleryPhotos,
    listings: [],
  };
  vi.stubGlobal("fetch", vi.fn(async (url: string, options: RequestInit) => {
    if (url === "/api/cycle-sell/categories") return Response.json({ items: [{ id: "680108", name: "固态硬盘" }] });
    if (url.startsWith("/api/cycle-sell/inventory?")) {
      return Response.json({ items: [row], total: 1, enabled: true, warehouse_enabled: true, auto_stock_cap_enabled: false, shops });
    }
    if (url.startsWith("/api/cycle-sell/inventory/batches")) return Response.json({ items: [] });
    if (options.method === "POST" && url.endsWith("/publish")) {
      writes.push({ path: url, body: JSON.parse(String(options.body)) });
      return Response.json({ job_id: `job-${writes.length}`, status: "queued" }, { status: 202 });
    }
    throw new Error(`未登记请求 ${url}`);
  }));
  render(<MemoryRouter><ConfigProvider theme={{ token: { motion: false } }}>
    <XgjInventoryPage />
  </ConfigProvider></MemoryRouter>);

  fireEvent.click(await screen.findByText("多店矩阵"));
  const rowA = within(await screen.findByLabelText("MZ7LH960 好件 一店"));
  const rowB = within(screen.getByLabelText("MZ7LH960 好件 二店"));

  fireEvent.change(rowA.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "21" } });
  fireEvent.change(rowA.getByRole("textbox", { name: "商品标题" }), { target: { value: "一店独立标题" } });
  fireEvent.change(rowA.getByRole("textbox", { name: "商品简介" }), { target: { value: "一店独立简介全文" } });

  fireEvent.change(rowB.getByRole("spinbutton", { name: "上架数量" }), { target: { value: "2" } });
  fireEvent.change(rowB.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "29" } });
  fireEvent.change(rowB.getByRole("textbox", { name: "商品标题" }), { target: { value: "二店独立标题" } });
  fireEvent.change(rowB.getByRole("textbox", { name: "商品简介" }), { target: { value: "二店独立简介全文" } });
  fireEvent.click(rowB.getByRole("button", { name: "设为首图" }));

  fireEvent.click(rowA.getByRole("button", { name: /^上\s*架$/ }));
  fireEvent.click(await screen.findByRole("button", { name: "确认上架" }));
  await waitFor(() => expect(writes).toHaveLength(1));

  fireEvent.click(rowB.getByRole("button", { name: /^上\s*架$/ }));
  fireEvent.click(await screen.findByRole("button", { name: "确认上架" }));
  await waitFor(() => expect(writes).toHaveLength(2));

  expect(writes[0].body).toMatchObject({
    shop: "shopA", quantity: 4, price: 2100, title: "一店独立标题", description: "一店独立简介全文",
  });
  expect((writes[0].body as { image_ids?: string[] }).image_ids).toBeUndefined();
  expect(writes[1].body).toMatchObject({
    shop: "shopB", quantity: 2, price: 2900, title: "二店独立标题", description: "二店独立简介全文",
    image_ids: ["img-2", "img-1"],
  });
}, 30_000);

it("未上架店铺投影保留库房默认选图，缺失 default_images 回退图库时显式提交 image_ids", async () => {
  const shops = [
    { login: "shopA", name: "一店", is_pro: true },
    { login: "shopB", name: "二店", is_pro: true },
  ];
  const writes: { path: string; body: unknown }[] = [];
  const withDefault: XgjInventoryItem = {
    ...multiShopItem,
    sku_id: "sku-default",
    pn: "DEF-PN",
    default_images: [galleryPhotos[1]],
    gallery_images: galleryPhotos,
    listings: [{
      ...multiShopItem.listings![0],
      images: [galleryPhotos[0]],
      image_ids: ["img-1"],
    }],
  };
  const withoutDefault: XgjInventoryItem = {
    ...multiShopItem,
    sku_id: "sku-fallback",
    pn: "FALLBACK-PN",
    listing_id: "listing-a",
    listing_revision: "rev-a",
    default_images: undefined,
    gallery_images: galleryPhotos,
  };
  vi.stubGlobal("fetch", vi.fn(async (url: string, options: RequestInit) => {
    if (url === "/api/cycle-sell/categories") return Response.json({ items: [{ id: "680108", name: "固态硬盘" }] });
    if (url.startsWith("/api/cycle-sell/inventory?")) {
      return Response.json({ items: [withDefault, withoutDefault], total: 2, enabled: true, warehouse_enabled: true, auto_stock_cap_enabled: false, shops });
    }
    if (url.startsWith("/api/cycle-sell/inventory/batches")) return Response.json({ items: [] });
    if (options.method === "POST" && url.endsWith("/publish")) {
      writes.push({ path: url, body: JSON.parse(String(options.body)) });
      return Response.json({ job_id: `job-${writes.length}`, status: "queued" }, { status: 202 });
    }
    throw new Error(`未登记请求 ${url}`);
  }));
  render(<MemoryRouter><ConfigProvider theme={{ token: { motion: false } }}>
    <XgjInventoryPage />
  </ConfigProvider></MemoryRouter>);

  fireEvent.click(await screen.findByText("多店矩阵"));
  const defaultRowB = within(await screen.findByLabelText("DEF-PN 好件 二店"));
  expect((defaultRowB.getAllByAltText("DEF-PN 好件 选图")[0] as HTMLImageElement).getAttribute("src")).toBe("/img-2.webp");
  fireEvent.click(defaultRowB.getByRole("button", { name: /^上\s*架$/ }));
  fireEvent.click(await screen.findByRole("button", { name: "确认上架" }));
  await waitFor(() => expect(writes).toHaveLength(1));
  expect((writes[0].body as { image_ids?: string[] }).image_ids).toBeUndefined();

  const fallbackRowB = within(screen.getByLabelText("FALLBACK-PN 好件 二店"));
  fireEvent.change(fallbackRowB.getByRole("spinbutton", { name: "单价（元）" }), { target: { value: "25" } });
  fireEvent.click(fallbackRowB.getByRole("button", { name: /^上\s*架$/ }));
  fireEvent.click(await screen.findByRole("button", { name: "确认上架" }));
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(writes[1].body).toMatchObject({
    shop: "shopB",
    image_ids: ["img-1", "img-2"],
  });
}, 30_000);

it("同名店铺按稳定序号区分，确认时显示店名且提交所选店铺标识", async () => {
  const shops = [{ login: "shopB", name: "同名店" }, { login: "shopA", name: "同名店" }];
  const { posts } = openWarehouse([{ ...available, shop: "shopB", listings: [] }], true, shops);
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  expect(screen.getByText(/默认店铺 · 同名店（2）/)).toBeTruthy();
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "批量目标店铺" }));
  fireEvent.click((await screen.findAllByText("同名店（1）")).find(el => el.classList.contains("ant-select-item-option-content"))!);
  fireEvent.click(screen.getByRole("button", { name: "批量上架" }));
  const modal = await screen.findByRole("dialog");
  expect(within(modal).getByText("店铺 · 同名店（1）")).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/shopA|shopB/);
  fireEvent.click(within(modal).getByText("确认批量上架"));
  await waitFor(() => expect(posts[0]?.items).toMatchObject([{ payload: { shop: "shopA" } }]));
}, 30_000);

it("店名为空或仅有账号标识时不把标识显示为店名", async () => {
  openWarehouse([{ ...available, shop: "shopA", listings: [] }], true,
    [{ login: "shopA", name: "shopA" }, { login: "shopB", name: " " }]);
  await screen.findByText("店铺 · 未命名店铺（1）");
  fireEvent.click(screen.getByText("多店矩阵"));
  expect(await screen.findByText("未命名店铺（2）")).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/shopA|shopB/);
}, 30_000);

it("批量上架支持同一 SKU 一次选择多个目标店铺并按店铺展示回执", async () => {
  const shops = [
    { login: "shopA", name: "一店", is_pro: true },
    { login: "shopB", name: "二店", is_pro: true },
  ];
  const { posts } = openWarehouse([{ ...available, shop: "shopA", listings: [] }], true, shops);
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "批量目标店铺" }));
  fireEvent.click((await screen.findAllByText("一店")).find((n) => n.classList.contains("ant-select-item-option-content"))!);
  fireEvent.click((await screen.findAllByText("二店")).find((n) => n.classList.contains("ant-select-item-option-content"))!);
  fireEvent.click(screen.getByRole("button", { name: "批量上架" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText("店铺 · 一店")).toBeTruthy();
  expect(dialog.getByText("店铺 · 二店")).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/shopA|shopB/);
  fireEvent.click(await screen.findByRole("button", { name: "确认批量上架" }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0].items.map((entry) => [entry.sku_id, (entry.payload as { shop?: string }).shop])).toEqual([
    [available.sku_id, "shopA"],
    [available.sku_id, "shopB"],
  ]);
  const history = within(await screen.findByRole("region", { name: "最近批次" }));
  expect(history.getByText("一店")).toBeTruthy();
  expect(history.getByText("二店")).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/shopA|shopB/);
  expect(JSON.stringify(posts)).not.toMatch(/一店|二店/);
}, 30_000);

it("普通号限制单件数量为 1，鱼小铺零库存仍允许人工上架", async () => {
  const shops = [
    { login: "proShop", name: "鱼小铺店", is_pro: true },
    { login: "plainShop", name: "普通号店", is_pro: false },
  ];
  const { posts } = openWarehouse([{ ...available, shop: "proShop", stock: 0, on_hand: 0, listings: [] }], true, shops);
  const proPublish = await screen.findByRole("button", { name: /^上\s*架$/ }) as HTMLButtonElement;
  expect(screen.getByText("可售 0 件（参考）")).toBeTruthy();
  expect(proPublish.disabled).toBe(false);

  fireEvent.mouseDown(screen.getByRole("combobox", { name: "当前操作店铺" }));
  fireEvent.click((await screen.findAllByText("普通号店（普通号限1件）")).find((n) => n.classList.contains("ant-select-item-option-content"))!);
  expect(await screen.findByText("普通号限1件")).toBeTruthy();
  const qty = screen.getByRole("spinbutton", { name: "上架数量" }) as HTMLInputElement;
  expect(qty.value).toBe("1");
  expect(qty.getAttribute("aria-valuemax")).toBe("1");
  fireEvent.change(qty, { target: { value: "2" } });
  fireEvent.blur(qty);
  await waitFor(() => expect(qty.value).toBe("1"));
  await waitFor(() => expect((screen.getByRole("button", { name: /^上\s*架$/ }) as HTMLButtonElement).disabled).toBe(false));
  expect(posts).toEqual([]);
}, 30_000);

it("批量目标店铺对批量下架同样生效，且只下架所选店铺", async () => {
  const shops = [
    { login: "shopA", name: "一店", is_pro: true },
    { login: "shopB", name: "二店", is_pro: true },
  ];
  const row: XgjInventoryItem = {
    ...multiShopItem,
    shop: "shopA",
    shop_name: "一店",
    state: "published",
    publish_mode: "update",
    listing_id: "listing-a",
    listing_revision: "rev-a",
    category_locked: true,
    listings: [
      { ...multiShopItem.listings![0] },
      {
        ...multiShopItem.listings![0],
        shop: "shopB",
        shop_name: "二店",
        listing_id: "listing-b",
        listing_revision: "rev-b",
        price: 1900,
      },
    ],
  };
  const { posts } = openWarehouse([row], true, shops);
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "批量目标店铺" }));
  fireEvent.click((await screen.findAllByText("二店")).find((n) => n.classList.contains("ant-select-item-option-content"))!);
  fireEvent.click(screen.getByRole("button", { name: "批量下架" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认批量下架" }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0].items).toEqual([
    { sku_id: row.sku_id, action: "delist", payload: { shop: "shopB", expected_revision: "rev-b" } },
  ]);
}, 30_000);

it("多店矩阵下已在一店在售且二店未上架缺价时，仍会为二店拉取采购建议价", async () => {
  const shops = [
    { login: "shopA", name: "一店", is_pro: true },
    { login: "shopB", name: "二店", is_pro: true },
  ];
  const row: XgjInventoryItem = {
    ...multiShopItem,
    shop: "shopA",
    shop_name: "一店",
    state: "published",
    publish_mode: "update",
    listing_id: "listing-a",
    listing_revision: "rev-a",
    category_locked: true,
    price: 1500,
    last_sale_price_cents: undefined,
  };
  const lookup = vi.fn(async () => referenceFor("100.00"));
  openWarehouse([row], true, shops, lookup);
  fireEvent.click(await screen.findByText("多店矩阵"));
  const rowB = within(await screen.findByLabelText("MZ7LH960 好件 二店"));
  expect(await rowB.findByText(/建议 ¥60/)).toBeTruthy();
  expect(lookup).toHaveBeenCalledTimes(1);
}, 30_000);

it("普通商城员工可访问商城库存与店铺在售，隐藏店铺账号与已售订单管理页签", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.startsWith("/api/cycle-sell/inventory?")) {
      return Response.json({ items: [{ ...available, shop: "shopA" }], total: 1, enabled: true, warehouse_enabled: true, shops: [{ login: "shopA", name: "一店", is_pro: true }] });
    }
    if (url === "/api/cycle-sell/categories") return Response.json({ items: [] });
    if (url === "/api/cycle-sell/inventory/batches?limit=10") return Response.json({ items: [] });
    throw new Error(`Unexpected request: ${url}`);
  }));
  render(<MemoryRouter initialEntries={["/xgj-inventory?tab=shops"]}><ConfigProvider theme={{ token: { motion: false } }}>
    <Routes><Route path="/xgj-inventory" element={<XgjInventoryPage isAdmin={false} />} /></Routes>
  </ConfigProvider></MemoryRouter>);
  expect(await screen.findByRole("tab", { name: "商城库存" })).toBeTruthy();
  expect(screen.getByRole("tab", { name: "店铺在售" })).toBeTruthy();
  expect(screen.queryByRole("tab", { name: "店铺账号" })).toBeNull();
  expect(screen.queryByRole("tab", { name: "已售订单" })).toBeNull();
  expect(await screen.findByRole("article", { name: "MZ7LH960 好件" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: "维护库存、图文和默认价" })).toBeNull();
}, 30_000);

it("单店批量下架固定当前店，不跟随各行原挂牌切到另一店", async () => {
  const shops = [{ login: "shopA", name: "一店" }, { login: "shopB", name: "二店" }];
  const other = {
    ...multiShopItem, sku_id: damaged.sku_id, quality: damaged.quality, shop: "shopB",
    listings: [{ ...multiShopItem.listings![0], shop: "shopB", shop_name: "二店", listing_revision: "rev-b" }],
  };
  const { posts, inventoryUrls } = openWarehouse([multiShopItem, other], true, shops);
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  fireEvent.click(screen.getByRole("button", { name: "批量下架" }));
  const preview = await screen.findByRole("dialog");
  expect(preview.textContent).toContain("（一店） · 当前不能下架");
  expect(preview.textContent).not.toMatch(/shopA|shopB/);
  fireEvent.click(await screen.findByRole("button", { name: "确认批量下架" }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0].items).toEqual([
    { sku_id: multiShopItem.sku_id, action: "delist", payload: { shop: "shopA", expected_revision: "rev-a" } },
  ]);
  expect(inventoryUrls.at(-1)).toContain("shop=shopA");
}, 30_000);

it("已有库房售价时，单店新建不会被成交价或采购建议价覆盖", async () => {
  const quote = vi.fn(async () => referenceFor("50"));
  const row = { ...available, shop: "shopA", listings: [], price: 10000, last_sale_price_cents: 2000 };
  const { posts } = openWarehouse([row], true, [{ login: "shopA", name: "一店" }], quote);
  fireEvent.click(await confirmSelected());
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0].items[0].payload).toMatchObject({ shop: "shopA", price: 10000 });
  expect(quote).not.toHaveBeenCalled();
}, 30_000);

it("多店矩阵中新店继承库房默认售价，原店保留独立挂牌价", async () => {
  const shops = [{ login: "shopA", name: "一店" }, { login: "shopB", name: "二店" }];
  const quote = vi.fn(async () => referenceFor("50"));
  const row = {
    ...multiShopItem, listing_id: "listing-a", state: "published" as const, publish_mode: "update" as const,
    default_price_cents: 10000, last_sale_price_cents: 2000,
  };
  openWarehouse([row], true, shops, quote);
  fireEvent.click(await screen.findByText("多店矩阵"));
  const rows = await screen.findAllByRole("spinbutton", { name: "单价（元）" });
  expect(rows.map(input => Number((input as HTMLInputElement).value))).toEqual([15, 100]);
  expect(quote).not.toHaveBeenCalled();
}, 30_000);

it("多店矩阵只勾选商品，批量目标明确显示当前店", async () => {
  const shops = [{ login: "shopA", name: "一店" }, { login: "shopB", name: "二店" }];
  openWarehouse([{ ...available, shop: "shopA", listings: [] }], true, shops);
  fireEvent.click(await screen.findByText("多店矩阵"));
  await screen.findByLabelText("MZ7LH960 好件 二店");
  const targets = screen.getAllByRole("checkbox", { name: /^选择 MZ7LH960/ });
  expect(targets).toHaveLength(1);
  fireEvent.click(targets[0]);
  expect(screen.getByText(/默认店铺 · 一店/)).toBeTruthy();
}, 30_000);

it("批量目标店铺失效时取消勾选，不向默认店铺转移", async () => {
  const shops = [{ login: "shopA", name: "一店" }, { login: "shopB", name: "二店" }];
  const { posts } = openWarehouse([{ ...available, shop: "shopA", listings: [] }], true, shops);
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "批量目标店铺" }));
  fireEvent.click((await screen.findAllByText("二店")).find(el => el.classList.contains("ant-select-item-option-content"))!);
  shops.pop();
  fireEvent.click(screen.getByRole("button", { name: /^刷\s*新$/ }));
  expect(await screen.findByText(/批量目标店铺已变化/)).toBeTruthy();
  expect(screen.getByText("共选 0 项")).toBeTruthy();
  expect((screen.getByRole("button", { name: "批量上架" }) as HTMLButtonElement).disabled).toBe(true);
  expect(posts).toEqual([]);
}, 30_000);

it.each([true, false])("旧回执没有店铺时，同一商品只能对应一项操作。跨店 %s", async (multiShop) => {
  const shops = [{ login: "shopA", name: "一店" }, { login: "shopB", name: "二店" }];
  const { modes, posts, reads } = openWarehouse([{ ...available, shop: "shopA", listings: [] }], true, shops);
  modes.legacy = true;
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  if (multiShop) {
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "批量目标店铺" }));
    for (const label of ["一店", "二店"]) {
      fireEvent.click((await screen.findAllByText(label)).find(n => n.classList.contains("ant-select-item-option-content"))!);
    }
  }
  fireEvent.click(screen.getByRole("button", { name: "批量上架" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认批量上架" }));
  if (multiShop) {
    fireEvent.click(await screen.findByRole("button", { name: "核对批次" }));
    await screen.findByText(/回查失败/);
    expect(reads).toEqual([posts[0].request_id]);
    expect(screen.queryByText("按原编号重试")).toBeNull();
  } else {
    expect(await screen.findByText("已排队")).toBeTruthy();
    expect(screen.queryByText("核对批次")).toBeNull();
  }
  expect(posts).toHaveLength(1);
}, 30_000);

it("授权列表明确为空时只读，旧店在售行不能批量或单项下架", async () => {
  const other = {
    ...multiShopItem, sku_id: damaged.sku_id, quality: damaged.quality, shop: "shopB",
    listings: [{ ...multiShopItem.listings![0], shop: "shopB", shop_name: "二店", listing_revision: "rev-b" }],
  };
  const { posts } = openWarehouse([multiShopItem, other], true, []);
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  expect((screen.getByRole("button", { name: "批量下架" }) as HTMLButtonElement).disabled).toBe(true);
  const delists = screen.getAllByRole("button", { name: /^下\s*架$/ });
  expect(delists).toHaveLength(2);
  for (const button of delists) expect((button as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(/暂无可用店铺.*刷新/)).toBeTruthy();
  expect(posts).toEqual([]);
}, 30_000);

it.each([true, false])("确认期间店铺失效，阻止按原店再次提交。下架 %s", async (delist) => {
  const shops = [{ login: "shopA", name: "一店" }, { login: "shopB", name: "二店" }];
  const { posts } = openWarehouse([multiShopItem], true, shops);
  const description = await screen.findByRole("textbox", { name: "商品简介" });
  if (!delist) fireEvent.change(description, { target: { value: "编辑后的文本" } });
  const action = screen.getByRole("button", { name: delist ? /^下\s*架$/ : "保存简介" }) as HTMLButtonElement;
  fireEvent.click(action);
  const confirm = await screen.findByRole("button", { name: delist ? "确认下架" : "确认提交简介" }) as HTMLButtonElement;
  shops.shift();
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  await waitFor(() => expect(confirm.disabled).toBe(true));
  expect(action.disabled).toBe(true);
  expect(posts).toEqual([]);
}, 30_000);

it("首店任务排队时仍能选择商品，按显式目标在二店上架", async () => {
  const shops = [{ login: "shopA", name: "一店" }, { login: "shopB", name: "二店" }];
  const row = { ...multiShopItem, listings: [{ ...multiShopItem.listings![0], state: "queued" as const }] };
  const { posts } = openWarehouse([row], true, shops);
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "批量目标店铺" }));
  fireEvent.click((await screen.findAllByText("二店")).find(el => el.classList.contains("ant-select-item-option-content"))!);
  fireEvent.click(screen.getByRole("button", { name: "批量上架" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认批量上架" }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0].items).toHaveLength(1);
  expect(posts[0].items[0].payload).toMatchObject({ shop: "shopB" });
}, 30_000);

it("跨页全选期间批量店铺失效，迟到的分页结果不能恢复勾选", async () => {
  const shops = [{ login: "shopA", name: "一店" }, { login: "shopB", name: "二店" }];
  const rows = Array.from({ length: 21 }, (_, i) => ({ ...available, sku_id: "sku-" + i, shop: "shopA", listings: [] }));
  const { modes, inventoryUrls } = openWarehouse(rows, true, shops);
  fireEvent.click(await screen.findByRole("checkbox", { name: "全选本页" }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "批量目标店铺" }));
  fireEvent.click((await screen.findAllByText("二店")).find(el => el.classList.contains("ant-select-item-option-content"))!);
  let finish!: () => void;
  modes.allPages = new Promise<void>(resolve => { finish = resolve; });
  fireEvent.click(screen.getByRole("button", { name: "选择全部 21 项" }));
  await waitFor(() => expect(inventoryUrls.at(-1)).toMatch(/page_size=50.*shop=shopA/));
  shops.pop();
  act(() => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  await screen.findByText(/批量目标店铺已变化/);
  await act(async () => finish());
  await waitFor(() => expect((screen.getByRole("button", { name: /^刷\s*新$/ }) as HTMLButtonElement).disabled).toBe(false));
  expect(screen.getByText("共选 0 项")).toBeTruthy();
}, 30_000);
