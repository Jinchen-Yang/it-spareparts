// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import { setCsrfToken, type WarehousePn, type WarehouseSku } from "../api";
import { PageCacheProvider } from "../cache/PageCache";
import WarehousePage from "../pages/WarehousePage";
import { parsePrice, validateMovement, validateSerials } from "../pages/warehouse/stock";

vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "admin-a", role: "admin" } }) }));

beforeEach(() => {
  configure({ asyncUtilTimeout: 10_000 });
  const computedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computedStyle(element));
  vi.stubGlobal("matchMedia", vi.fn((media: string) => ({
    matches: false, media, onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })));
  setCsrfToken("synthetic");
});

afterEach(() => {
  cleanup();
  setCsrfToken(null);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const good: WarehouseSku = {
  sku_id: "sg", grade: "good", title: "测试盘", description: "检测正常", desc_status: "ai_filled",
  price_cents: 1289, image_ids: [], offer_version: 2, qty_on_hand: 6,
  balance: { sku_id: "sg", version: 5, tracked: false, on_hand: 3, available: 0, reserved: 1, locations: [
    { location: "A1", quantity: 1, reserved: 1, serials: [] }, { location: "HOLD", quantity: 2, reserved: 0, serials: [] },
  ] },
};
const bad: WarehouseSku = { ...good, sku_id: "sb", title: "故障盘", description: "无法开机",
  grade: "bad", balance: null, qty_on_hand: 1, price_cents: null };
const base: WarehousePn = { pn_id: "part-1", pn: "PN123", tracked: false, skus: [bad, good] };
const dialog = () => within(screen.getByRole("dialog"));
const click = (name: string) => fireEvent.click(dialog().getByRole("button", { name }));
const fill = (name: string, value: string) => fireEvent.change(dialog().getByLabelText(name), { target: { value } });
const response = (value: unknown, status = 200) => Response.json(value, { status });

interface Write { path: string; body: Record<string, unknown> | null; method: string; csrf: string | null }
function mount(item = base, handle?: (request: Write) => Response, enabled = true) {
  const writes: Write[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: string, options: RequestInit) => {
    if (path.startsWith("/api/warehouse/skus?")) return response({ enabled, items: [item], total: 1, page: 1, page_size: 20 });
    const method = options.method ?? "GET";
    const call = { path, body: options.body ? JSON.parse(String(options.body)) : null,
      method, csrf: new Headers(options.headers).get("X-CSRF-Token") };
    if (method !== "GET") writes.push(call);
    if (handle) return handle(call);
    throw new Error("未登记请求 " + path);
  }));
  render(<MemoryRouter><ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}>
    <PageCacheProvider><WarehousePage /></PageCacheProvider>
  </ConfigProvider></MemoryRouter>);
  return writes;
}

it("未启用时仅指向原有库存入口", async () => {
  mount(base, undefined, false);
  await screen.findByText("库房管理未启用");
  expect(screen.getByRole("link", { name: "导入入库" }).getAttribute("href")).toBe("/imports");
  expect(screen.queryByText("库存操作")).toBeNull();
}, 30_000);

it("同 PN 两档区分可售为零和库存未知，不使用商城原账替代", async () => {
  mount();
  const known = within(await screen.findByRole("region", { name: "PN123 好件" }));
  const unknown = within(screen.getByRole("region", { name: "PN123 坏件" }));
  expect(known.getByText("可售").nextElementSibling?.textContent).toBe("0");
  expect(known.getByText("在手").nextElementSibling?.textContent).toBe("3");
  expect(known.getByText("待检").nextElementSibling?.textContent).toBe("2");
  expect(known.getByDisplayValue("12.89")).toBeTruthy();
  expect(unknown.getByPlaceholderText("未定价")).toBeTruthy();
  expect(unknown.getByText("在手").nextElementSibling?.textContent).toBe("未知");
  expect(unknown.getByRole("button", { name: "库存操作" }).hasAttribute("disabled")).toBe(true);
}, 30_000);

it("两档展示各自的首图，自动选图可预览且改价不固化图片", async () => {
  const front = { id: "a", url: "/img/front" };
  const back = { id: "b", url: "/img/back" };
  const item = { ...base, skus: [
    { ...good, preview_images: [front, back] },
    { ...bad, image_ids: ["b"], preview_images: [back] },
  ] };
  const writes = mount(item, () => response({ ...good, price_cents: 1200, offer_version: 3 }));
  const cover = await screen.findByAltText("PN123 好件 封面");
  expect(cover.getAttribute("src")).toBe(front.url);
  expect(screen.getByAltText("PN123 坏件 封面").getAttribute("src")).toBe(back.url);
  expect(screen.getByRole("button", { name: "查看 PN123 好件 商品图，共 2 张" })).toBeTruthy();
  fireEvent.error(cover);
  expect(screen.getByText("加载失败")).toBeTruthy();
  const price = screen.getByLabelText("PN123 好件默认售价（元）");
  act(() => price.focus());
  fireEvent.change(price, { target: { value: "12" } });
  fireEvent.keyDown(price, { key: "Enter" });
  await screen.findByText("已保存");
  expect(document.activeElement).toBe(screen.getByLabelText("PN123 坏件默认售价（元）"));
  expect(writes.map((w) => w.body)).toEqual([{ expected_version: 2, image_ids: [], price_cents: 1200 }]);
}, 30_000);

