// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import AppNavigation from "../components/AppNavigation";
import type { User } from "../api";

const user: User = { id: "staff-1", username: "worker", display_name: "员工甲", role: "user", active: true, can_view_purchase: false, created_at: "2026-10-11T00:00:00Z" };

beforeEach(() => {
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("账号退出后重新登录同一页面，更多抽屉保持关闭", async () => {
  const onSignOut = vi.fn(async () => {});
  const shell = (currentUser: User | null) => <ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={["/m/pn"]}><AppNavigation mobile user={currentUser} onSignOut={onSignOut} /></MemoryRouter></ConfigProvider>;
  const view = render(shell(user));
  fireEvent.click(screen.getByRole("button", { name: "更多" }));
  expect(screen.getByRole("button", { name: "更多" }).getAttribute("aria-expanded")).toBe("true");
  view.rerender(shell(null));
  expect(screen.queryByRole("navigation", { name: "手机主导航" })).toBeNull();
  view.rerender(shell({ ...user, id: "staff-2", display_name: "员工乙" }));
  expect(screen.getByRole("button", { name: "更多" }).getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByRole("dialog", { name: "更多" })).toBeNull();
}, 30_000);

it.each([false, true])("普通员工更多入口保留业务导航且不包含管理员入口（手机=%s）", async (mobile) => {
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={["/inbox"]}><AppNavigation mobile={mobile} user={user} onSignOut={async () => {}} /></MemoryRouter></ConfigProvider>);
  fireEvent.click(screen.getByRole("button", { name: "更多" }));
  const menu = mobile ? await screen.findByRole("dialog", { name: "更多" }) : await screen.findByRole("menu");
  expect(within(menu).getAllByRole("link").map((link) => link.textContent)).toEqual(["机型备件池", "资料待办", "批量上传", "库存", "PN 合并", "库存上架"]);
  expect(screen.queryByRole("link", { name: "Excel 协作表" })).toBeNull();
  expect(screen.queryByRole("link", { name: "账号管理" })).toBeNull();
});

it.each([false, true])("管理员更多入口保留账号管理与原生协作链接（手机=%s）", async (mobile) => {
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={["/accounts"]}><AppNavigation mobile={mobile} user={{ ...user, role: "admin" }} onSignOut={async () => {}} /></MemoryRouter></ConfigProvider>);
  fireEvent.click(screen.getByRole("button", { name: "更多" }));
  expect((await screen.findByRole("link", { name: "Excel 协作表" })).getAttribute("href")).toBe("/collaboration");
  expect(screen.getByRole("link", { name: "账号管理" }).getAttribute("href")).toBe("/accounts");
});
