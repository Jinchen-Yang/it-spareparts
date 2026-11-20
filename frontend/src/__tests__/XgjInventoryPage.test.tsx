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

beforeEach(() => {
  const computedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computedStyle(element));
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
  failure?: (sku: string) => Response | undefined | Promise<Response | undefined>, navigation = false) {
  const writes: { path: string; body: unknown }[] = [];
  let current = Array.isArray(snapshot) ? [...snapshot] : [snapshot];
  let readResponse: Response | undefined;
  vi.stubGlobal("fetch", vi.fn(async (url: string, options: RequestInit) => {
    if (url === "/api/cycle-sell/categories") return Response.json({ items: [{ id: "680108", name: "固态硬盘" }] });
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
  expect((screen.getByRole("button", { name: "更新挂牌" }) as HTMLButtonElement).disabled).toBe(true);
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
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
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
        shop: "京广回收服务器",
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
  expect(await screen.findByText("京广回收服务器 · 在售 21 件商品")).toBeTruthy();
  expect(screen.getByText("在售服务器 1")).toBeTruthy();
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

it("批量下架遇到连接中断时区分结果未知和未发送", async () => {
  const published: XgjInventoryItem = { ...item, state: "published", listing_id: "listing-a", listing_revision: "revision-a", publish_mode: "update" };
  const { writes, setReadResponse } = openInventory([published, { ...published, pn: "SECOND-PN", sku_id: "sku-b" }], true, () => {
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