it("区分无图和失效的手选图，不用图片 ID 拼接预览链接", async () => {
  mount({ ...base, skus: [{ ...good, preview_images: [] }, { ...bad, image_ids: ["b"], preview_images: [] }] });
  expect(await screen.findByText("暂无图")).toBeTruthy();
  expect(screen.getByText("选图失效")).toBeTruthy();
  expect(screen.queryByAltText(/封面/)).toBeNull();
});

it("行内回车和失焦各保存一次，只改本档售价并保留选图顺序", async () => {
  const item = { ...base, skus: [{ ...good, image_ids: ["d", "a"] }, { ...bad, offer_version: 0 }] };
  const writes = mount(item, ({ path, body }) => {
    const sku = item.skus.find((s) => path.endsWith(`/${s.sku_id}/offer`))!;
    sku.price_cents = Number(body?.price_cents);
    sku.offer_version++;
    return response(sku);
  });
  const first = await screen.findByLabelText("PN123 好件默认售价（元）");
  const second = screen.getByLabelText("PN123 坏件默认售价（元）");
  act(() => first.focus());
  fireEvent.change(first, { target: { value: "12.3" } });
  fireEvent.keyDown(first, { key: "Enter" });
  act(() => second.focus());
  await screen.findByDisplayValue("12.30");
  fireEvent.change(second, { target: { value: "5" } });
  act(() => second.blur());
  await screen.findByDisplayValue("5.00");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(writes).toEqual([
    { method: "PUT", path: "/api/warehouse/skus/sg/offer", csrf: "synthetic",
      body: { expected_version: 2, image_ids: ["d", "a"], price_cents: 1230 } },
    { method: "PUT", path: "/api/warehouse/skus/sb/offer", csrf: "synthetic",
      body: { expected_version: 0, image_ids: [], price_cents: 500 } },
  ]);
}, 30_000);

it("行内售价留空、无效、未变化或按 Esc 放弃时不写入", async () => {
  const writes = mount();
  const price = await screen.findByLabelText("PN123 好件默认售价（元）");
  for (const value of ["", "0", "12.345", "1000000.01", "12.89", "19"]) {
    act(() => price.focus());
    fireEvent.change(price, { target: { value } });
    if (value === "19") fireEvent.keyDown(price, { key: "Escape" });
    act(() => price.blur());
  }
  expect(screen.getByDisplayValue("12.89")).toBeTruthy();
  expect(writes).toHaveLength(0);
}, 30_000);

it("行内售价冲突保留输入，核对后用最新版本和选图保存", async () => {
  const item = { ...base, skus: [good, bad] };
  const writes = mount(item, () => {
    if (item.skus[0].offer_version === 3) {
      item.skus[0] = { ...item.skus[0], offer_version: 4, price_cents: 1870 };
      return response(item.skus[0]);
    }
    item.skus[0] = { ...good, offer_version: 3, price_cents: 1900, image_ids: ["b"] };
    return response({ detail: "该档的价格或选图已变更，请刷新核对后重试" }, 409);
  });
  const price = await screen.findByLabelText("PN123 好件默认售价（元）");
  act(() => price.focus());
  fireEvent.change(price, { target: { value: "18.70" } });
  act(() => price.blur());
  await screen.findByText(/价格或选图已变更/);
  const confirm = await screen.findByRole("button", { name: "保存输入价" });
  expect(screen.getByDisplayValue("18.70")).toBeTruthy();
  act(() => price.focus());
  act(() => price.blur());
  expect(writes).toHaveLength(1);
  fireEvent.click(confirm);
  await screen.findByText("已保存");
  expect(writes[1].body).toEqual({ expected_version: 3, image_ids: ["b"], price_cents: 1870 });
}, 30_000);

