// @vitest-environment jsdom
import { afterAll, afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfigProvider } from "antd";
import App from "../App";
import { CONTRACT } from "../api";
import { onApiMutation, request, setCsrfToken } from "../api/client";
import * as deployment from "../deployment";
import { affectedPageKeys } from "../cache/PageCache";

vi.hoisted(() => {
  vi.stubEnv("VITE_UNIFIED_MODE", "true");
  vi.stubEnv("BASE_URL", "/shop/");
});
vi.mock("../pages/ProductListPage", () => ({ default: () => <div>商品列表<input aria-label="草稿" /></div> }));

const session = { user: { id: "shop-1", role: "admin", display_name: "员工甲" }, csrf_token: "shop-csrf" };
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
const next = encodeURIComponent("/shop/pn?q=a%26b#details");
const replace = vi.fn();
const fetchApi = vi.fn(async (path: string, _init?: RequestInit) => {
  if (path === "/shop/api/auth/me") return json(session);
  if (path === "/api/unified/me") return json({ shop: true, itsp: true, manage: true });
  if (path === "/api/unified/logout") return new Response(null, { status: 204 });
  return json({});
});
function mount() {
  render(<ConfigProvider theme={{ token: { motion: false } }}><App /></ConfigProvider>);
}
beforeEach(() => {
  window.history.replaceState({}, "", "/shop/pn?q=a%26b#details");
  localStorage.setItem("token", "itsp-1");
  vi.spyOn(deployment, "replacePage").mockImplementation(replace);
  vi.stubGlobal("fetch", fetchApi);
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
});
afterEach(() => {
  cleanup();
  setCsrfToken(null);
  localStorage.clear();
  sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});
afterAll(() => { vi.unstubAllEnvs(); });

it("无主站会话时直接回到登录页，不展示商城密码框", async () => {
  localStorage.removeItem("token");
  mount();
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/?next=" + next));
  expect(fetchApi).not.toHaveBeenCalled();
  expect(document.querySelector('input[type="password"]')).toBeNull();
});

it("已登录的商城深链有未读合并通知时先回统一入口，不挂载商城业务", async () => {
  fetchApi.mockResolvedValueOnce(json(session)).mockResolvedValueOnce(json({
    shop: true, itsp: true, manage: true, login_notice: true, login_notice_username: "employee-12",
  }));
  mount();
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/?next=" + next));
  expect(screen.queryByText("商品列表")).toBeNull();
  expect(fetchApi.mock.calls.map(([url]) => url)).toEqual(["/shop/api/auth/me", "/api/unified/me"]);
  expect(localStorage.getItem("token")).toBe("itsp-1");
});

it("原账号管理书签转到统一人员中心", async () => {
  window.history.replaceState({}, "", "/shop/accounts");
  fetchApi.mockResolvedValueOnce(json({ ...session, user: { ...session.user, role: "user" } }));
  mount();
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/accounts"));
  expect(fetchApi.mock.calls.some(([path]) => path.startsWith("/shop/api/users"))).toBe(false);
});

it.each([{ itsp: false, manage: true }, { itsp: true, manage: false }, {}])("无人员管理资格的商城管理员访问原书签时回到商城 %j", async grants => {
  window.history.replaceState({}, "", "/shop/accounts");
  fetchApi.mockResolvedValueOnce(json(session)).mockResolvedValueOnce(json({ shop: true, ...grants }));
  mount();
  await waitFor(() => expect(window.location.pathname).toBe("/shop/pn"));
  expect(replace).not.toHaveBeenCalled();
  expect(screen.queryByRole("link", { name: "账号管理" })).toBeNull();
});

it("仅加载 API 入口时完整登记四个可选返件交接接口", () => {
  expect(CONTRACT.filter(e => e.path.startsWith("/api/return-handoffs")).map(e => e.method + " " + e.path)).toEqual([
    "GET /api/return-handoffs",
    "GET /api/return-handoffs/{handoff_id}",
    "POST /api/return-handoffs/{handoff_id}/receive",
    "POST /api/return-handoffs/{handoff_id}/reject",
  ]);
});

it("商城 Cookie 仍有效但不属于当前主站令牌时，禁止打开业务页", async () => {
  fetchApi.mockResolvedValueOnce(json(session)).mockResolvedValueOnce(json({}, 401));
  mount();
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/?next=" + next));
  expect(fetchApi.mock.calls.map(([path]) => path)).toEqual(["/shop/api/auth/me", "/api/unified/me"]);
  expect(new Headers(fetchApi.mock.calls[0][1]?.headers).has("Authorization")).toBe(false);
  expect(new Headers(fetchApi.mock.calls[1][1]?.headers).get("Authorization")).toBe("Bearer itsp-1");
  expect(screen.queryByText("商品列表")).toBeNull();
});

