import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import AppShell from "../AppShell";
import { UnifiedContext } from "../UnifiedAccess";
import { matchDetailRoute, matchNavItem, type NavItem } from "../nav";
import { cleanup, fireEvent, render, screen } from "../test/antdRender";
import { APP_VERSION } from "../version";

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("seen_version", APP_VERSION);
  localStorage.setItem("role", "admin");
  localStorage.setItem("name", "甲");
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

function shell(allowed: NavItem[], shop: boolean, logout = vi.fn()) {
  const membership = {
    id: 1, itsp: true, shop, shop_admin: false, manage: true, clearSession: vi.fn(),
  };
  return (
    <UnifiedContext.Provider value={membership}>
      <MemoryRouter initialEntries={["/maintenance"]}>
        <Routes>
          <Route element={<AppShell allowed={allowed} onLogout={logout} onToken={vi.fn()} />}>
            <Route path="/maintenance" element={<a href="/maintenance/projects/p-1">项目详情</a>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </UnifiedContext.Provider>
  );
}

it("同一外壳收到范围收缩时移除商城入口，禁止继续预取项目面板", () => {
  vi.spyOn(window, "matchMedia").mockImplementation((media) => ({
    media, matches: !media.includes("max-width"), onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  }));
  const panel = matchDetailRoute("/maintenance/projects/p-1")!;
  const prefetch = vi.spyOn(panel, "load").mockResolvedValue({ default: () => null });
  const home = { ...matchNavItem("/maintenance")!, load: async () => ({ default: () => null }) };
  const { rerender } = render(shell([home], true));
  expect(screen.getByRole("link", { name: "电商子公司" })).toHaveAttribute("href", "/shop/");
  const link = screen.getByRole("link", { name: "项目详情" });
  fireEvent.focus(link);
  expect(prefetch).toHaveBeenCalledTimes(1);

  rerender(shell([], false));
  expect(screen.queryByRole("link", { name: "电商子公司" })).toBeNull();
  expect(screen.getByRole("link", { name: "项目详情" })).toBe(link);
  fireEvent.mouseEnter(link);
  fireEvent.focus(link);
  expect(prefetch).toHaveBeenCalledTimes(1);
});

it("窄屏用户菜单反映当前身份，退出只调用当前会话的处理函数", async () => {
  const previous = vi.fn();
  const current = vi.fn();
  const { rerender } = render(shell([], false, previous));
  localStorage.setItem("role", "readonly");
  localStorage.setItem("name", "乙");
  rerender(shell([], false, current));
  fireEvent.click(screen.getByRole("button", { name: "用户菜单" }));
  expect(await screen.findByText("乙")).toBeInTheDocument();
  expect(screen.getByText("只读")).toBeInTheDocument();
  expect(screen.queryByText("管理员")).toBeNull();
  fireEvent.click(screen.getByText("退出登录"));
  expect(previous).not.toHaveBeenCalled();
  expect(current).toHaveBeenCalledTimes(1);
});