it("期初待核对只能按原始参数重试，库存操作仍停用", async () => {
  const writes = mount({ ...base, tracked: null, binding_pending: true });
  await screen.findByText("期初待核对");
  expect(screen.getAllByRole("button", { name: "库存操作" }).every((button) => button.hasAttribute("disabled"))).toBe(true);
  fireEvent.click(screen.getByText("按原单重试"));
  expect(dialog().getByText(/复用原单号/)).toBeTruthy();
  expect(writes).toHaveLength(0);
}, 30_000);

it("绑定原库存须逐档核对，SN 不可跨档重复，默认入 HOLD", async () => {
  const item = { ...base, tracked: null, skus: [{ ...good, balance: null, qty_on_hand: 2 }, bad] };
  const writes = mount(item, () => response(item));
  fireEvent.click(await screen.findByText("绑定库存"));
  fireEvent.click(dialog().getByText("逐件追踪 SN"));
  fill("好件期初 SN", "S1\nS2"); fill("坏件期初 SN", "S1");
  click("核对操作");
  expect(dialog().getByText(/相同的 SN/)).toBeTruthy();
  fill("坏件期初 SN", "S3"); fill("坏件期初库位", "B1");
  click("核对操作");
  expect(dialog().getByText(/请先核对商城原数量/)).toBeTruthy();
  fireEvent.click(dialog().getByRole("checkbox"));
  click("核对操作");
  expect(writes).toHaveLength(0);
  click("确认入账");
  await screen.findByText(/期初已登记/);
  expect(writes).toEqual([{ path: "/api/warehouse/bind", method: "POST", csrf: "synthetic", body: {
    request_id: expect.any(String), pn_id: base.pn_id, tracked: true, opening: [
      { sku_id: "sg", quantity: 2, location: "HOLD", serials: ["S1", "S2"] },
      { sku_id: "sb", quantity: 1, location: "B1", serials: ["S3"] },
    ],
  } }]);
}, 30_000);

it("移库超时仅以相同单号和内容重试，并显示已核对凭证", async () => {
  const writes: Write[] = mount(base, ({ body }) => writes.length === 1 ? response({}, 504)
    : response({ request_id: body?.request_id, replayed: true }));
  fireEvent.click((await screen.findAllByText("库存操作"))[0]);
  fireEvent.click(dialog().getByText("移库"));
  fill("原库位", "hold"); fill("目标库位", "B1"); fill("本次件数", "2"); fill("操作原因或相关单号", "验收合格");
  click("核对操作"); click("确认入账");
  await screen.findByText(/结果未知/);
  expect(dialog().queryByText("返回修改")).toBeNull();
  const retry = await dialog().findByRole("button", { name: "重试原请求" });
  expect(writes).toHaveLength(1);
  fireEvent.click(retry);
  await screen.findByText(/已核对原凭证/);
  expect(writes).toHaveLength(2);
  expect(writes[0]).toEqual(writes[1]);
  expect(writes[0]).toMatchObject({ path: "/api/warehouse/commands", method: "POST", csrf: "synthetic", body: {
    request_id: expect.any(String), action: "transfer", sku_id: "sg", location: "HOLD", destination: "B1",
    expected_version: 5, notes: "验收合格", quantity: 2, serials: [],
  } });
}, 30_000);

it("库存版本冲突需保留输入、刷新并重新核对盘点零件数", async () => {
  const next = { ...base, skus: [{ ...good, balance: { ...good.balance!, version: 5 } }, bad] };
  let first = true;
  const writes = mount(next, ({ body }) => {
    if (!first) return response({ request_id: body?.request_id, replayed: false });
    first = false;
    next.skus[0] = { ...good, balance: { ...good.balance!, version: 6 } };
    return response({ detail: "库存版本已变更" }, 409);
  });
  fireEvent.click((await screen.findAllByText("库存操作"))[0]);
  fireEvent.click(dialog().getByText("盘点"));
  fill("库位", "HOLD"); fill("该库位实盘总数（件）", "0"); fill("操作原因或相关单号", "月末复核");
  click("核对操作"); click("确认入账");
  await screen.findByText("库存版本已变更");
  click("刷新库存");
  await screen.findByText(/已刷新库存并保留输入/);
  expect(writes).toHaveLength(1);
  click("核对操作"); click("确认入账");
  await screen.findByText(/盘点已登记/);
  expect(writes[1].body).toMatchObject({ quantity: 0, action: "count", expected_version: 6 });
  expect(writes[0].body?.request_id).not.toBe(writes[1].body?.request_id);
}, 30_000);

