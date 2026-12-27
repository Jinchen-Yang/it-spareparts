// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, configure, fireEvent, render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import { setCsrfToken } from "../../api";
import { PageCacheProvider } from "../../cache/PageCache";
import WarehousePage from "../WarehousePage";

const mode = vi.hoisted(() => ({ unifiedMode: true, role: "admin" }));
vi.mock("../../deployment", async () => ({
  ...await vi.importActual<typeof import("../../deployment")>("../../deployment"),
  get unifiedMode() { return mode.unifiedMode; },
}));
vi.mock("../../auth/AuthContext", () => ({ useAuth: () => ({ user: { role: mode.role, id: "admin" } }) }));

const row = {
  handoff_id: "handoff-1", part_id: 8, pn: "PN-A", condition: "成品", qty: 4, received_qty: 1, remaining_qty: 3,
  status: "partial", version: 2, tracked: true, updated_at: "2026-12-24T10:00:00Z",
};
const click = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));
function mount(options: { tracked?: boolean | null; external?: boolean; timeout?: boolean; conflict?: boolean } = {}) {
  let current = { ...row, tracked: options.tracked === undefined ? true : options.tracked };
  const writes: { path: string; body: unknown; csrf: string | null }[] = [];
  const reads: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit) => {
    const path = url.replace(/^\/shop\//, "/");
    if (path.startsWith("/api/warehouse/skus?")) return Response.json({
      enabled: true, backend: options.external ? "external" : "shop", items: [], total: 0, page: 1, page_size: 20,
    });
    if (init.method === "POST") {
      writes.push({ path, body: JSON.parse(String(init.body)), csrf: new Headers(init.headers).get("X-CSRF-Token") });
      if (options.timeout && writes.length === 1) throw new Error("offline");
      if (options.conflict) return Response.json({ detail: "交接单已变更" }, { status: 409 });
      const reject = path.endsWith("/reject");
      current = { ...current, received_qty: reject ? 1 : 3, remaining_qty: reject ? 0 : 1,
        status: reject ? "rejected" : "partial", version: 3 };
      return Response.json({ ...current, event_id: "event-1", replayed: false });
    }
    reads.push(path);
    if (path === "/api/return-handoffs/handoff-1") return Response.json(current);
    if (path.startsWith("/api/return-handoffs?")) return Response.json({ items: [current], total: 1, page: 1, page_size: 20 });
    throw new Error("未知请求 " + url);
  }));
  render(<MemoryRouter><ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}>
    <PageCacheProvider><WarehousePage /></PageCacheProvider>
  </ConfigProvider></MemoryRouter>);
  return { writes, reads };
}

beforeEach(() => {
  vi.stubEnv("VITE_RETURN_HANDOFFS_ENABLED", "true");
  mode.unifiedMode = true;
  mode.role = "admin";
  setCsrfToken("test-csrf");
  configure({ asyncUtilTimeout: 5000 });
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn() })));
});
afterEach(() => { cleanup(); setCsrfToken(null); vi.unstubAllGlobals(); vi.unstubAllEnvs(); vi.restoreAllMocks(); });

it.each([true, false])("旧模式或扩展未启用时不访问交接接口（统一模式 %s）", async (unified) => {
  mode.unifiedMode = unified;
  if (unified) vi.stubEnv("VITE_RETURN_HANDOFFS_ENABLED", undefined);
  const { reads } = mount();
  await screen.findByText("批量入库");
  expect(screen.queryByText("维保返件")).toBeNull();
  expect(reads).toEqual([]);
});

it("非管理员看不到返件入口", async () => {
  mode.role = "user";
  const { reads } = mount();
  await screen.findByText("订单核对");
  expect(screen.queryByText("维保返件")).toBeNull();
  expect(reads).toEqual([]);
});

it("逐件追踪分次核收，回查超时原单并按相同请求复核重试", async () => {
  const { reads, writes } = mount({ timeout: true });
  await click("维保返件");
  await click("核收入库");
  expect(reads[0]).toContain("scope=open");
  fireEvent.change(screen.getByLabelText("本次核收数量"), { target: { value: "2" } });
  fireEvent.click(screen.getByText("好件"));
  const codes = screen.getByLabelText("本次 SN");
  fireEvent.change(codes, { target: { value: "A\nA" } });
  await click("核对入库");
  await screen.findByText(/SN 重复/);
  fireEvent.change(codes, { target: { value: "A\nB" } });
  await click("核对入库");
  expect(writes).toEqual([]);
  await click("确认核收");
  await screen.findByText("原单最新状态");
  expect(writes).toHaveLength(1);
  await click("按原请求重试");
  await screen.findByText(/累计已收 3 件/);
  expect(reads).toContain("/api/return-handoffs/handoff-1");
  expect(writes).toHaveLength(2);
  expect(writes[0]).toEqual({
    path: "/api/return-handoffs/handoff-1/receive", csrf: "test-csrf",
    body: { request_id: expect.any(String), version: 2, grade: "good", quantity: 2, serials: ["A", "B"] },
  });
  expect(writes[1]).toEqual(writes[0]);
}, 20000);

it("按数量管理不发送 SN，超量拦截，版本冲突先回查", async () => {
  const { reads, writes } = mount({ tracked: false, conflict: true });
  await click("维保返件");
  await click("核收入库");
  expect(screen.queryByLabelText("本次 SN")).toBeNull();
  fireEvent.click(screen.getByText("坏件"));
  const input = screen.getByLabelText("本次核收数量");
  fireEvent.change(input, { target: { value: "4" } });
  await click("核对入库");
  await screen.findByText(/最多核收 3 件/);
  expect(writes).toHaveLength(0);
  fireEvent.change(input, { target: { value: "2" } });
  await click("核对入库");
  await click("确认核收");
  await screen.findByText(/交接单已变更/);
  expect(reads).toContain("/api/return-handoffs/handoff-1");
  expect(writes[0].body).toEqual({ request_id: expect.any(String), version: 2, grade: "bad", quantity: 2, serials: [] });
  expect(screen.queryByText("按原请求重试")).toBeNull();
}, 20000);

it.each([{ tracked: null }, { external: true }])("未绑定或外部库房禁止核收，仍可只拒收余量 %o", async (options) => {
  const { writes } = mount(options);
  await click("维保返件");
  const reject = await screen.findByRole("button", { name: "拒收余量" });
  expect(screen.queryByText("核收入库")).toBeNull();
  fireEvent.click(reject);
  expect(writes).toHaveLength(0);
  await screen.findByText(/确认拒收剩余 3 件/);
  await click("确认拒收");
  await screen.findByText(/已拒收 3 件/);
  expect(writes[0]).toEqual({
    path: "/api/return-handoffs/handoff-1/reject", csrf: "test-csrf",
    body: { request_id: expect.any(String), version: 2 },
  });
}, 15000);
