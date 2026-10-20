// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { ConfigProvider } from "antd";
import CatalogTasksPage from "../pages/CatalogTasksPage";
import { setCsrfToken } from "../api";
import { json } from "./export-fixtures";
import type { CatalogTask } from "../api/catalogTasks";

vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "staff" } }) }));
const task: CatalogTask = { pn_id: "pn-z", pn_display: "Z-SYNTH", summary: "合成商品说明", catalog_revision: 1, assignment_revision: 7, assignee: null, updated_at: "2026-10-20T00:00:00Z", completeness: { complete: false, rule: "general", missing_fields: [{ field: "summary", label: "商品简介", reason: "missing" }], conflicts: [] } };
beforeEach(() => {
  setCsrfToken("synthetic");
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
});
afterEach(() => { cleanup(); setCsrfToken(null); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
function mount(items: CatalogTask[]) {
  const writes: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/catalog-assignment")) {
      writes.push(JSON.parse(String(init?.body)));
      return json({ pn_id: task.pn_id, assignee_id: "staff", revision: 8 });
    }
    if (url.endsWith("/assignees")) return json({ items: [{ id: "staff", display_name: "合成员工" }] });
    return json({ items, total: items.length, page: 1, page_size: 20 });
  }));
  const view = render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter><CatalogTasksPage /></MemoryRouter></ConfigProvider>);
  return { ...view, writes };
}
it("表格保持服务端顺序，按需展开缺项及单行分派，保留负责人版本", async () => {
  const { writes } = mount([task, { ...task, pn_id: "pn-a", pn_display: "A-SYNTH" }]);
  const table = (await screen.findByText("Z-SYNTH")).closest("table")!;
  expect(within(table).getAllByRole("link").map((link) => link.textContent)).toEqual(["Z-SYNTH", "A-SYNTH"]);
  expect(screen.queryByText("合成商品说明")).toBeNull();
  expect(screen.queryByRole("button", { name: "我来处理" })).toBeNull();
  fireEvent.click(screen.getByLabelText("展开 Z-SYNTH"));
  expect(screen.getByText("合成商品说明")).toBeTruthy();
  expect(screen.getByText("商品简介")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "我来处理" }));
  await waitFor(() => expect(writes).toEqual([{ expected_revision: 7, assignee_id: "staff" }]));
  fireEvent.click(screen.getByLabelText("收起 Z-SYNTH"));
  expect(screen.queryByRole("button", { name: "我来处理" })).toBeNull();
}, 15_000);
it("空待办保留范围提示并隐藏分页", async () => {
  const view = mount([]);
  await screen.findByText(/零库存 PN 未列入默认范围/);
  expect(view.container.querySelector(".ant-pagination")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
}, 15_000);
function stubWidth(width: number) {
  vi.stubGlobal("ResizeObserver", class {
    constructor(private readonly callback: ResizeObserverCallback) {}
    observe(target: Element) { this.callback([{ target, contentRect: { width } } as unknown as ResizeObserverEntry], this as unknown as ResizeObserver); }
    unobserve() {}
    disconnect() {}
  });
}
it("320 宽（容器 288px）把负责人并入 PN 列，PN 列不被挤成一字一行", async () => {
  stubWidth(288);
  mount([{ ...task, pn_display: "875940-001", assignee: { id: "staff", display_name: "合成员工" } }]);
  const table = (await screen.findByText("875940-001")).closest("table")!;
  expect(within(table).queryByRole("columnheader", { name: "负责人" })).toBeNull();
  const pnCell = screen.getByText("875940-001").closest("td")!;
  expect(within(pnCell).getByText("合成员工")).toBeTruthy();
}, 15_000);
it("390 宽（容器 358px）保留独立负责人列", async () => {
  stubWidth(358);
  mount([{ ...task, assignee: null }]);
  const table = (await screen.findByText("Z-SYNTH")).closest("table")!;
  expect(within(table).getByRole("columnheader", { name: "负责人" })).toBeTruthy();
  expect(within(screen.getByText("Z-SYNTH").closest("td")!).queryByText("未认领")).toBeNull();
}, 15_000);
