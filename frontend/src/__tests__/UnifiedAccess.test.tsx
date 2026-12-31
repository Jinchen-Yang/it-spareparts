import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "../test/antdRender";
import App from "../App";
import * as navigation from "../shopNavigation";
import { APP_VERSION } from "../version";

const { get, post, permissions, beta } = vi.hoisted(() => ({
  get: vi.fn(), post: vi.fn(), permissions: vi.fn(), beta: vi.fn(),
}));
vi.mock("../api", () => ({
  api: { get, post }, default: { get, post }, getSessionPermissions: permissions, getBetaFeatures: beta,
}));
vi.mock("../context/TaxBasis", () => ({
  TaxBasisProvider: ({ children }: { children: ReactNode }) => children,
  TaxPolicyBoundary: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("../pages/PartSearchPage", () => ({
  default: () => <div>型号内容<input aria-label="未保存的草稿" /></div>,
}));
vi.mock("../pages/LoginPage", () => ({ default: () => <div>登录页</div> }));

const employee = { id: 12, itsp: true, shop: false, shop_admin: false, manage: false };
const dual = { ...employee, shop: true };
const unread = { ...dual, login_notice: true, login_notice_username: "employee-12" };

beforeEach(() => {
  vi.stubEnv("VITE_UNIFIED_MODE", "true");
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  vi.spyOn(navigation, "openShop").mockImplementation(() => {});
  localStorage.clear();
  localStorage.setItem("token", "user1");
  localStorage.setItem("seen_version", APP_VERSION);
  localStorage.setItem("permissions", '{"page_parts":true}');
  window.history.replaceState({}, "", "/");
  permissions.mockResolvedValue({ data: {} });
  beta.mockResolvedValue({ data: {} });
  get.mockResolvedValue({ data: employee });
  post.mockResolvedValue({ status: 204 });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  vi.clearAllMocks();
});

it("独立主站完全不请求统一接口", async () => {
  vi.stubEnv("VITE_UNIFIED_MODE", "false");
  render(<App />);
  expect(await screen.findByText("型号内容")).toBeInTheDocument();
  expect(get).not.toHaveBeenCalled();
  expect(screen.queryByText("电商子公司")).toBeNull();
});

it("仅子公司登录不加载主站业务或使用本地管理员权限", async () => {
  localStorage.setItem("role", "admin");
  get.mockResolvedValueOnce({ data: { ...dual, itsp: false } });
  render(<App />);
  await waitFor(() => expect(navigation.openShop).toHaveBeenCalledWith("/shop/"));
  expect(permissions).not.toHaveBeenCalled();
  expect(beta).not.toHaveBeenCalled();
});

it("双模块用户按原路径返回子公司，保留查询和锚点", async () => {
  const path = "/shop/items/4?tab=photo#info";
  window.history.replaceState({}, "", "/?next=" + encodeURIComponent(path));
  get.mockResolvedValueOnce({ data: dual });
  render(<App />);
  await waitFor(() => expect(navigation.openShop).toHaveBeenCalledWith(path));
  expect(permissions).not.toHaveBeenCalled();
});

it("本人确认前不加载业务，失败保留通知，成功后复核并恢复商城深链", async () => {
  const path = "/shop/items/4?tab=photo#info";
  window.history.replaceState({}, "", "/?next=" + encodeURIComponent(path));
  localStorage.setItem("name", "显示名");
  get.mockResolvedValue({ data: unread });
  post.mockRejectedValueOnce(new Error("offline"));
  render(<App />);
  expect(await screen.findByText("employee-12")).toBeInTheDocument();
  expect(screen.getByText(/本次登录使用的密码/)).toBeInTheDocument();
  expect(screen.getByText(/另一套登录凭据已停用/)).toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
  expect(navigation.openShop).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "我知道了，继续" }));
  expect(await screen.findByText("未能保存确认，请重试。")).toBeInTheDocument();
  expect(post).toHaveBeenCalledWith("/unified/login-notice/ack", undefined, {
    headers: { Authorization: "Bearer user1" }, timeout: 15000,
  });
  expect(navigation.openShop).not.toHaveBeenCalled();
  get.mockResolvedValue({ data: dual });
  fireEvent.click(screen.getByRole("button", { name: "重试确认" }));
  await waitFor(() => expect(navigation.openShop).toHaveBeenCalledWith(path));
  expect(post).toHaveBeenCalledTimes(2);
  expect(permissions).not.toHaveBeenCalled();
});

it("未读时刷新补显，其他标签页已确认后不重复提示或提交", async () => {
  get.mockResolvedValue({ data: unread });
  const { unmount } = render(<App />);
  await screen.findByText("employee-12");
  unmount();
  render(<App />);
  await screen.findByText("employee-12");
  expect(permissions).not.toHaveBeenCalled();
  get.mockResolvedValue({ data: dual });
  fireEvent.focus(window);
  expect(await screen.findByText("型号内容")).toBeInTheDocument();
  expect(screen.queryByText("employee-12")).toBeNull();
  expect(post).not.toHaveBeenCalled();
});

