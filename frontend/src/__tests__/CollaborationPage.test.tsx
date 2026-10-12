// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter, useNavigate } from "react-router-dom";
import CollaborationPage from "../pages/CollaborationPage";
import App from "../App";
import { onUnauthorized, setCsrfToken, type CollaborationPreview, type CollaborationRows, type User } from "../api";

vi.setConfig({ testTimeout: 20_000 });

const workbook = { id: "book-1", file_name: "脱敏台账.xlsx", sheets: [{ name: "备件明细" }, { name: "台账" }], revision: 3, batch_id: "batch-1", batch_status: "applied", status: "linked", created_at: "2026-10-01T00:00:00Z" };
const data: CollaborationRows = { workbook, columns: [{ column: 1, letter: "A", label: "实收 PN", original_label: "实收 PN" }, { column: 2, letter: "B", label: "数量", original_label: "数量" }, { column: 3, letter: "C", label: "无表头", original_label: "" }, { column: 4, letter: "D", label: "时长", original_label: "时长" }], items: [{ id: "row-2", sheet_name: "备件明细", row_number: 2, inventory_status: "inventory", message: "有效入库明细", cells: [
  { column: 1, coordinate: "A2", value: "PN-A", original_value: "PN-A", overridden: false, data_type: "s", number_format: "General", formula: null, cached_value: null },
  { column: 2, coordinate: "B2", value: 0, original_value: 0, overridden: false, data_type: "n", number_format: "0", formula: null, cached_value: null },
  { column: 3, coordinate: "C2", value: "=1+1", original_value: "=1+1", overridden: false, data_type: "f", number_format: "General", formula: "=1+1", cached_value: 2 },
  { column: 4, coordinate: "D2", value: { days: 2, seconds: 12, microseconds: 0 }, original_value: { days: 2, seconds: 12, microseconds: 0 }, overridden: false, data_type: "d", number_format: "[h]:mm:ss", formula: null, cached_value: null },
], matched_pn: { id: "pn-a", pn_norm: "PN-A", pn_display: "PN-A", thumbnail_url: "https://offline.example/thumb", image_url: "https://offline.example/original" } }], total: 51, page: 1, page_size: 50 };
const preview: CollaborationPreview = { preview_id: "preview-1", archive_id: "book-1", expected_revision: 3, status: "previewed", applied_revision: null, expires_at: "2099-01-01T00:00:00Z", reason: "核对标签修正", changes: [{ row_id: "row-2", sheet_name: "备件明细", row_number: 2, column: 1, coordinate: "A2", before: "PN-A", after: "PN-B" }], stock_changes: [{ pn: "PN-A", grade: "good", quantity_before: 1, delta: -1, quantity_after: 0 }, { pn: "PN-B", grade: "good", quantity_before: 0, delta: 1, quantity_after: 1 }], notices: ["仅变更实收归属，总库存保持不变。"] };
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
function page() { return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={["/collaboration?archive=book-1"]}><CollaborationPage /></MemoryRouter></ConfigProvider>); }
async function draftPn(value = "PN-B") {
  fireEvent.click(await screen.findByRole("button", { name: "编辑第 2 行 实收 PN A" }));
  const editor = await screen.findByRole("dialog", { name: "编辑 备件明细 · 第 2 行" });
  fireEvent.change(within(editor).getByLabelText("实收 PN（A）"), { target: { value } });
  fireEvent.click(within(editor).getByRole("button", { name: "暂存本行修改" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "编辑 备件明细 · 第 2 行" })).toBeNull());
}
beforeEach(() => {
  configure({ asyncUtilTimeout: 10_000 }); setCsrfToken("offline-collaboration-csrf");
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  const style = window.getComputedStyle.bind(window); vi.spyOn(window, "getComputedStyle").mockImplementation((element) => style(element));
});
afterEach(() => { cleanup(); setCsrfToken(null); onUnauthorized(null); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("原列和只读图片可查，暂存只提交改过的单元格；预览后网络未知重试同ID才确认库存", async () => {
  let confirmations = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.startsWith("/api/collaboration/workbooks/book-1/rows?")) return json(confirmations > 1 ? { ...data, workbook: { ...workbook, revision: 4 }, items: [{ ...data.items[0], cells: [{ ...data.items[0].cells[0], value: "PN-B", overridden: true }, ...data.items[0].cells.slice(1)] }] } : data);
    if (path === "/api/collaboration/workbooks/book-1/previews") {
      expect(JSON.parse(String(init?.body))).toEqual({ expected_revision: 3, reason: "核对标签修正", changes: [{ row_id: "row-2", column: 1, value: "PN-B" }] }); return json(preview);
    }
    if (path === "/api/collaboration/previews/preview-1/confirm") { confirmations++; if (confirmations === 1) throw new TypeError("offline network"); return json({ ...preview, status: "applied", applied_revision: 4 }); }
    throw new Error(`未登记：${path}`);
  });
  vi.stubGlobal("fetch", fetchMock); page();
  const image = await screen.findByAltText("PN-A 缩略图");
  expect(image.getAttribute("src")).toBe("https://offline.example/thumb");
  expect(screen.getByRole("link", { name: "打开图片链接" }).getAttribute("href")).toBe("https://offline.example/original");
  expect(screen.getByRole("button", { name: "编辑第 2 行 无表头 C" }).textContent).toContain("=1+1");
  await draftPn();
  const previewButton = screen.getByRole("button", { name: "预览修改与库存影响" }) as HTMLButtonElement;
  expect(previewButton.disabled).toBe(true); expect(confirmations).toBe(0);
  fireEvent.change(screen.getByLabelText("修改原因"), { target: { value: "核对标签修正" } }); fireEvent.click(previewButton);
  const modal = await screen.findByRole("dialog", { name: "确认协作表修改" });
  expect(within(modal).getByText("仅变更实收归属，总库存保持不变。")).toBeTruthy();
  expect(within(modal).getByText("+1")).toBeTruthy(); expect(confirmations).toBe(0);
  fireEvent.click(within(modal).getByRole("button", { name: "确认提交修改" }));
  const retry = await within(modal).findByRole("button", { name: "重试同一次确认" });
  expect((within(modal).getByRole("button", { name: "返回编辑" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(retry);
  await screen.findByText("已提交 1 个单元格修改，当前版本 4。原始工作簿保持不变。");
  expect(confirmations).toBe(2);
  const posts = fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(posts.every(([, init]) => new Headers(init?.headers).get("X-CSRF-Token") === "offline-collaboration-csrf")).toBe(true);
  expect(posts.slice(1).every(([path, init]) => path === "/api/collaboration/previews/preview-1/confirm" && init?.body === undefined)).toBe(true);
  expect(screen.queryByRole("dialog", { name: "确认协作表修改" })).toBeNull();
});

it("409版本冲突保留草稿供核对，必须重载后重新预览，不能确认旧数据", async () => {
  let reads = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.includes("/rows?")) { reads++; return json({ ...data, workbook: { ...workbook, revision: reads === 1 ? 3 : 4 } }); }
    if (path.endsWith("/previews")) return json({ detail: "工作簿已由其他人修改" }, 409);
    throw new Error("不应确认");
  });
  vi.stubGlobal("fetch", fetchMock); page(); await draftPn();
  fireEvent.change(screen.getByLabelText("修改原因"), { target: { value: "修正" } }); fireEvent.click(screen.getByRole("button", { name: "预览修改与库存影响" }));
  await screen.findByText("工作簿已由其他人修改");
  expect((screen.getByRole("button", { name: "预览修改与库存影响" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "清空草稿并重新载入" }));
  await screen.findByText("版本 4");
  expect(screen.queryByText("PN-A → PN-B")).toBeNull();
  expect(fetchMock.mock.calls.some(([path]) => String(path).endsWith("/confirm"))).toBe(false);
});

it("跨50行分页继续保留草稿与原版本，数值0/公式等未修改单元格不被一起覆盖", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.includes("/rows?")) { const url = new URL(path, "https://offline.example"); expect(url.searchParams.get("page_size")).toBe("50"); return json({ ...data, page: Number(url.searchParams.get("page")) }); }
    throw new Error("非预期请求");
  });
  vi.stubGlobal("fetch", fetchMock); page(); await draftPn();
  fireEvent.click(screen.getByTitle("2"));
  await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => String(path).includes("page=2&page_size=50"))).toBe(true));
  expect(screen.getByText("PN-A → PN-B")).toBeTruthy();
  expect(screen.getByText("待提交修改 · 1 个单元格")).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "编辑第 2 行 实收 PN A" }));
  const editor = await screen.findByRole("dialog", { name: "编辑 备件明细 · 第 2 行" });
  expect((within(editor).getByLabelText("实收 PN（A）") as HTMLTextAreaElement).value).toBe("PN-B");
  expect((within(editor).getByLabelText("数量（B）") as HTMLTextAreaElement).value).toBe("0");
  fireEvent.change(within(editor).getByLabelText("实收 PN（A）"), { target: { value: "PN-A" } });
  fireEvent.click(within(editor).getByRole("button", { name: "暂存本行修改" }));
  await screen.findByText("待提交修改 · 0 个单元格");
});

