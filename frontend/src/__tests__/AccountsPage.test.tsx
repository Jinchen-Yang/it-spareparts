// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import AccountsPage from "../pages/AccountsPage";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import { onUnauthorized, setCsrfToken, type User } from "../api";

const administrator: User = {
  id: "admin-1", username: "管理员甲", display_name: "管理员", role: "admin", active: true,
  can_view_purchase: false, created_at: "2026-10-11T10:00:00Z",
};
const staffMember: User = {
  id: "staff-1", username: "员工甲", display_name: "员工", role: "user", active: true,
  can_view_purchase: false, created_at: "2026-10-11T10:05:00Z",
};

function jsonResponse(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}

function userPage(items: User[]) {
  return jsonResponse({ items, total: items.length, page: 1, page_size: 20 });
}

function renderAccounts(props: { onCurrentUserPasswordReset?: () => void } = {}) {
  return render(
    <ConfigProvider locale={zhCN} theme={{ token: { motion: false } }}>
      <AccountsPage currentUser={administrator} {...props} />
    </ConfigProvider>,
  );
}

beforeEach(() => {
  configure({ asyncUtilTimeout: 10_000 });
  setCsrfToken("offline-csrf-token");
  vi.stubGlobal("matchMedia", vi.fn().mockImplementation((query: string) => ({
    matches: false, media: query, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })));
  const getComputedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => getComputedStyle(element));
});

