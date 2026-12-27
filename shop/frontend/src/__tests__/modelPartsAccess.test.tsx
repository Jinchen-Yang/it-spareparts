// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { BrowserRouter } from "react-router-dom";
import { AuthProvider, useAuth } from "../auth/AuthContext";
import ModelPartsPage from "../pages/ModelPartsPage";
import { setCsrfToken } from "../api";

const mode = vi.hoisted(() => ({ unified: true }));
vi.mock("../deployment", async () => ({
  ...await vi.importActual<typeof import("../deployment")>("../deployment"),
  get unifiedMode() { return mode.unified; },
  shopUrl: (path: string) => mode.unified ? "/shop" + path : path,
}));
// 保留实际数据、宿主权限和机型页面，只去掉 Shadow DOM 样式隔离层。
vi.mock("../../prototypes/model-parts/EmbeddedPage", async () => import("../../prototypes/model-parts/LivePage"));

const catalog = {
  version: 3, revision: 8, models: [{ id: "m", name: "测试机型", brand: "样机", aliases: [] }],
  parts: [{ id: "1", pn: "PN-A", name: "测试电源", aliases: [], category: "电源", specs: [] }],
  members: [{ modelId: "m", partId: "1", quantity: 2,
    evidence: [{ rawPns: ["PN-A"], position: "后置", condition: "", source: "手册", status: "confirmed" }] }],
  pending: [],
};
const oldOrigin = "http://127.0.0.1:8000";
const linkName = { name: "在 itsp 维护" };

function Page() {
  return useAuth().user ? <ModelPartsPage /> : null;
}
function mount(itsp: boolean, filters: string, maintenanceUrl: string | null = oldOrigin + "/model-parts?ticket=private") {
  const base = mode.unified ? "/shop" : "";
  window.history.replaceState(null, "", base + "/model-parts" + filters);
  const read = vi.fn(async () => Response.json({ canMaintain: false, maintenanceUrl, catalog }));
  vi.stubGlobal("fetch", async (path: string) => {
    if (path === base + "/api/auth/me") return Response.json({ user: { id: "shop-1", role: "admin" }, csrf_token: "csrf" });
    if (path === "/api/unified/me") return Response.json({ shop: true, itsp, manage: false });
    if (path === base + "/api/model-parts/master-catalog") return read();
    if (path === base + "/api/model-parts/images") return Response.json({ items: [] });
    throw Error("未登记的请求 " + path);
  });
  render(<BrowserRouter basename={base || "/"}><AuthProvider><Page /></AuthProvider></BrowserRouter>);
  return read;
}

beforeEach(() => {
  mode.unified = true;
  localStorage.setItem("token", "test-token");
});
afterEach(() => {
  cleanup();
  setCsrfToken(null);
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it.each(["?", "#"])("双模块人员维护入口仅携带同源的机型筛选（%s）", async delimiter => {
  mount(true, delimiter + "model=m&q=PN-A&group=a%26b&group=c&ticket=hide");
  const target = new URL((await screen.findByRole("link", linkName) as HTMLAnchorElement).href);
  expect(target.origin + target.pathname).toBe(window.location.origin + "/model-parts");
  expect(target.search).toBe("");
  expect(target.hash).toBe("#model=m&q=PN-A&group=a%26b&group=c");
});

it("商城独有管理员可以查询机型，不显示主站维护入口", async () => {
  mount(false, "#model=m");
  await screen.findByRole("textbox", { name: "融合查询" });
  expect(screen.queryByRole("link", linkName)).toBeNull();
});

it("独立环境保留原配置的维护站点", async () => {
  mode.unified = false;
  mount(false, "#model=m");
  expect((await screen.findByRole("link", linkName) as HTMLAnchorElement).href).toBe(oldOrigin + "/model-parts#model=m");
});

it("切回商城时目录临时 503 保留估价草稿，恢复后延续输入", async () => {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value: function(this: HTMLDialogElement) { this.open = true; } },
    close: { configurable: true, value: function(this: HTMLDialogElement) { this.open = false; } },
  });
  const read = mount(true, "#model=m");
  fireEvent.click(await screen.findByRole("button", { name: "组合与估价" }));
  const select = screen.getByLabelText("后置 可选 PN") as HTMLSelectElement;
  fireEvent.change(select, { target: { value: select.options[1].value } });
  const price = () => screen.getByLabelText("后置 参考单价（元）") as HTMLInputElement;
  fireEvent.change(price(), { target: { value: "15.80" } });
  read.mockResolvedValueOnce(Response.json({ detail: "目录暂不可用" }, { status: 503 }));
  fireEvent.focus(window);
  expect(await screen.findByText(/刷新失败/)).toBeTruthy();
  expect(price().value).toBe("15.80");
  fireEvent.focus(window);
  await waitFor(() => expect(screen.queryByText(/刷新失败/)).toBeNull());
  expect(price().value).toBe("15.80");
});
