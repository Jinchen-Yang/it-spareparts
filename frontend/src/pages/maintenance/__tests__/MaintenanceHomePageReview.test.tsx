import { BrowserRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "../../../test/antdRender";
import { quantities } from "../../../test/maintenanceQuantities";
import { getBoardProjects, observeScroll, page, row } from "./MaintenanceHomePage.fixtures";
import { api } from "../../../api";
import MaintenanceHomePage from "../MaintenanceHomePage";
import MaintenanceProjectPanelPage from "../MaintenanceProjectPanelPage";
import { forgetWallPosition } from "../useProjectWall";

// 使用真实墙、面板、核对抽屉与浏览器历史，只隔离概览页签及服务端数据。
vi.mock("../panel/OverviewTab", () => ({ default: () => null }));

afterEach(() => {
  cleanup();
  forgetWallPosition();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

it("第二页进入数量核对，关闭抽屉返回时重读两页、恢复滚动并从第三页续载", async () => {
  const wall = "/maintenance?lifecycle=all&business_type=spare";
  window.history.replaceState({ idx: 0 }, "", wall);
  const intersect = observeScroll();
  const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  const target = {
    ...row("p21", "第二页原卡片"),
    quantity_summary: { ...quantities, needs_review: true, unclassified_qty: "2" },
  };
  getBoardProjects.mockImplementation(async ({ page: current, page_size }) => {
    const rows = page_size === 40
      ? [row("p1"), row("p21", "第二页新数据")]
      : [current === 2 ? target : row(current === 1 ? "p1" : "p41")];
    return { data: { ...page(rows).data, page: current, page_size, total: 41 } };
  });
  const detail = "/maintenance/projects/stable/p21";
  const board = "/maintenance/boss-board/projects/p21";
  vi.spyOn(api, "get").mockImplementation(async (url) => {
    if (url === detail) return { data: { project: { ...target, is_active: true } } };
    if (url === detail + "/workspace") return { data: {
      project: { metrics: {} }, collection_snapshots: { rows: [], total: 0 },
    } };
    if (url === board) return { data: target };
    if (url === board + "/quantity-review") return { data: {
      rows: [{ kind: "receipt", id: "R1", number: "待核实收单", reasons: ["classification"] }],
      can_view_demands: false,
    } };
    throw new Error("未知请求 " + url);
  });
  render(<BrowserRouter><Routes>
    <Route path="/maintenance" element={<MaintenanceHomePage />} />
    <Route path="/maintenance/projects/:projectId" element={<MaintenanceProjectPanelPage />} />
  </Routes></BrowserRouter>);
  await screen.findByText("p1");
  await act(async () => { intersect(); });
  const review = await screen.findByRole("link", { name: "实收类型待核对 2" });
  vi.stubGlobal("scrollY", 820);
  fireEvent.click(review);
  const drawer = await screen.findByRole("dialog", { name: "数量核对" });
  expect(window.location.pathname + window.location.search).toBe("/maintenance/projects/p21?review=classification");
  expect(await within(drawer).findByText("待核实收单")).toBeVisible();
  vi.stubGlobal("scrollY", 0);
  fireEvent.click(within(drawer).getByRole("button", { name: /close|关闭/i }));
  await waitFor(() => expect(window.location.search).toBe(""));
  fireEvent.click(screen.getByText(/返回项目墙/));
  expect(await screen.findByText("第二页新数据")).toBeInTheDocument();
  expect(window.location.pathname + window.location.search).toBe(wall);
  expect(screen.queryByText("第二页原卡片")).toBeNull();
  expect(scroll).toHaveBeenCalledWith(0, 820);
  await act(async () => { intersect(); });
  await screen.findByText("p41");
  expect(getBoardProjects.mock.calls.map(([p]) => [p.page, p.page_size])).toEqual([
    [1, 20], [2, 20], [1, 40], [3, 20],
  ]);
  expect(getBoardProjects.mock.calls.every(([p]) => p.lifecycle === "all" && p.business_type === "spare")).toBe(true);
});
