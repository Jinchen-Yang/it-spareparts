// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { focusManager } from "@tanstack/react-query";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import { setCsrfToken } from "../api";
import type { XgjInventoryItem } from "../api/xgj-listings";
import XgjInventoryPage from "../pages/XgjInventoryPage";

const item: XgjInventoryItem = {
  sku_id: "sku-a",
  pn_id: "part-a",
  pn: "MZ7LH960",
  quality: "good",
  description: "480G SATA 企业级",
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

function openInventory(snapshot: XgjInventoryItem, enabled = true) {
  const writes: { path: string; body: unknown }[] = [];
  let current = snapshot;
  vi.stubGlobal("fetch", vi.fn(async (url: string, options: RequestInit) => {
    if (url === "/api/cycle-sell/categories") return Response.json({ items: [{ id: "680108", name: "固态硬盘" }] });
    if (url.startsWith("/api/cycle-sell/inventory?")) return Response.json({ items: [current], total: 1, enabled });
    if (options.method === "POST" && url.startsWith("/api/cycle-sell/inventory/sku-a/")) {
      const body = typeof options.body === "string" ? JSON.parse(options.body) : null;
      writes.push({ path: url, body });
      if (body?.expected_revision !== current.listing_revision) {
        return Response.json({ detail: "挂牌状态已变化，请重新确认" }, { status: 409 });
      }
      current = { ...current, state: "queued" };
      return Response.json({ job_id: "job-a", status: "queued" });
    }
    throw new Error(`未登记请求 ${url}`);
  }));

  render(<MemoryRouter><ConfigProvider theme={{ token: { motion: false } }}>
    <XgjInventoryPage />
  </ConfigProvider></MemoryRouter>);
  return { writes, setSnapshot: (next: XgjInventoryItem) => { current = next; } };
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
  expect((screen.getByRole("button", { name: /^上\s*架$/ }) as HTMLButtonElement).disabled).toBe(true);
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
