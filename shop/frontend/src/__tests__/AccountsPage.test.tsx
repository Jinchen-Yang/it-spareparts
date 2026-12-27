// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import AccountsPage from "../pages/AccountsPage";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import { mobileMediaQuery } from "../tokens";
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

function renderAccounts(props: { onCurrentUserPasswordReset?: () => void; onCurrentUserChanged?: (user: User) => void } = {}) {
  return render(
    <ConfigProvider locale={zhCN} theme={{ token: { motion: false } }}>
      <AccountsPage currentUser={administrator} {...props} />
    </ConfigProvider>,
  );
}

async function pickRole(dialog: HTMLElement, label: "管理员" | "普通员工") {
  await chooseOption(within(dialog).getByRole("combobox", { name: "角色" }), label);
}

async function chooseOption(select: HTMLElement, label: string) {
  fireEvent.mouseDown(select);
  const option = await waitFor(() => {
    const dropdown = document.querySelector(".ant-select-dropdown:not(.ant-select-dropdown-hidden)");
    expect(dropdown).not.toBeNull();
    return within(dropdown as HTMLElement).getByText(label);
  });
  fireEvent.click(option);
}

beforeEach(() => {
  configure({ asyncUtilTimeout: 10_000 });
  setCsrfToken("offline-csrf-token");
  vi.stubGlobal("matchMedia", vi.fn().mockImplementation((query: string) => ({
    matches: false, media: query, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })));
  // 这里验证表单与请求，避免 jsdom 为每个元素反复解析 AntD 样式表。
  const hidden = document.createElement("div").style;
  hidden.display = "none";
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) =>
    Array.from(element.classList).some((name) => name.endsWith("-hidden")) ? hidden : (element as HTMLElement).style);
});

