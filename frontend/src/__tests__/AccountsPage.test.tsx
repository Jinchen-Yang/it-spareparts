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
  created_at: "2026-10-11T10:00:00Z",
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
        const user: User = { id: "user-2", username: body.username, display_name: body.display_name, role: body.role, active: true, created_at: administrator.created_at };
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
    expect(JSON.parse(String(createRequest?.[1]?.body))).toEqual({ username: "测试员工", password: "offline-pass-42", display_name: "新员工", role: "user" });
    expect(new Headers(createRequest?.[1]?.headers).get("X-CSRF-Token")).toBe("offline-csrf-token");
    expect(createRequest?.[1]?.credentials).toBe("same-origin");
    expect(createRequest?.[1]?.cache).toBe("no-store");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.querySelector('input[type="password"]')).toBeNull();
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
    expect((within(dialog).getByLabelText("显示名") as HTMLInputElement).disabled).toBe(false);
    expect(within(dialog).getByText("管理员不能禁用自己或降低自己的角色权限。")).toBeTruthy();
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