it("接受未改动的 AI 文案时提交本档标题和描述，价格选图独立保存", async () => {
  const gallery = ["a", "b", "c", "d"].map((id) => ({
    id, status: "gallery", thumb_url: "/" + id, thumbnail_status: "ready", is_defect: id === "b", has_foreign_watermark: id === "c",
  }));
  const writes = mount(base, ({ path, method }) => {
    if (path === "/api/pn/part-1") return response({ id: base.pn_id, catalog_revision: 8,
      skus: base.skus.map((s) => ({ ...s, id: s.sku_id, desc_status: method === "PATCH" ? "confirmed" : "ai_filled" })), images: gallery });
    return response({ ...good, image_ids: ["d", "a"], price_cents: 1230, offer_version: 3 });
  });
  fireEvent.click((await screen.findAllByText("资料与售价"))[0]);
  await screen.findByText("确认并保存文案");
  click("确认并保存文案");
  await screen.findByText(/本档文案已保存/);
  expect(writes).toEqual([{ method: "PATCH", path: "/api/pn/part-1", csrf: "synthetic", body: {
    expected_catalog_revision: 8, skus: [{ grade: "good", title: good.title, description: good.description }],
  } }]);
  expect(dialog().getAllByRole("img").map((img) => img.getAttribute("src")).filter(Boolean)).toEqual(["/a", "/d"]);
  fill("默认售价（元）", "12.345"); click("保存价格和选图");
  await screen.findByText(/最多两位小数/);
  expect(writes).toHaveLength(1);
  fill("默认售价（元）", "12.3"); click("图 2"); click("图 1"); click("保存价格和选图");
  await screen.findByText(/默认售价和选图已保存/);
  expect(writes[1]).toEqual({ path: "/api/warehouse/skus/sg/offer", method: "PUT", csrf: "synthetic",
    body: { expected_version: 2, image_ids: ["d", "a"], price_cents: 1230 } });
}, 30_000);

it("改判流水显示本档转入和在手变化", async () => {
  mount(base, () => response({ items: [{ request_id: "ref", sku_id: "sg", action: "regrade", from_sku_id: "sb",
    quantity: 2, before: 1, after: 3, serials: [], created_at: "2026-10-30T00:00:00Z", actor: "test", notes: "复检通过" }] }));
  fireEvent.click((await screen.findAllByText("库存流水"))[0]);
  await screen.findByText("改判转入 2 件");
  expect(screen.getByText("在手 1 → 3 件")).toBeTruthy();
}, 30_000);

it("仅允许核对异常订单，提交重试后不显示已扣量", async () => {
  const writes = mount(base, ({ method }) => method === "POST" ? response({ order_no: "O1", status: "pending" }, 202)
    : response({ enabled: true, page: 1, page_size: 20, total: 2, cursor: null,
      items: ["review", "done"].map((sync_status, index) => ({
        order_no: "O" + (index + 1), sync_status, stock_status: "none", updated_at: "2026-10-30T00:00:00Z",
        order_status: 12, quantity: 1, reason: index ? null : "库存不足", refund_status: 0,
      })) }));
  fireEvent.click(await screen.findByText("订单核对"));
  await screen.findByText("库存不足");
  click("重新同步");
  await screen.findByText(/已提交重新同步/);
  expect(writes).toEqual([{ path: "/api/xgj/orders/O1/retry", method: "POST", body: null, csrf: "synthetic" }]);
  expect(dialog().queryByText("已出库")).toBeNull();
}, 30_000);

it("数量模式保护订单占用，追踪模式核对 SN，售价只存整数分", async () => {
  const entry = { sku_id: "sg", quantity: 1, location: "A1", serials: [] };
  expect(validateMovement({ ...entry, location: "HOLD" }, "issue", good, "")).toContain("待检");
  const tracked = { ...good, balance: { ...good.balance!, tracked: true,
    locations: [{ location: "A1", quantity: 2, reserved: 0, serials: ["a", "b"] }] } };
  expect(validateMovement({ ...entry, serials: ["a"] }, "count", tracked, "")).toContain("逐件收发");
  expect(validateMovement({ ...entry, serials: ["z"] }, "transfer", tracked, "A2")).toContain("不在本库位");
  expect(validateMovement({ ...entry, serials: ["a"] }, "regrade", tracked, "")).toBeUndefined();
  expect(validateMovement(entry, "regrade", good, "")).toContain("数量不足");
  expect(validateMovement({ ...entry, quantity: 0 }, "count", good, "")).toContain("低于订单占用");
  expect(validateMovement({ ...entry, quantity: 1.2 }, "receive", good, "")).toContain("整数");
  expect(validateSerials(["A", "A"], 2)).toContain("重复");
  expect(validateSerials([], 501)).toContain("500");
  expect(validateSerials(["A"], 2)).toContain("需要 2 个");
  expect(parsePrice("")).toBeNull();
  expect(parsePrice("0.29")).toBe(29);
  expect(parsePrice("1e5")).toBeNaN();
  expect(parsePrice("1000000.01")).toBeNaN();
});