it("修改记录展示字段与库存差量，图片链接不能作为可编辑列", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => String(input).includes("/history?") ? json({ items: [{ ...preview, status: "applied", applied_revision: 4, actor_id: "admin-1", created_at: "2026-10-01T00:00:00Z", applied_at: "2026-10-01T00:01:00Z" }], total: 1, page: 1, page_size: 50 }) : json(data)));
  page(); await screen.findByText("脱敏台账.xlsx");
  fireEvent.click(screen.getByRole("button", { name: "修改记录" }));
  const history = await screen.findByRole("dialog", { name: "协作表修改记录" });
  await within(history).findByText("核对标签修正");
  expect(within(history).getByText("已提交")).toBeTruthy();
  expect(within(history).getByText("admin-1")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /编辑.*商品图片/ })).toBeNull();
});

it("普通员工不能打开协作表或看到管理员入口", async () => {
  const user: User = { id: "staff", username: "staff", display_name: "员工", role: "user", active: true, created_at: "2026-10-01T00:00:00Z" };
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path === "/api/auth/me") return json({ user, csrf_token: "offline-user" });
    if (path === "/api/imports/config") return json({ configured: false, message: "未配置", max_file_bytes: 100, max_rows: 100 });
    if (path.startsWith("/api/imports?")) return json({ items: [], total: 0, page: 1, page_size: 20 });
    if (path === "/api/cloud-services/images") return json({ state: "ready" });
    return json({ detail: "离线未登记" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock); window.history.replaceState({}, "", "/collaboration");
  render(<ConfigProvider theme={{ token: { motion: false } }}><App /></ConfigProvider>);
  await screen.findByRole("heading", { name: "库存导入与导出" });
  expect(screen.queryByRole("link", { name: "Excel 协作表" })).toBeNull();
  expect(fetchMock.mock.calls.some(([path]) => String(path).includes("/collaboration/"))).toBe(false);
});