afterEach(() => {
  cleanup();
  setCsrfToken(null);
  onUnauthorized(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("账号管理", () => {
  it("新建账号提交去首尾空格后的资料和 CSRF，成功后销毁密码表单", async () => {
    const users = [administrator];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(users);
      if (path === "/api/users" && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        const user: User = { id: "user-2", username: body.username, display_name: body.display_name, role: body.role, active: true, can_view_purchase: false, created_at: administrator.created_at };
        users.push(user);
        return jsonResponse(user, 201);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(administrator.username);
    fireEvent.click(screen.getByRole("button", { name: "新建账号" }));
    const dialog = await screen.findByRole("dialog", { name: "新建账号" });
    fireEvent.change(within(dialog).getByLabelText("账号"), { target: { value: " 测试员工 " } });
    fireEvent.change(within(dialog).getByLabelText("显示名"), { target: { value: " 新员工 " } });
    fireEvent.change(within(dialog).getByLabelText("初始密码"), { target: { value: "offline-pass-42" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "创建账号" }));

    await screen.findByText("测试员工");
    const createRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users" && init?.method === "POST");
    expect(createRequest).toBeDefined();
    expect(JSON.parse(String(createRequest?.[1]?.body))).toEqual({ username: "测试员工", password: "offline-pass-42", display_name: "新员工", role: "user", can_view_purchase: false });
    expect(new Headers(createRequest?.[1]?.headers).get("X-CSRF-Token")).toBe("offline-csrf-token");
    expect(createRequest?.[1]?.credentials).toBe("same-origin");
    expect(createRequest?.[1]?.cache).toBe("no-store");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.querySelector('input[type="password"]')).toBeNull();
  }, 30_000);

  it("新建员工勾选查看采购价后提交授权字段，创建管理员时开关禁用", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage([administrator]);
      if (path === "/api/users" && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        return jsonResponse({ id: "user-2", username: body.username, display_name: body.display_name, role: body.role, active: true, can_view_purchase: body.can_view_purchase, created_at: administrator.created_at }, 201);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(administrator.username);
    fireEvent.click(screen.getByRole("button", { name: "新建账号" }));
    let dialog = await screen.findByRole("dialog", { name: "新建账号" });
    fireEvent.change(within(dialog).getByLabelText("账号"), { target: { value: "buyer" } });
    fireEvent.change(within(dialog).getByLabelText("显示名"), { target: { value: "采购员" } });
    fireEvent.change(within(dialog).getByLabelText("初始密码"), { target: { value: "offline-pass-42" } });
    fireEvent.click(within(dialog).getByRole("switch", { name: "查看采购价" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "创建账号" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const createRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users" && init?.method === "POST");
    expect(JSON.parse(String(createRequest?.[1]?.body))).toMatchObject({ username: "buyer", can_view_purchase: true });

    // 角色切到管理员后开关禁用，提交按 false 归一。
    fireEvent.click(screen.getByRole("button", { name: "新建账号" }));
    dialog = await screen.findByRole("dialog", { name: "新建账号" });
    fireEvent.change(within(dialog).getByLabelText("账号"), { target: { value: "deputy" } });
    fireEvent.change(within(dialog).getByLabelText("显示名"), { target: { value: "副管理员" } });
    fireEvent.change(within(dialog).getByLabelText("初始密码"), { target: { value: "offline-pass-42" } });
    fireEvent.mouseDown(within(dialog).getByRole("combobox", { name: "角色" }));
    const adminOption = await waitFor(() => {
      const dropdown = document.querySelector(".ant-select-dropdown:not(.ant-select-dropdown-hidden)");
      expect(dropdown).not.toBeNull();
      return within(dropdown as HTMLElement).getByText("管理员");
    });
    fireEvent.click(adminOption);
    await waitFor(() => expect((within(dialog).getByRole("switch", { name: "查看采购价" }) as HTMLButtonElement).disabled).toBe(true));
    fireEvent.click(within(dialog).getByRole("button", { name: "创建账号" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const adminRequest = fetchMock.mock.calls.filter(([path, init]) => path === "/api/users" && init?.method === "POST").at(-1);
    expect(JSON.parse(String(adminRequest?.[1]?.body))).toMatchObject({ role: "admin", can_view_purchase: false });
  }, 30_000);

  it("重置自己的密码接受 204 空响应并触发重新登录，清除密码表单", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage([administrator]);
      if (path === "/api/users/admin-1/reset-password" && init?.method === "POST") return new Response(null, { status: 204 });
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const expireSession = vi.fn();
    renderAccounts({ onCurrentUserPasswordReset: expireSession });
    await screen.findByText(administrator.username);
    fireEvent.click(screen.getByRole("button", { name: `重置账号 ${administrator.username} 的密码` }));
    const dialog = await screen.findByRole("dialog", { name: "重置密码" });
    expect(within(dialog).getByText("重置后，当前账号会退出登录，请使用新密码重新登录。")).toBeTruthy();
    fireEvent.change(within(dialog).getByLabelText("新密码"), { target: { value: "new-password-42" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "重置密码" }));

    await waitFor(() => expect(expireSession).toHaveBeenCalledOnce());
    const resetRequest = fetchMock.mock.calls.find(([path]) => path === "/api/users/admin-1/reset-password");
    expect(JSON.parse(String(resetRequest?.[1]?.body))).toEqual({ password: "new-password-42" });
    expect(new Headers(resetRequest?.[1]?.headers).get("X-CSRF-Token")).toBe("offline-csrf-token");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.querySelector('input[type="password"]')).toBeNull();
  }, 30_000);

  it("编辑当前管理员时不能降权或停用", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => userPage([administrator])));
    renderAccounts();
    await screen.findByText(administrator.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${administrator.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    expect((within(dialog).getByRole("combobox", { name: "角色" }) as HTMLInputElement).disabled).toBe(true);
    expect((within(dialog).getByRole("switch", { name: "账号状态" }) as HTMLButtonElement).disabled).toBe(true);
    expect((within(dialog).getByRole("switch", { name: "查看采购价" }) as HTMLButtonElement).disabled).toBe(true);
    expect(within(dialog).getByText("管理员默认可查看采购价，无需单独授权。")).toBeTruthy();
    expect((within(dialog).getByLabelText("显示名") as HTMLInputElement).disabled).toBe(false);
    expect(within(dialog).getByText("管理员不能禁用自己或降低自己的角色权限。")).toBeTruthy();
  }, 30_000);

  it("账号列表区分采购价默认可见、已授权与未授权", async () => {
    const granted = { ...staffMember, can_view_purchase: true };
    vi.stubGlobal("fetch", vi.fn(async () => userPage([administrator, granted, staffMember])));
    renderAccounts();
    await screen.findByText(administrator.username);
    const rows = screen.getAllByRole("row");
    expect(within(rows[1]).getByText("默认可见")).toBeTruthy();
    expect(within(rows[2]).getByText("已授权")).toBeTruthy();
    expect(within(rows[3]).getByText("未授权")).toBeTruthy();
  }, 30_000);

  it("编辑员工时切换查看采购价开关并保存，提交授权字段", async () => {
    const updated = { ...staffMember, can_view_purchase: true };
    let list = [administrator, staffMember];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") {
        list = [administrator, updated];
        return jsonResponse(updated);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    fireEvent.click(within(dialog).getByRole("switch", { name: "查看采购价" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toMatchObject({ can_view_purchase: true });
    expect(new Headers(patchRequest?.[1]?.headers).get("X-CSRF-Token")).toBe("offline-csrf-token");
    expect(await screen.findAllByText("已授权")).not.toBeNull();
  }, 30_000);

  it("编辑员工未触碰采购价开关时只改显示名，提交不含授权字段", async () => {
    const renamed = { ...staffMember, display_name: "改名员工" };
    let list = [administrator, staffMember];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") {
        list = [administrator, renamed];
        return jsonResponse(renamed);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    // 并发编辑防护：未改动授权开关时不能用弹窗打开时的旧值覆盖别人刚授予/撤销的权限。
    fireEvent.change(within(dialog).getByLabelText("显示名"), { target: { value: "改名员工" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    const body = JSON.parse(String(patchRequest?.[1]?.body));
    expect(body).toEqual({ display_name: "改名员工", role: "user", active: true });
    expect(body).not.toHaveProperty("can_view_purchase");
  }, 30_000);

  it("编辑员工触碰采购价开关后改回原值，提交仍不含授权字段", async () => {
    let list = [administrator, staffMember];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") return jsonResponse(staffMember);
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    const purchaseSwitch = within(dialog).getByRole("switch", { name: "查看采购价" });
    fireEvent.click(purchaseSwitch);
    fireEvent.click(purchaseSwitch);
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    const body = JSON.parse(String(patchRequest?.[1]?.body));
    expect(body).not.toHaveProperty("can_view_purchase");
  }, 30_000);

  it("已授权员工提升为管理员时开关禁用，提交不带授权字段", async () => {
    const granted = { ...staffMember, can_view_purchase: true };
    const promoted = { ...granted, role: "admin" as const, can_view_purchase: false };
    let list = [administrator, granted];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") {
        list = [administrator, promoted];
        return jsonResponse(promoted);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    expect((within(dialog).getByRole("switch", { name: "查看采购价" }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.mouseDown(within(dialog).getByRole("combobox", { name: "角色" }));
    const adminOption = await waitFor(() => {
      const dropdown = document.querySelector(".ant-select-dropdown:not(.ant-select-dropdown-hidden)");
      expect(dropdown).not.toBeNull();
      return within(dropdown as HTMLElement).getByText("管理员");
    });
    fireEvent.click(adminOption);
    await waitFor(() => expect((within(dialog).getByRole("switch", { name: "查看采购价" }) as HTMLButtonElement).disabled).toBe(true));
    expect(within(dialog).getByText("管理员默认可查看采购价，无需单独授权。")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    const body = JSON.parse(String(patchRequest?.[1]?.body));
    expect(body).toEqual({ display_name: staffMember.display_name, role: "admin", active: true });
    expect(body).not.toHaveProperty("can_view_purchase");
  }, 30_000);

  it("已授权员工保持普通员工时撤销授权仍提交开关值", async () => {
    const granted = { ...staffMember, can_view_purchase: true };
    const revoked = { ...granted, can_view_purchase: false };
    let list = [administrator, granted];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") {
        list = [administrator, revoked];
        return jsonResponse(revoked);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    expect((within(dialog).getByRole("switch", { name: "查看采购价" }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(within(dialog).getByRole("switch", { name: "查看采购价" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toMatchObject({ role: "user", can_view_purchase: false });
  }, 30_000);

  it("停用员工的查看采购价开关禁用并提示，重新启用后可授予并提交", async () => {
    const inactive = { ...staffMember, active: false };
    const regranted = { ...inactive, active: true, can_view_purchase: true };
    let list = [administrator, inactive];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") {
        list = [administrator, regranted];
        return jsonResponse(regranted);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(inactive.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${inactive.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    expect((within(dialog).getByRole("switch", { name: "查看采购价" }) as HTMLButtonElement).disabled).toBe(true);
    expect(within(dialog).getByText("停用账号不能授予")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("switch", { name: "账号状态" }));
    await waitFor(() => expect((within(dialog).getByRole("switch", { name: "查看采购价" }) as HTMLButtonElement).disabled).toBe(false));
    expect(within(dialog).queryByText("停用账号不能授予")).toBeNull();
    fireEvent.click(within(dialog).getByRole("switch", { name: "查看采购价" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toEqual({
      display_name: inactive.display_name, role: "user", active: true, can_view_purchase: true,
    });
  }, 30_000);

  it("账号列表遇到 401 后清除已显示的账号内容，请求禁止缓存", async () => {
    let expired = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/api/auth/me") return jsonResponse({ user: administrator, csrf_token: "restored-csrf" });
      if (path.startsWith("/api/users?")) return expired ? jsonResponse({ detail: "登录已失效" }, 401) : userPage([administrator]);
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    function AuthenticatedAccounts() {
      const auth = useAuth();
      return auth.user ? <AccountsPage currentUser={auth.user} /> : <span>尚未登录</span>;
    }
    render(
      <ConfigProvider locale={zhCN} theme={{ token: { motion: false } }}>
        <AuthProvider><AuthenticatedAccounts /></AuthProvider>
      </ConfigProvider>,
    );
    await screen.findByText(administrator.username);
    expired = true;
    fireEvent.click(screen.getByRole("button", { name: /刷\s*新/ }));
    await screen.findByText("尚未登录");
    expect(screen.queryByText(administrator.username)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(fetchMock.mock.calls.every(([, init]) => init?.cache === "no-store")).toBe(true);
  }, 30_000);
});