afterEach(() => {
  cleanup();
  setCsrfToken(null);
  onUnauthorized(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("账号管理", () => {
  it("手机上按账号分组显示状态和操作，编辑停用时明确提示撤销采购价授权和已有登录失效", async () => {
    const matchMedia = window.matchMedia;
    vi.stubGlobal("matchMedia", (query: string) => ({ ...matchMedia(query), matches: query === mobileMediaQuery }));
    vi.stubGlobal("fetch", vi.fn(async () => userPage([administrator, { ...staffMember, can_view_purchase: true }])));
    renderAccounts();
    await screen.findByText(staffMember.username);
    const card = within(screen.getByRole("article", { name: staffMember.username }));
    expect(card.getByText("启用")).toBeTruthy();
    expect(card.getByText("已授权")).toBeTruthy();
    expect(card.getByRole("button", { name: `重置账号 ${staffMember.username} 的密码` })).toBeTruthy();
    fireEvent.click(card.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = within(await screen.findByRole("dialog", { name: "编辑账号" }));
    fireEvent.click(dialog.getByRole("switch", { name: "账号状态" }));
    expect(dialog.getByText(/已有登录将失效.*撤销采购价授权/)).toBeTruthy();
    fireEvent.click(dialog.getByRole("switch", { name: "账号状态" }));
    expect(dialog.queryByText(/已有登录将失效/)).toBeNull();
  }, 30_000);

  it("按账号或显示名、角色和停用状态向服务端查询，重置后按最新创建排序", async () => {
    const reads: URLSearchParams[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const query = new URL(String(input), "https://shop.example").searchParams;
      reads.push(query);
      return userPage(query.has("role") ? [{ ...staffMember, active: false }] : [administrator]);
    }));
    renderAccounts();
    await screen.findByText(administrator.username);
    const search = screen.getByLabelText("搜索账号或显示名");
    await chooseOption(screen.getByRole("combobox", { name: "筛选角色" }), "普通员工");
    await chooseOption(screen.getByRole("combobox", { name: "筛选状态" }), "停用");
    fireEvent.change(search, { target: { value: " 员工+甲 " } });
    fireEvent.click(screen.getByRole("button", { name: /搜\s*索/ }));
    await screen.findByText(staffMember.username);
    expect(Object.fromEntries(reads.at(-1)!)).toMatchObject({
      q: "员工+甲", role: "user", active: "false", page: "1", newest_first: "true",
    });
    fireEvent.click(screen.getByRole("button", { name: "重置筛选" }));
    await screen.findByText(administrator.username);
    expect((search as HTMLInputElement).value).toBe("");
    expect(Object.fromEntries(reads.at(-1)!)).toEqual({ page: "1", page_size: "20", newest_first: "true" });
  }, 30_000);

  it("刷新期间和失败后移除旧账号操作，重试后只显示当前结果", async () => {
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(userPage([staffMember]))
      .mockReturnValueOnce(pending).mockResolvedValueOnce(userPage([administrator])));
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: /刷\s*新/ }));
    expect(screen.queryByRole("button", { name: `编辑账号 ${staffMember.username}` })).toBeNull();
    finish(jsonResponse({ detail: "列表读取失败" }, 503));
    await screen.findByText("列表读取失败");
    expect(screen.queryByRole("button", { name: `重置账号 ${staffMember.username} 的密码` })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /重\s*试/ }));
    await screen.findByText(administrator.username);
    expect(screen.queryByText(staffMember.username)).toBeNull();
    expect(screen.queryByText("列表读取失败")).toBeNull();
  }, 30_000);

  it("筛选后末页账号减少，刷新时带着筛选条件自动回到有效页", async () => {
    let total = 21;
    const reads: URLSearchParams[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const query = new URL(String(input), "https://shop.example").searchParams;
      reads.push(query);
      const page = Number(query.get("page"));
      const items = page === 1 ? [administrator] : total > 20 ? [staffMember] : [];
      return jsonResponse({ items, total, page, page_size: 20 });
    }));
    renderAccounts();
    await screen.findByText(administrator.username);
    await chooseOption(screen.getByRole("combobox", { name: "筛选状态" }), "启用");
    await screen.findByText(administrator.username);
    fireEvent.click(screen.getByTitle("2"));
    await screen.findByText(staffMember.username);
    total = 20;
    fireEvent.click(screen.getByRole("button", { name: /刷\s*新/ }));
    await screen.findByText(administrator.username);
    expect(Object.fromEntries(reads.at(-1)!)).toMatchObject({ active: "true", page: "1" });
  }, 30_000);

  it("新建账号提交去首尾空格后的资料和 CSRF，成功后销毁密码表单", async () => {
    const users = [administrator];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") {
        const query = new URL(path, "https://shop.example").searchParams;
        return userPage(query.has("q") ? [administrator] : users);
      }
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
    const keyword = screen.getByLabelText("搜索账号或显示名") as HTMLInputElement;
    fireEvent.change(keyword, { target: { value: "管理员" } });
    fireEvent.click(screen.getByRole("button", { name: /搜\s*索/ }));
    fireEvent.click(screen.getByRole("button", { name: "新建账号" }));
    const dialog = await screen.findByRole("dialog", { name: "新建账号" });
    fireEvent.change(within(dialog).getByLabelText("账号"), { target: { value: " 测试员工 " } });
    fireEvent.change(within(dialog).getByLabelText("显示名"), { target: { value: " 新员工 " } });
    fireEvent.change(within(dialog).getByLabelText("初始密码"), { target: { value: "offline-pass-42" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "创建账号" }));

    await waitFor(() => expect(keyword.value).toBe(""));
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
    const granted = { ...staffMember, id: "staff-2", username: "员工乙", can_view_purchase: true };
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
    // 只动了授权开关：其余字段未被实际改动，一律不进入请求体。
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toEqual({ can_view_purchase: true });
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
    // 并发编辑防护：另一位管理员停用该账号、改角色或改授权时，只改显示名的保存不能写回弹窗打开时的旧值。
    expect(body).toEqual({ display_name: "改名员工" });
    expect(body).not.toHaveProperty("role");
    expect(body).not.toHaveProperty("active");
    expect(body).not.toHaveProperty("can_view_purchase");
  }, 30_000);

  it("列表 active=true 只改显示名", async () => {
    const activeStaff: User = { ...staffMember, active: true };
    const renamed = { ...activeStaff, display_name: "只改显示名" };
    let list = [administrator, activeStaff];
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
    await screen.findByText(activeStaff.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${activeStaff.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    expect((within(dialog).getByRole("switch", { name: "账号状态" }) as HTMLButtonElement).getAttribute("aria-checked")).toBe("true");
    fireEvent.change(within(dialog).getByLabelText("显示名"), { target: { value: "只改显示名" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    const body = JSON.parse(String(patchRequest?.[1]?.body));
    expect(body).toEqual({ display_name: "只改显示名" });
    expect(body).not.toHaveProperty("active");
    expect(body).not.toHaveProperty("role");
    expect(body).not.toHaveProperty("can_view_purchase");
  }, 30_000);

  it("编辑员工触碰采购价开关后改回原值，提交仍不含授权字段", async () => {
    const renamed = { ...staffMember, display_name: "改名员工" };
    let list = [administrator, staffMember];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") return jsonResponse(renamed);
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    // touched 但值改回初始不算改动，不发送该字段；同时改动显示名保证保存仍是真实的 PATCH。
    fireEvent.change(within(dialog).getByLabelText("显示名"), { target: { value: "改名员工" } });
    const purchaseSwitch = within(dialog).getByRole("switch", { name: "查看采购价" });
    fireEvent.click(purchaseSwitch);
    fireEvent.click(purchaseSwitch);
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    const body = JSON.parse(String(patchRequest?.[1]?.body));
    expect(body).toEqual({ display_name: "改名员工" });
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
    expect(body).toEqual({ role: "admin" });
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
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toEqual({ can_view_purchase: false });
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
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toEqual({ active: true, can_view_purchase: true });
  }, 30_000);

  it("编辑员工切换启用开关时，PATCH 请求体包含启停状态", async () => {
    const deactivated = { ...staffMember, active: false };
    let list = [administrator, staffMember];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") {
        list = [administrator, deactivated];
        return jsonResponse(deactivated);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    fireEvent.click(within(dialog).getByRole("switch", { name: "账号状态" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toEqual({ active: false });
  }, 30_000);

  it("编辑员工改角色时，PATCH 请求体包含角色", async () => {
    const promoted = { ...staffMember, role: "admin" as const };
    let list = [administrator, staffMember];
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
    await pickRole(dialog, "管理员");
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toEqual({ role: "admin" });
  }, 30_000);

  it("同时改显示名和切换启用开关时，PATCH 请求体包含两个字段", async () => {
    const edited = { ...staffMember, display_name: "改名并停用", active: false };
    let list = [administrator, staffMember];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") {
        list = [administrator, edited];
        return jsonResponse(edited);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    // 多字段同时改动必须各自独立判断，不能互相排斥（else-if 会静默丢弃其中一个改动）。
    fireEvent.change(within(dialog).getByLabelText("显示名"), { target: { value: "改名并停用" } });
    fireEvent.click(within(dialog).getByRole("switch", { name: "账号状态" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toEqual({ display_name: "改名并停用", active: false });
  }, 30_000);

  it("编辑自己只改显示名时，PATCH 请求体不含角色和启停状态", async () => {
    const renamed = { ...administrator, display_name: "首席管理员" };
    let list = [administrator];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/admin-1" && init?.method === "PATCH") {
        list = [renamed];
        return jsonResponse(renamed);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(administrator.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${administrator.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    fireEvent.change(within(dialog).getByLabelText("显示名"), { target: { value: "首席管理员" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/admin-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    const body = JSON.parse(String(patchRequest?.[1]?.body));
    expect(body).toEqual({ display_name: "首席管理员" });
    expect(body).not.toHaveProperty("role");
    expect(body).not.toHaveProperty("active");
  }, 30_000);

  it("未实际改动任何字段时保存，不发 PATCH 并直接关闭弹窗", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage([administrator, staffMember]);
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    // 触碰后改回原值不算改动：touched 但值与打开弹窗时相同，仍不发送该字段。
    await pickRole(dialog, "管理员");
    await pickRole(dialog, "普通员工");
    const stateSwitch = within(dialog).getByRole("switch", { name: "账号状态" });
    fireEvent.click(stateSwitch);
    fireEvent.click(stateSwitch);
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(fetchMock.mock.calls.some(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH")).toBe(false);
  }, 30_000);

  it("打开编辑弹窗不改任何东西点保存，不发 PATCH、不出现账号已更新并关闭弹窗", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage([administrator, staffMember]);
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    await screen.findByRole("dialog", { name: "编辑账号" });
    fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")).toBe(false);
    expect(screen.queryByText("账号已更新")).toBeNull();
    expect(await screen.findByText("未修改")).toBeTruthy();
  }, 30_000);

  it("编辑自己不改任何东西点保存，不调用 onCurrentUserChanged", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage([administrator]);
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const onCurrentUserChanged = vi.fn();
    renderAccounts({ onCurrentUserChanged });
    await screen.findByText(administrator.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${administrator.username}` }));
    await screen.findByRole("dialog", { name: "编辑账号" });
    fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")).toBe(false);
    expect(screen.queryByText("账号已更新")).toBeNull();
    expect(onCurrentUserChanged).not.toHaveBeenCalled();
  }, 30_000);

  it("先打开采购价授权再停用账号保存，请求体不含 can_view_purchase:true", async () => {
    const deactivated = { ...staffMember, active: false, can_view_purchase: false };
    let list = [administrator, staffMember];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") {
        list = [administrator, deactivated];
        return jsonResponse(deactivated);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    // 开关先打开、账号再停用：开关被禁用但表单值仍为 true，组装请求体时必须滤掉授权 true，
    // 否则 {active:false, can_view_purchase:true} 会被后端 422 拒绝。
    fireEvent.click(within(dialog).getByRole("switch", { name: "查看采购价" }));
    fireEvent.click(within(dialog).getByRole("switch", { name: "账号状态" }));
    expect((within(dialog).getByRole("switch", { name: "查看采购价" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    const body = JSON.parse(String(patchRequest?.[1]?.body));
    expect(body).toEqual({ active: false });
    expect(body.can_view_purchase).not.toBe(true);
  }, 30_000);

  it("已授权员工撤销授权并停用，请求体保留显式撤销的 can_view_purchase:false", async () => {
    const granted = { ...staffMember, can_view_purchase: true };
    const deactivated = { ...granted, active: false, can_view_purchase: false };
    let list = [administrator, granted];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage(list);
      if (path === "/api/users/staff-1" && init?.method === "PATCH") {
        list = [administrator, deactivated];
        return jsonResponse(deactivated);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    // 显式撤销（false 且不同于初始值）必须照常发送，不能被停用过滤一并吞掉。
    fireEvent.click(within(dialog).getByRole("switch", { name: "查看采购价" }));
    fireEvent.click(within(dialog).getByRole("switch", { name: "账号状态" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toEqual({ active: false, can_view_purchase: false });
  }, 30_000);

  it("先打开采购价授权再停用又恢复启用，授权随保存正常提交", async () => {
    const regranted = { ...staffMember, can_view_purchase: true };
    let list = [administrator, staffMember];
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
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    // 启用开关停用后又改回初始值：该字段不发送，授权 true 也不该被停用过滤误伤。
    fireEvent.click(within(dialog).getByRole("switch", { name: "查看采购价" }));
    fireEvent.click(within(dialog).getByRole("switch", { name: "账号状态" }));
    fireEvent.click(within(dialog).getByRole("switch", { name: "账号状态" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const patchRequest = fetchMock.mock.calls.find(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH");
    expect(patchRequest).toBeDefined();
    expect(JSON.parse(String(patchRequest?.[1]?.body))).toEqual({ can_view_purchase: true });
  }, 30_000);

  it("停用账号临时启用并打开授权后改回停用，不发送仅含授权 true 的请求", async () => {
    const inactive = { ...staffMember, active: false };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith("/api/users?") && init?.method === "GET") return userPage([administrator, inactive]);
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderAccounts();
    await screen.findByText(staffMember.username);
    fireEvent.click(screen.getByRole("button", { name: `编辑账号 ${staffMember.username}` }));
    const dialog = await screen.findByRole("dialog", { name: "编辑账号" });
    // 启用→授权→改回停用：active 折腾回初始值不进请求体，后端按最终停用状态判定，
    // 仅剩 can_view_purchase:true 的请求必 422；最终无有效改动时不发 PATCH。
    fireEvent.click(within(dialog).getByRole("switch", { name: "账号状态" }));
    await waitFor(() => expect((within(dialog).getByRole("switch", { name: "查看采购价" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(within(dialog).getByRole("switch", { name: "查看采购价" }));
    fireEvent.click(within(dialog).getByRole("switch", { name: "账号状态" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(fetchMock.mock.calls.some(([path, init]) => path === "/api/users/staff-1" && init?.method === "PATCH")).toBe(false);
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
