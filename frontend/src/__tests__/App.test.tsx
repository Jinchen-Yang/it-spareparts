// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import App from "../App";
import { onUnauthorized, setCsrfToken, type Pn, type User } from "../api";

const user: User = { id: "staff-1", username: "worker", display_name: "员工甲", role: "user", active: true, created_at: "2026-10-11T00:00:00Z" };
const product: Pn = {
  id: "pn-1", pn_norm: "PN-001", pn_display: "PN-001", source: "self", fill_status: "pending", confidence: null,
  brand: "", category_major: "", category_minor: "", summary: "", specs: { 容量: "32 GB", 频率: 2400, 接口: { 类型: "DDR4", 通道: [1, 2] } }, has_image: false, main_image: null, gallery_revision: 0, images: [], candidates: [],
  created_at: "2026-10-11T00:00:00Z", updated_at: "2026-10-11T00:00:00Z",
  skus: ["good", "bad"].map((grade) => ({ id: `sku-${grade}`, pn_id: "pn-1", grade: grade as "good" | "bad", title: "", description: "", qty_on_hand: 0, stock_revision: 0, desc_status: "pending", desc_confidence: null })),
};
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const session = () => json({ user, csrf_token: "offline-csrf" });
const page = () => json({ items: [product], total: 1, page: 1, page_size: 20 });

function renderApp() {
  return render(<ConfigProvider locale={zhCN} theme={{ token: { motion: false } }}><App /></ConfigProvider>);
}

beforeEach(() => {
  configure({ asyncUtilTimeout: 10_000 });
  window.history.replaceState({}, "", "/pn");
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  const computedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computedStyle(element));
});

afterEach(() => {
  cleanup();
  setCsrfToken(null);
  onUnauthorized(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("登录与 PN 商品", () => {
  it("登录后显示零库存 PN，并携带 CSRF 新建 PN 后打开详情", async () => {
    const created = { ...product, id: "pn-new", pn_norm: "NEW-PN", pn_display: "new-pn", specs: {} };
    const fetchStub = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/api/auth/me") return json({ detail: "尚未登录" }, 401);
      if (path === "/api/auth/login") return session();
      if (path.startsWith("/api/pn?")) return page();
      if (path === "/api/pn" && init?.method === "POST") return json(created, 201);
      if (path === "/api/pn/pn-new") return json(created);
      throw new Error(`未登记请求：${path}`);
    });
    vi.stubGlobal("fetch", fetchStub);
    renderApp();
    await screen.findByRole("heading", { name: "登录备件图库" });
    fireEvent.change(screen.getByLabelText("账号"), { target: { value: " worker " } });
    fireEvent.change(screen.getByLabelText("密码"), { target: { value: "password-42" } });
    fireEvent.click(screen.getByRole("button", { name: /登\s*录/ }));
    await screen.findByRole("link", { name: "查看 PN-001" });
    expect(screen.getByText("共 1 个 PN · 包含零库存商品")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "账号管理" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "新建 PN" }));
    const dialog = await screen.findByRole("dialog", { name: "新建 PN" });
    fireEvent.change(within(dialog).getByLabelText("PN 编号"), { target: { value: " new-pn " } });
    fireEvent.click(within(dialog).getByRole("button", { name: "确认新建" }));
    await screen.findByRole("heading", { name: "new-pn" });
    const create = fetchStub.mock.calls.find(([path, init]) => path === "/api/pn" && init?.method === "POST");
    expect(JSON.parse(String(create?.[1]?.body))).toEqual({ pn_display: "new-pn" });
    expect(new Headers(create?.[1]?.headers).get("X-CSRF-Token")).toBe("offline-csrf");
    expect(create?.[1]?.credentials).toBe("same-origin");
    expect(document.querySelector('input[type="password"]')).toBeNull();
  }, 60_000);

  it("编辑简介、参数和好坏件描述，保留已有复杂参数的值与类型", async () => {
    window.history.replaceState({}, "", "/pn/pn-1");
    let savedBody: Record<string, unknown> | undefined;
    const fetchStub = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/api/auth/me") return session();
      if (path === "/api/pn/pn-1" && init?.method === "GET") return json(product);
      if (path === "/api/pn/pn-1" && init?.method === "PATCH") {
        savedBody = JSON.parse(String(init.body));
        return json({ ...product, ...savedBody, fill_status: "confirmed" });
      }
      throw new Error(`未登记请求：${path}`);
    });
    vi.stubGlobal("fetch", fetchStub);
    renderApp();
    await screen.findByRole("heading", { name: "PN-001" });
    fireEvent.click(screen.getByRole("button", { name: "编辑商品资料" }));
    const dialog = await screen.findByRole("dialog", { name: "编辑商品资料" });
    fireEvent.change(within(dialog).getByLabelText("商品简介"), { target: { value: "服务器内存" } });
    fireEvent.change(within(dialog).getByLabelText("好件标题"), { target: { value: "内存好件" } });
    fireEvent.change(within(dialog).getByLabelText("好件描述", { selector: "textarea" }), { target: { value: "功能正常" } });
    const parameterValues = within(dialog).getAllByLabelText("参数值") as HTMLInputElement[];
    expect(parameterValues[2].readOnly).toBe(true);
    fireEvent.change(parameterValues[1], { target: { value: "2666" } });
    fireEvent.click(within(dialog).getByRole("tab", { name: "坏件描述" }));
    fireEvent.change(within(dialog).getByLabelText("坏件描述", { selector: "textarea" }), { target: { value: "无法使用，仅供维修" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存资料" }));
    await screen.findByText("商品资料已保存，状态为已确认。");
    expect(savedBody?.summary).toBe("服务器内存");
    expect(savedBody?.specs).toEqual({ 容量: "32 GB", 频率: 2666, 接口: { 类型: "DDR4", 通道: [1, 2] } });
    expect(savedBody?.skus).toEqual([{ grade: "good", title: "内存好件", description: "功能正常" }, { grade: "bad", title: "", description: "无法使用，仅供维修" }]);
    expect(screen.queryByRole("dialog")).toBeNull();
  }, 60_000);

  it("退出失败即隐藏商品，重试成功后留在登录页", async () => {
    let logoutAttempts = 0;
    const fetchStub = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/api/auth/me") return session();
      if (path.startsWith("/api/pn?")) return page();
      if (path === "/api/auth/logout") {
        logoutAttempts += 1;
        if (logoutAttempts === 1) throw new TypeError("offline");
        return new Response(null, { status: 204 });
      }
      throw new Error(`未登记请求：${path}`);
    });
    vi.stubGlobal("fetch", fetchStub);
    renderApp();
    await screen.findByRole("link", { name: "查看 PN-001" });
    fireEvent.click(screen.getByRole("button", { name: "退出登录" }));
    await screen.findByText("退出尚未完成");
    expect(screen.queryByText("PN-001")).toBeNull();
    expect(screen.queryByText("员工甲")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "重试退出" }));
    await screen.findByRole("heading", { name: "登录备件图库" });
    expect(logoutAttempts).toBe(2);
  }, 30_000);
});