it("改密前先展示通知，已换号时不能代替新账号确认", async () => {
  window.history.replaceState({}, "", "/change-password?next=/shop/orders");
  get.mockResolvedValue({ data: unread });
  render(<App />);
  const confirm = await screen.findByRole("button", { name: "我知道了，继续" });
  expect(screen.queryByRole("dialog")).toBeNull();
  localStorage.setItem("token", "user2");
  fireEvent.click(confirm);
  expect(post).not.toHaveBeenCalled();
  expect(navigation.openShop).not.toHaveBeenCalled();
});

it("换号后迟到的确认不能触发旧用户的商城回跳或核验新用户", async () => {
  window.history.replaceState({}, "", "/?next=/shop/");
  get.mockResolvedValueOnce({ data: unread }).mockResolvedValue({ data: dual });
  let finish!: (response: unknown) => void;
  post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "我知道了，继续" }));
  localStorage.setItem("token", "user2");
  await act(async () => finish({ status: 204 }));
  expect(get).toHaveBeenCalledTimes(1);
  expect(navigation.openShop).not.toHaveBeenCalled();
});

it.each(["//bad.test/shop/", "https://bad.test/shop/", "/shop/../accounts", "/shop/%2e%2E/accounts",
  "/shop/\\bad.test", "/shop/%2F..%2Fprivate", "/shop/api/auth/login", "/shop/%61pi/orders", "/shopping/"])(
  "拒绝非商城页面回跳 %s", (value) => expect(navigation.shopReturnPath(value)).toBeNull(),
);
it("仅主站用户即使带 next 也留在主站，无商城入口", async () => {
  window.history.replaceState({}, "", "/?next=/shop/");
  render(<App />);
  expect(await screen.findByText("型号内容")).toBeInTheDocument();
  expect(navigation.openShop).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "打开菜单" }));
  expect(await screen.findByText("备件智能管理系统")).toBeInTheDocument();
  expect(screen.queryByText("电商子公司")).toBeNull();
});

it("双模块用户在移动菜单可切换到电商子公司", async () => {
  get.mockResolvedValue({ data: dual });
  render(<App />);
  expect(await screen.findByText("型号内容")).toBeInTheDocument();
  expect(get.mock.calls[0][0]).toBe("/unified/me");
  fireEvent.click(screen.getByRole("button", { name: "打开菜单" }));
  expect(await screen.findByRole("link", { name: /电商子公司/ })).toHaveAttribute("href", "/shop/");
});

it("双模块用户在桌面可切换，统一退出成功后清理主站登录", async () => {
  vi.spyOn(window, "matchMedia").mockImplementation((query) => ({
    matches: !query.includes("max-width"), media: query, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(),
    removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  }));
  get.mockResolvedValue({ data: dual });
  render(<App />);
  expect(await screen.findByRole("link", { name: /电商子公司/ })).toHaveAttribute("href", "/shop/");
  fireEvent.click(screen.getByRole("button", { name: /退\s*出/ }));
  expect(await screen.findByText("登录页")).toBeInTheDocument();
  expect(post.mock.calls[0][0]).toBe("/unified/logout");
  expect(localStorage.getItem("token")).toBeNull();
});

it("仅商城用户可通过主站修改密码，取消返回原商城页面", async () => {
  window.history.replaceState({}, "", "/change-password?next=/shop/orders");
  get.mockResolvedValueOnce({ data: { ...dual, itsp: false } });
  render(<App />);
  expect(await screen.findByRole("dialog", { name: "修改密码" })).toBeInTheDocument();
  expect(permissions).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /取\s*消/ }));
  expect(navigation.openShop).toHaveBeenCalledWith("/shop/orders");
});

it("模块核验失败时不渲染业务，重试后恢复", async () => {
  get.mockRejectedValueOnce(new Error("offline"));
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "重试" }));
  expect(permissions).not.toHaveBeenCalled();
  expect(await screen.findByText("型号内容")).toBeInTheDocument();
});

it.each([
  { response: { status: 503 } },
  { code: "ERR_NETWORK" },
  { code: "ECONNABORTED" },
  { code: "ETIMEDOUT" },
])("同一会话切回页面时短暂故障保留草稿，重试后仍可编辑 %j", async (failure) => {
  render(<App />);
  const draft = await screen.findByRole("textbox", { name: "未保存的草稿" });
  fireEvent.change(draft, { target: { value: "维修记录" } });
  get.mockRejectedValueOnce(failure);
  fireEvent.focus(window);
  const retry = await screen.findByRole("button", { name: "重试核验" });
  expect(draft).toBeInTheDocument();
  fireEvent.click(retry);
  await waitFor(() => expect(get).toHaveBeenCalledTimes(3));
  expect(screen.queryByRole("button", { name: "重试核验" })).toBeNull();
  expect(screen.getByRole("textbox", { name: "未保存的草稿" })).toHaveValue("维修记录");
});

