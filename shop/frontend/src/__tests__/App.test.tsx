// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import App from "../App";
import { onUnauthorized, setCsrfToken, type Pn, type User } from "../api";

const user: User = { id: "staff-1", username: "worker", display_name: "员工甲", role: "user", active: true, can_view_purchase: false, created_at: "2026-10-11T00:00:00Z" };
const product: Pn = {
  id: "pn-1", pn_norm: "PN-001", pn_display: "PN-001", source: "self", fill_status: "pending", confidence: null,
  brand: "", category_major: "", category_minor: "", summary: "", specs: { 容量: "32 GB", 频率: 2400, 接口: { 类型: "DDR4", 通道: [1, 2] } }, has_image: false, main_image: null, gallery_revision: 0, images: [], candidates: [],
  created_at: "2026-10-11T00:00:00Z", updated_at: "2026-10-11T00:00:00Z",
  skus: ["good", "bad"].map((grade) => ({ id: `sku-${grade}`, pn_id: "pn-1", grade: grade as "good" | "bad", title: "", description: "", qty_on_hand: grade === "good" ? 1 : 0, stock_revision: 0, desc_status: "pending", desc_confidence: null })),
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
  it("电脑主导航收起次要入口，更多菜单保留普通员工的原有入口", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (input === "/api/auth/me") return session();
      if (String(input).startsWith("/api/pn?")) return page();
      throw new Error(`未登记请求：${input}`);
    }));
    renderApp();
    const navigation = await screen.findByRole("navigation", { name: "主导航" });
    expect(within(navigation).getAllByRole("link").map((entry) => entry.textContent)).toEqual(["商品", "拍照建档", "共享收件箱"]);
    fireEvent.click(within(navigation).getByRole("button", { name: "更多" }));
    const menu = await screen.findByRole("menu");
    expect(within(menu).getAllByRole("link").map((entry) => entry.textContent)).toEqual(["机型备件池", "资料待办", "批量上传", "库存", "PN 合并", "库存上架"]);
    expect(within(menu).getByRole("link", { name: "机型备件池" }).getAttribute("href")).toBe("/model-parts");
    expect(within(menu).queryByRole("link", { name: "账号管理" })).toBeNull();
    expect(within(menu).queryByRole("link", { name: "Excel 协作表" })).toBeNull();
  }, 30_000);

  it("登录后默认显示有库存视图，并携带 CSRF 新建 PN 后打开详情", async () => {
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
    expect(screen.getByText("共 1 个有库存 PN")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "账号管理" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Excel 协作表" })).toBeNull();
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

  it.each(["/cycle-sell", "/warehouse"])("非管理员打开 %s 回到商品页", async (path) => {
    window.history.replaceState({}, "", path);
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (input === "/api/auth/me") return session();
      if (String(input).startsWith("/api/pn?")) return page();
      throw new Error(`未登记请求：${input}`);
    }));
    renderApp();
    await screen.findByRole("link", { name: "查看 PN-001" });
    expect(screen.queryByText(/维修送过来的货按维修来源入库/)).toBeNull();
    expect(window.location.pathname).toBe("/pn");
  }, 30_000);

  it("管理员协作表入口执行普通页面导航，不拦截为自建 React 页面", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/api/auth/me") return json({ user: { ...user, role: "admin" }, csrf_token: "offline-csrf" });
      if (path.startsWith("/api/pn?")) return page();
      throw new Error(`未登记请求：${path}`);
    }));
    renderApp();
    fireEvent.click(await screen.findByRole("button", { name: "更多" }));
    const entry = await screen.findByRole("link", { name: "Excel 协作表" });
    expect(entry.getAttribute("href")).toBe("/collaboration");
    let intercepted: boolean | undefined;
    // 下拉菜单阻止事件继续冒泡到 document；在 portal root 的 React handler 后检查。
    const portalRoot = entry.closest(".ant-dropdown")!.parentElement!;
    portalRoot.addEventListener("click", (event) => {
      intercepted = event.defaultPrevented;
      event.preventDefault();
    }, { once: true });
    fireEvent.click(entry);
    expect(intercepted).toBe(false);
    expect(window.location.pathname).toBe("/pn");
  }, 30_000);

  it("手机底栏保留三个原名入口，管理员从更多抽屉访问次要入口和退出登录", async () => {
    window.history.replaceState({}, "", "/m/pn?grade=bad");
    vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: query === "(max-width: 700px)", media: query, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() })));
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (input === "/api/auth/me") return json({ user: { ...user, role: "admin" }, csrf_token: "offline-csrf" });
      if (input === "/api/auth/logout") return new Response(null, { status: 204 });
      if (String(input).startsWith("/api/pn?")) return page();
      throw new Error(`未登记请求：${input}`);
    }));
    renderApp();
    const navigation = await screen.findByRole("navigation", { name: "手机主导航" });
    expect(within(navigation).getAllByRole("link").map((entry) => entry.textContent)).toEqual(["商品", "拍照建档", "共享收件箱"]);
    expect(within(navigation).getByRole("link", { name: "商品" }).getAttribute("href")).toBe("/m/pn?grade=bad");
    const header = screen.getByRole("banner");
    expect(within(header).queryByRole("navigation")).toBeNull();
    expect(within(header).queryByRole("button", { name: "退出登录" })).toBeNull();
    expect(within(header).getByText("商品")).toBeTruthy();
    fireEvent.click(within(navigation).getByRole("button", { name: "更多" }));
    // AntD 在 test 环境将两个抽屉的标题 ID 都设为 test-id；按可见对话框核对标题。
    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).getByText("更多")).toBeTruthy();
    expect(within(drawer).getAllByRole("link").map((entry) => entry.textContent)).toEqual(["机型备件池", "资料待办", "批量上传", "库存", "PN 合并", "Excel 协作表", "账号管理", "维修可买", "库房管理", "库存上架"]);
    expect(within(drawer).getByRole("link", { name: "库房管理" }).getAttribute("href")).toBe("/warehouse");
    expect(within(drawer).getByText("员工甲")).toBeTruthy();
    fireEvent.click(within(drawer).getByRole("button", { name: "退出登录" }));
    await screen.findByRole("heading", { name: "登录备件图库" });
    expect(screen.queryByRole("navigation", { name: "手机主导航" })).toBeNull();
  }, 30_000);

  it("独立库房启用后，PN 保留资料编辑和历史流水，关闭旧盘点与合并入口", async () => {
    window.history.replaceState({}, "", "/pn/pn-1");
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (input === "/api/auth/me") return json({ user: { ...user, role: "admin", inventree_enabled: true }, csrf_token: "offline-csrf" });
      if (input === "/api/pn/pn-1") return json(product);
      throw new Error(String(input));
    }));
    renderApp();
    await screen.findByRole("heading", { name: "PN-001" });
    expect(screen.getByRole("link", { name: "库房管理" }).getAttribute("href")).toBe("/warehouse?q=PN-001");
    expect(screen.getByRole("button", { name: "编辑商品资料" })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "历史数量流水" })).toHaveLength(2);
    expect(screen.queryByText("盘点改数")).toBeNull();
    expect(screen.queryByText("合并 PN 别名")).toBeNull();
  }, 30_000);

  it.each([true, false])("单库只允许未接管 PN 使用旧盘点，绑定状态 %s", async (bound) => {
    window.history.replaceState({}, "", "/pn/pn-1");
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (input === "/api/auth/me") return json({ user: { ...user, role: "admin", inventree_enabled: true, inventree_backend: "shop" }, csrf_token: "offline-csrf" });
      if (input === "/api/pn/pn-1") return json({ ...product, warehouse_bound: bound });
      throw new Error(String(input));
    }));
    renderApp();
    await screen.findByRole("heading", { name: "PN-001" });
    expect(screen.queryAllByText("盘点改数").length > 0).toBe(!bound);
    expect(screen.queryByText("合并 PN 别名")).toBeNull();
  }, 30_000);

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
    await screen.findByText("本次人工修改已保存并受保护；资料完整度仍按实际缺项显示。");
    expect(savedBody?.summary).toBe("服务器内存");
    expect(savedBody?.expected_catalog_revision).toBe(0);
    expect(savedBody?.specs_patch).toEqual({ 频率: 2666 });
    expect(savedBody?.specs).toBeUndefined();
    expect(savedBody?.skus).toEqual([{ grade: "good", title: "内存好件", description: "功能正常" }, { grade: "bad", description: "无法使用，仅供维修" }]);
    expect(screen.queryByRole("dialog")).toBeNull();
  }, 60_000);

  it("中文参数与品类只影响显示，修改核数仍按原键增量保存", async () => {
    window.history.replaceState({}, "", "/pn/pn-1");
    const englishProduct = { ...product, category_major: "processor", category_minor: "server processor", summary: "Original processor description", display_summary: "服务器处理器 32核", specs: { cores: 32, interface: "PCIe 4.0", platform: "server" } };
    let savedBody: Record<string, unknown> | undefined;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (input === "/api/auth/me") return session();
      if (input === "/api/pn/pn-1" && init?.method === "GET") return json(englishProduct);
      if (input === "/api/pn/pn-1" && init?.method === "PATCH") {
        savedBody = JSON.parse(String(init.body));
        return json({ ...englishProduct, specs: { ...englishProduct.specs, cores: 64 } });
      }
      throw new Error(`未登记请求：${input}`);
    }));
    renderApp();
    expect(await screen.findByText("服务器处理器 32核")).toBeTruthy();
    expect(screen.getByText("32核")).toBeTruthy();
    expect(screen.getByText("PCIe 4.0")).toBeTruthy();
    expect(screen.getByText("查看原始简介")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "编辑商品资料" }));
    const dialog = await screen.findByRole("dialog", { name: "编辑商品资料" });
    expect((within(dialog).getByLabelText("品类大类") as HTMLInputElement).value).toBe("处理器");
    expect((within(dialog).getByLabelText("品类小类") as HTMLInputElement).value).toBe("服务器处理器");
    expect((within(dialog).getByLabelText("商品简介") as HTMLInputElement).value).toBe(englishProduct.summary);
    const names = within(dialog).getAllByLabelText("参数名") as HTMLInputElement[];
    const values = within(dialog).getAllByLabelText("参数值") as HTMLInputElement[];
    expect(names.map((input) => input.value)).toEqual(["核数", "接口", "适用平台"]);
    expect(values.map((input) => input.value)).toEqual(["32", "PCIe 4.0", "服务器"]);
    fireEvent.change(values[0], { target: { value: "64" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存资料" }));
    await screen.findByText("本次人工修改已保存并受保护；资料完整度仍按实际缺项显示。");
    expect(savedBody).toEqual({ expected_catalog_revision: 0, specs_patch: { cores: 64 } });
  }, 30_000);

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
