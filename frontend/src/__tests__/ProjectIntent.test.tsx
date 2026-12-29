import { lazy } from "react";
import ReactDOM from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "../test/antdRender";
import { quantities } from "../test/maintenanceQuantities";
import AppShell from "../AppShell";
import ErrorBoundary, { recordPreloadFailure } from "../components/ErrorBoundary";
import ProjectCard from "../components/maintenance/ProjectCard";
import type { BoardProjectRow } from "../api/maintenanceBossBoard";
import { matchDetailRoute, matchNavItem } from "../nav";
import { APP_VERSION } from "../version";

const panel = matchDetailRoute("/maintenance/projects/p-1")!;
const restricted = { state: "restricted", value: null, as_of: null } as const;
const row: BoardProjectRow = {
  quantity_summary: { ...quantities, needs_review: true, unclassified_qty: "2" },
  project_id: "p-1", project_code: "p-1", display_name: "项目甲", contract_nos: [],
  business_type: null, business_type_code: "unlabeled", lifecycle: "ongoing",
  period_from: null, period_to: null, is_archived: false, project_manager: null, salesperson: null,
  contract_amount_inc_tax: restricted, contract_shared: false, contract_incomplete: false,
  known_apply_cost_inc_tax: restricted, known_apply_cost_ex_tax: restricted, procured_qty: restricted,
  collection_preview_inc_tax: restricted, expense_cost_inc_tax: restricted, requisition_cost_inc_tax: restricted,
  cost_ratio_pct: restricted, card_status: null, has_activity_in_window: false, pre_delivery_order_count: 0,
  orders_ytd: restricted, lines_ytd: restricted, shipped_qty: restricted,
  returned_good_qty: restricted, returned_bad_qty: restricted,
};

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("seen_version", APP_VERSION);
  localStorage.setItem("permissions", '{"page_maintenance":true}');
  vi.spyOn(window, "matchMedia").mockImplementation((media) => ({
    media, matches: true, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  }));
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  vi.stubGlobal("fetch", vi.fn());
  vi.spyOn(XMLHttpRequest.prototype, "send").mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  Reflect.deleteProperty(navigator, "connection");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