it.each([401, 403])("刷新明确拒绝访问时清理已加载的业务表单 %i", async (status) => {
  render(<App />);
  const draft = await screen.findByRole("textbox", { name: "未保存的草稿" });
  get.mockRejectedValueOnce({ response: { status } });
  fireEvent.focus(window);
  await waitFor(() => expect(draft).not.toBeInTheDocument());
  expect(screen.queryByRole("button", { name: "重试核验" })).toBeNull();
});

it("主站资格已撤销时先移除主站表单，再跳转到仍获授权的商城", async () => {
  render(<App />);
  const draft = await screen.findByRole("textbox", { name: "未保存的草稿" });
  get.mockResolvedValueOnce({ data: { ...dual, itsp: false } });
  fireEvent.focus(window);
  await waitFor(() => expect(navigation.openShop).toHaveBeenCalledWith("/shop/"));
  expect(draft).not.toBeInTheDocument();
});

it("同时回到前台并聚焦，后一次短暂失败不能掩盖同一会话的明确拒绝", async () => {
  render(<App />);
  const draft = await screen.findByRole("textbox", { name: "未保存的草稿" });
  let deny!: (reason: unknown) => void;
  get.mockReturnValueOnce(new Promise((_, reject) => { deny = reject; }))
    .mockRejectedValueOnce({ response: { status: 503 } });
  fireEvent(document, new Event("visibilitychange"));
  fireEvent.focus(window);
  await screen.findByRole("button", { name: "重试核验" });
  await act(async () => deny({ response: { status: 403 } }));
  expect(draft).not.toBeInTheDocument();
});

it("切换账号后旧响应不能带新账号进入商城", async () => {
  let resolve!: (response: unknown) => void;
  get.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  render(<App />);
  localStorage.setItem("token", "user2");
  const event = new Event("storage");
  Object.defineProperties(event, {
    key: { value: "token" }, storageArea: { value: localStorage }, newValue: { value: "user2" },
  });
  act(() => { window.dispatchEvent(event); });
  expect(await screen.findByText("型号内容")).toBeInTheDocument();
  await act(async () => resolve({ data: { ...dual, itsp: false } }));
  expect(navigation.openShop).not.toHaveBeenCalled();
});

it("商城改密成功后先保存新令牌再回原页", async () => {
  window.history.replaceState({}, "", "/change-password?next=/shop/orders");
  get.mockResolvedValue({ data: { ...dual, itsp: false } });
  post.mockResolvedValueOnce({ data: { token: "renewed" } });
  render(<App />);
  expect(await screen.findByRole("dialog", { name: "修改密码" })).toBeInTheDocument();
  for (const [label, value] of [["当前密码", "current"], ["新密码", "renewed"], ["确认新密码", "renewed"]]) {
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  }
  fireEvent.click(screen.getByRole("button", { name: "确认修改" }));
  await waitFor(() => expect(navigation.openShop).toHaveBeenCalledWith("/shop/orders"));
  expect(post).toHaveBeenCalledWith("/auth/change-password", {
    current_password: "current", new_password: "renewed",
  });
  expect(localStorage.getItem("token")).toBe("renewed");
  expect(permissions).not.toHaveBeenCalled();
});

it("无法确认退出时允许重试，避免只删除主站登录却留下商城会话", async () => {
  get.mockRejectedValue(new Error("offline"));
  post.mockRejectedValueOnce(new Error("offline"));
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "退出登录" }));
  expect(await screen.findByText(/未能确认退出/)).toBeInTheDocument();
  expect(localStorage.getItem("token")).toBe("user1");
  fireEvent.click(screen.getByRole("button", { name: "退出登录" }));
  expect(await screen.findByText("登录页")).toBeInTheDocument();
});

it("其他标签页换号后，迟到的改密结果不能覆盖新登录或触发回跳", async () => {
  window.history.replaceState({}, "", "/change-password?next=/shop/orders");
  get.mockResolvedValue({ data: dual });
  let resolve!: (response: unknown) => void;
  post.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  render(<App />);
  await screen.findByRole("dialog", { name: "修改密码" });
  for (const [label, value] of [["当前密码", "current"], ["新密码", "renewed"], ["确认新密码", "renewed"]]) {
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  }
  fireEvent.click(screen.getByRole("button", { name: "确认修改" }));
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  localStorage.setItem("token", "user2");
  await act(async () => resolve({ data: { token: "old-user-renewed" } }));
  expect(localStorage.getItem("token")).toBe("user2");
  expect(navigation.openShop).not.toHaveBeenCalled();
});