it.each([false, true])("主站资格与商城管理员身份独立（手机=%s）", async mobile => {
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation(element => computed(element));
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: mobile && query === "(max-width: 700px)", addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
  for (const [role, itsp, manage] of [["admin", false, false], ["admin", true, false], ["user", true, true]] as const) {
    fetchApi.mockResolvedValueOnce(json({ ...session, user: { ...session.user, role } }))
      .mockResolvedValueOnce(json({ shop: true, itsp, manage }));
    mount();
    await screen.findByText("商品列表");
    expect(screen.getByRole("link", { name: "拍照建档" }).getAttribute("href")).toBe("/shop/m/capture");
    if (mobile) fireEvent.click(screen.getByRole("button", { name: "更多" }));
    expect(await screen.findByRole("link", { name: "修改密码" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "退出登录" })).toBeTruthy();
    const link = (name: string) => screen.queryByRole("link", { name })?.getAttribute("href");
    expect(link("备件主站")).toBe(itsp ? "/" : undefined);
    expect(link("账号管理")).toBe(manage ? "/accounts" : undefined);
    expect(link("库存")).toBe("/shop/imports");
    expect(link("Excel 协作表")).toBe(role === "admin" ? "/collaboration" : undefined);
    cleanup();
  }
}, 15_000);

it("统一入口保持商城 Cookie 与 CSRF，缓存仍识别业务路径，图片仅改写本地 API", async () => {
  const mutated = vi.fn();
  const unsubscribe = onApiMutation(mutated);
  setCsrfToken("shop-csrf");
  try {
    await request("/api/pn?status=pending", { method: "POST" });
    expect(fetchApi).toHaveBeenCalledWith("/shop/api/pn?status=pending", expect.objectContaining({ credentials: "same-origin" }));
    const headers = new Headers(fetchApi.mock.calls[0][1]?.headers);
    expect(headers.get("X-CSRF-Token")).toBe("shop-csrf");
    expect(headers.has("Authorization")).toBe(false);
    expect(mutated).toHaveBeenCalledWith({ method: "POST", path: "/api/pn" });
    expect(affectedPageKeys({ path: "/api/return-handoffs/1/receive", method: "POST" }))
      .toEqual(affectedPageKeys({ path: "/api/warehouse/receipts", method: "POST" }));
    const oss = "https://oss.invalid/api/photo?signature=keep";
    expect(deployment.shopUrl(oss)).toBe(oss);
    expect(deployment.shopUrl("/api/photos/1")).toBe("/shop/api/photos/1");
    expect(deployment.shopUrl("/shop/api/photos/1")).toBe("/shop/api/photos/1");
  } finally { unsubscribe(); }
});

it("商城路由保留拍照及协作入口，人员管理、改密和退出使用主站", async () => {
  localStorage.setItem("role", "admin");
  mount();
  await screen.findByText("商品列表");
  const href = (name: string) => screen.getByRole("link", { name }).getAttribute("href");
  expect(href("拍照建档")).toBe("/shop/m/capture");
  expect(href("备件主站")).toBe("/");
  expect(href("账号管理")).toBe("/accounts");
  expect(href("修改密码")).toBe("/change-password?next=" + next);
  expect(href("Excel 协作表")).toBe("/collaboration");
  expect(href("维修可买")).toBe("/shop/cycle-sell");
  fireEvent.click(screen.getByRole("button", { name: "退出登录" }));
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/"));
  expect(fetchApi).toHaveBeenCalledWith("/api/unified/logout", expect.objectContaining({
    method: "POST", headers: { Authorization: "Bearer itsp-1" },
  }));
  expect(localStorage.getItem("token")).toBeNull();
  expect(localStorage.getItem("role")).toBeNull();
  expect(screen.queryByText("商品列表")).toBeNull();
}, 20_000);

it("401 带原页面、过滤条件和锚点回主站，连续失败时阻止自动跳转循环", async () => {
  fetchApi.mockResolvedValueOnce(json({}, 401));
  mount();
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/?next=" + next));
  expect(document.querySelector('input[type="password"]')).toBeNull();
  cleanup();
  fetchApi.mockResolvedValueOnce(json({}, 401));
  mount();
  await screen.findByText("无法进入电商子公司");
  expect(replace).toHaveBeenCalledTimes(1);
});

it("切换账号时丢弃旧窗口的响应，拦截写入并移除旧用户内容", async () => {
  mount();
  await screen.findByText("商品列表");
  const stale = request("/api/pn/1");
  localStorage.setItem("token", "itsp-2");
  await expect(stale).rejects.toMatchObject({ name: "AbortError" });
  await expect(request("/api/pn", { method: "POST" })).rejects.toMatchObject({ name: "AbortError" });
  expect(fetchApi.mock.calls.some(([path]) => path === "/shop/api/pn")).toBe(false);
  fireEvent(window, new StorageEvent("storage", { key: "token", newValue: "itsp-2" }));
  await waitFor(() => expect(screen.queryByText("商品列表")).toBeNull());
  expect(localStorage.getItem("token")).toBe("itsp-2");
});