function setup(hasAccess = true) {
  const load = vi.spyOn(panel, "load");
  const Panel = lazy(() => panel.load());
  const enter = vi.fn();
  const home = { ...matchNavItem("/maintenance")!, load: vi.fn().mockResolvedValue({}) };
  const dashboard = { ...matchNavItem("/maintenance/dashboard")!, load: vi.fn().mockResolvedValue({}) };
  render(
    <MemoryRouter initialEntries={["/maintenance"]}>
      <Routes>
        <Route element={<AppShell allowed={hasAccess ? [home, dashboard] : []} onLogout={vi.fn()} onToken={vi.fn()} />}>
          <Route path="/maintenance" element={<>
            <ProjectCard row={row} onEnter={enter} />
            <a href="/shop/maintenance/projects/p-1">商城</a>
            <a href="https://outside.invalid/maintenance/projects/p-1">外站</a>
            <a href="/maintenance/projects/p-1/report.xlsx">下载</a>
          </>} />
          <Route path={panel.path} element={<Panel />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
  return { load, enter, home, dashboard, link: screen.getByRole("link", { name: /进入面板/ }) };
}

it.each(["mouseEnter", "focus"] as const)("%s 仅预取主站项目链接的代码，不读写业务数据、工作簿或审计", async (event) => {
  const { load, enter, dashboard, link } = setup();
  for (const label of ["项目甲", "商城", "外站", "下载"]) fireEvent[event](screen.getByText(label));
  expect(load).not.toHaveBeenCalled();
  fireEvent[event](link);
  expect(load).toHaveBeenCalledTimes(1);
  // 真正执行动态 import，连模块顶层的网络副作用也要验证。
  await load.mock.results[0].value;
  expect(fetch).not.toHaveBeenCalled();
  expect(XMLHttpRequest.prototype.send).not.toHaveBeenCalled();
  expect(enter).not.toHaveBeenCalled();
  expect(dashboard.load).not.toHaveBeenCalled();
});

it("数量核对链接预取面板代码，普通点击保存位置并在站内导航", async () => {
  const { load, enter } = setup();
  load.mockResolvedValue({ default: () => <div>已进入核对面板</div> });
  const review = screen.getByRole("link", { name: "查看全部待核对记录" });
  expect(review).toHaveAttribute("href", "/maintenance/projects/p-1?review=all");
  fireEvent.focus(review);
  expect(load).toHaveBeenCalledTimes(1);
  expect(enter).not.toHaveBeenCalled();
  fireEvent.click(review);
  expect(await screen.findByText("已进入核对面板")).toBeInTheDocument();
  expect(enter).toHaveBeenCalledTimes(1);
});

it("修饰键或中键打开核对页保留原生链接行为，不记录当前页离开", () => {
  const { enter } = setup();
  const review = screen.getByRole("link", { name: "实收类型待核对 2" });
  expect(review).toHaveAttribute("href", "/maintenance/projects/p-1?review=classification");
  const prevented: boolean[] = [];
  // 在路由处理后阻止 jsdom 执行文档跳转，记录页面自身是否拦截了点击。
  const capture = (event: MouseEvent) => {
    prevented.push(event.defaultPrevented);
    event.preventDefault();
  };
  window.addEventListener("click", capture);
  try {
    for (const options of [{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { altKey: true }, { button: 1 }]) {
      fireEvent.click(review, options);
    }
  } finally {
    window.removeEventListener("click", capture);
  }
  expect(prevented).toEqual([false, false, false, false, false]);
  expect(enter).not.toHaveBeenCalled();
  expect(review).toBeInTheDocument();
});

it("当前账号无项目入口时，内容中的项目链接不触发预取", () => {
  const { load, link } = setup(false);
  fireEvent.mouseEnter(link);
  fireEvent.focus(link);
  expect(load).not.toHaveBeenCalled();
});

it.each([{ saveData: true }, { effectiveType: "slow-2g" }, { effectiveType: "2g" }])(
  "省流或弱网 %j 时跳过菜单和详情预取，正常加载当前页并可点击进入",
  async (connection) => {
    Object.defineProperty(navigator, "connection", { configurable: true, value: connection });
    const { load, home, dashboard, link, enter } = setup();
    load.mockResolvedValue({ default: () => <div>已进入项目</div> });
    fireEvent.mouseEnter(link);
    fireEvent.focus(screen.getByRole("menuitem", { name: /数据看板/ }));
    expect(home.load).toHaveBeenCalledTimes(1);
    expect(load).not.toHaveBeenCalled();
    expect(dashboard.load).not.toHaveBeenCalled();
    fireEvent.click(link);
    expect(await screen.findByText("已进入项目")).toBeInTheDocument();
    expect(enter).toHaveBeenCalledTimes(1);
  },
);

it("项目代码预取失败不阻断正式导航", async () => {
  const { load, enter, link } = setup();
  load.mockRejectedValueOnce(new Error("项目模块暂时不可用"))
    .mockResolvedValue({ default: () => <div>恢复后进入项目</div> });
  await act(async () => { fireEvent.mouseEnter(link); });
  expect(load).toHaveBeenCalledTimes(1);
  expect(enter).not.toHaveBeenCalled();
  fireEvent.click(link);
  expect(await screen.findByText("恢复后进入项目")).toBeInTheDocument();
  expect(enter).toHaveBeenCalledTimes(1);
});

it("生产构建预取菜单代码失败不会刷新正在填写的页面", async () => {
  const { dashboard } = setup();
  vi.spyOn(ReactDOM, "createRoot").mockReturnValue({ render: vi.fn(), unmount: vi.fn() });
  await import("../main");
  // 生产构建会先派发 vite:preloadError，再让动态 import 拒绝。
  dashboard.load.mockImplementationOnce(async () => {
    const error = new Error("看板模块暂时不可用");
    window.dispatchEvent(Object.assign(new Event("vite:preloadError", { cancelable: true }), { payload: error }));
    throw error;
  });
  await act(async () => { fireEvent.focus(screen.getByRole("menuitem", { name: /数据看板/ })); });
  expect(dashboard.load).toHaveBeenCalledTimes(1);
  expect(sessionStorage.getItem("chunk_reload_at")).toBeNull();
});

it("仅正式渲染遇到 Vite 加载失败时自动刷新，30 秒内只尝试一次", () => {
  const reload = vi.fn();
  vi.spyOn(console, "error").mockImplementation(() => {});
  const boundary = new ErrorBoundary({ children: null });
  const error = new Error("模块已过期");
  recordPreloadFailure(Object.assign(new Event("vite:preloadError"), { payload: error }));
  vi.stubGlobal("window", { location: { reload } });
  boundary.componentDidCatch(new Error("其它渲染异常"), {});
  expect(reload).not.toHaveBeenCalled();
  boundary.componentDidCatch(error, {});
  boundary.componentDidCatch(error, {});
  expect(reload).toHaveBeenCalledTimes(1);
});