it("手输超出安全整数的编号不得静默舍入，提示改用文本", async () => {
  const fetchMock = vi.fn(async () => json(data)); vi.stubGlobal("fetch", fetchMock); page();
  fireEvent.click(await screen.findByRole("button", { name: "编辑第 2 行 数量 B" }));
  const editor = await screen.findByRole("dialog", { name: "编辑 备件明细 · 第 2 行" });
  fireEvent.change(within(editor).getByLabelText("数量（B）"), { target: { value: "9007199254740993" } });
  fireEvent.click(within(editor).getByRole("button", { name: "暂存本行修改" }));
  expect(within(editor).getByText("数量 超出安全整数范围，请将编号按文本填写。")).toBeTruthy();
  expect(fetchMock).toHaveBeenCalledTimes(1);
});


it("同组件历史导航切到B档案，中止A预览并忽略迟到结果，不能在B页确认A", async () => {
  let finish!: (response: Response) => void;
  let signal: AbortSignal | null | undefined;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.includes("/book-1/rows?")) return json(data);
    if (path.includes("/book-2/rows?")) return json({ ...data, workbook: { ...workbook, id: "book-2", file_name: "另一个工作簿.xlsx" } });
    if (path.endsWith("/previews")) { signal = init?.signal; return new Promise<Response>((resolve) => { finish = resolve; }); }
    throw new Error("不得确认错档");
  });
  function SwitchArchive() { const navigate = useNavigate(); return <button onClick={() => navigate("/collaboration?archive=book-2")}>历史导航到 B</button>; }
  vi.stubGlobal("fetch", fetchMock);
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={["/collaboration?archive=book-1"]}><SwitchArchive /><CollaborationPage /></MemoryRouter></ConfigProvider>);
  await draftPn(); fireEvent.change(screen.getByLabelText("修改原因"), { target: { value: "修正" } });
  fireEvent.click(screen.getByRole("button", { name: "预览修改与库存影响" }));
  await waitFor(() => expect(finish).toBeDefined());
  fireEvent.click(screen.getByRole("button", { name: "历史导航到 B" }));
  await screen.findByText("另一个工作簿.xlsx"); expect(signal?.aborted).toBe(true);
  await act(async () => finish(json(preview)));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "确认协作表修改" })).toBeNull());
  expect(screen.getByText("待提交修改 · 0 个单元格")).toBeTruthy();
  expect(fetchMock.mock.calls.some(([path]) => String(path).endsWith("/confirm"))).toBe(false);
});