it("统一会话的业务读取携带原会话校验，迟到的改密 Cookie 不能切换当前页面身份", async () => {
  mount();
  await screen.findByText("商品列表");
  expect(new Headers(fetchApi.mock.calls[0][1]?.headers).has("X-CSRF-Token")).toBe(false);
  await request("/api/pn/1");
  const headers = new Headers(fetchApi.mock.lastCall?.[1]?.headers);
  expect(headers.get("X-CSRF-Token")).toBe("shop-csrf");
  expect(headers.has("Authorization")).toBe(false);
  expect(fetchApi.mock.lastCall?.[1]?.mode).toBe("same-origin");
  await request("https://oss.invalid/photos/1");
  expect(new Headers(fetchApi.mock.lastCall?.[1]?.headers).has("X-CSRF-Token")).toBe(false);
  fetchApi.mockResolvedValueOnce(json({}, 401));
  await act(async () => {
    await expect(request("/api/pn/1")).rejects.toMatchObject({ status: 401 });
  });
  expect(screen.queryByText("商品列表")).toBeNull();
  expect(localStorage.getItem("token")).toBe("itsp-1");
});

it.each([["focus", 401], ["pageshow", 403]] as const)("切回前台时复核双端身份，%s 被拒后清除内容", async (event, status) => {
  mount();
  await screen.findByText("商品列表");
  fetchApi.mockResolvedValueOnce(json({}, status));
  await act(async () => { fireEvent(window, new Event(event)); });
  expect(fetchApi.mock.calls.filter(([url]) => url === "/api/unified/me")).toHaveLength(2);
  expect(screen.queryByText("商品列表")).toBeNull();
  expect(replace).toHaveBeenCalledWith("/?next=" + next);
});

it("前台复核短暂失败及恢复均保留同一会话的未提交草稿", async () => {
  mount();
  const draft = await screen.findByLabelText("草稿") as HTMLInputElement;
  fireEvent.change(draft, { target: { value: "维修备件 12" } });
  fetchApi.mockResolvedValueOnce(json({}, 503));
  await act(async () => { fireEvent(window, new Event("focus")); });
  expect(screen.getByLabelText("草稿")).toBe(draft);
  await act(async () => { fireEvent(window, new Event("pageshow")); });
  expect(fetchApi.mock.calls.filter(([url]) => url === "/api/unified/me")).toHaveLength(3);
  expect(screen.getByLabelText("草稿")).toBe(draft);
  expect(draft.value).toBe("维修备件 12");
  expect(replace).not.toHaveBeenCalled();
});

it("前台复核并发时，较晚的 503 不覆盖早先请求返回的明确撤权", async () => {
  mount();
  await screen.findByText("商品列表");
  let deny!: (response: Response) => void;
  fetchApi.mockImplementationOnce(() => new Promise<Response>(resolve => { deny = resolve; }))
    .mockResolvedValueOnce(json({}, 503));
  await act(async () => {
    fireEvent(window, new Event("focus"));
    fireEvent(window, new Event("pageshow"));
  });
  expect(fetchApi.mock.calls.filter(([url]) => url === "/api/unified/me")).toHaveLength(3);
  await act(async () => { deny(json({}, 401)); });
  expect(screen.queryByText("商品列表")).toBeNull();
});

it("退出响应迟到时不会清理另一标签页的新会话", async () => {
  mount();
  await screen.findByText("商品列表");
  fireEvent.click(screen.getByRole("button", { name: "退出登录" }));
  localStorage.setItem("token", "itsp-2");
  await waitFor(() => expect(replace).toHaveBeenCalled());
  expect(localStorage.getItem("token")).toBe("itsp-2");
});

it("退出失败后立即隐藏业务信息，使用原主站令牌重试", async () => {
  mount();
  await screen.findByText("商品列表");
  fetchApi.mockRejectedValueOnce(new Error("offline"));
  fireEvent.click(screen.getByRole("button", { name: "退出登录" }));
  const retry = await screen.findByRole("button", { name: "重试退出" });
  expect(screen.queryByText("商品列表")).toBeNull();
  expect(localStorage.getItem("token")).toBeNull();
  expect(replace).not.toHaveBeenCalled();
  fireEvent.click(retry);
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/"));
  const logoutCalls = fetchApi.mock.calls.filter(([url]) => url === "/api/unified/logout");
  expect(logoutCalls.map(([, init]) => new Headers(init?.headers).get("Authorization"))).toEqual(["Bearer itsp-1", "Bearer itsp-1"]);
});
