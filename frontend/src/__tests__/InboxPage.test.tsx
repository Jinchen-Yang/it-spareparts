// @vitest-environment jsdom
import { beforeEach, afterEach, it, expect, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, act } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import InboxPage, { filenamePn } from "../pages/InboxPage";
import { setCsrfToken } from "../api/client";
import type { InboxConfirm, InboxItem } from "../api/inbox";
vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "employee-B" } }) }));
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
// 按用户看到的文本和标签定位，再确认实际按钮／选项节点，保留全部业务断言。
// 避免 getByRole 为每个不匹配候选反复计算完整 Ant Design CSS；可见性另由浏览器验收。
const base: InboxItem = { id: "shared", upload_id: "upload-A", group_id: "group", source: "phone", filename: "DDR4-2666P-R_1.jpg", status: "ready", revision: 3, processing_stage: null, task_status: "done", created_at: "2026-10-12", updated_at: "2026-10-12", uploaded_by: { id: "employee-A", username: "同事甲" }, bytes: 100, candidates: [], recognition_status: "pending" };
let item: InboxItem;
function buttonFor(element: HTMLElement): HTMLButtonElement { const button = element.closest("button"); expect(button).not.toBeNull(); return button!; }
function getButton(name: string | RegExp) { return buttonFor(screen.getByText(name, { selector: "button, button *" })); }
async function findButton(name: string | RegExp) { return buttonFor(await screen.findByText(name, { selector: "button, button *" })); }
function queryButton(name: string | RegExp) { return screen.queryByText(name, { selector: "button, button *" })?.closest("button") || null; }
async function findOption(name: string) { const option = (await screen.findByText(name, { selector: "[role=option] *" })).closest('[role="option"]'); expect(option).not.toBeNull(); return option!; }
function mount() { return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={["/inbox?item=shared"]}><InboxPage /></MemoryRouter></ConfigProvider>); }
function api(extra?: (path: string, init: RequestInit) => Response | undefined | Promise<Response | undefined>) {
  const mock = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const path = String(input); const result = await extra?.(path, init); if (result) return result;
    if (path.startsWith("/api/inbox?")) return json({ items: [item], total: 1, page: 1, page_size: 24 });
    if (path === "/api/inbox/shared") return json(item);
    if (path.startsWith("/api/pn/suggest?")) return json({ items: [], query: "" });
    if (path.startsWith("/api/pn/lookup?")) return json({ detail: "PN 不存在" }, 404);
    throw new Error(`Unexpected ${init.method || "GET"} ${path}`);
  }); vi.stubGlobal("fetch", mock); return mock;
}
beforeEach(() => { const computedStyle = window.getComputedStyle.bind(window); vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computedStyle(element)); item = { ...base }; setCsrfToken("test"); vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }))); });
afterEach(() => { cleanup(); setCsrfToken(null); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
it("全员读取同事已存图片，文件名仅提建议，明确新建后才归档；未知结果重试同键", async () => {
  const payloads: unknown[] = [];
  const mock = api((path, init) => {
    if (path === "/api/inbox/shared/confirm") { payloads.push(JSON.parse(String(init.body))); if (payloads.length === 1) return json({ detail: "响应暂不可用" }, 503); item = { ...item, status: "assigning", pn_id: "new-pn" }; return json(item, 202); }
  }); mount();
  await screen.findByText("上传人：同事甲");
  expect(filenamePn(item.filename)).toBe("DDR4-2666P-R_1");
  expect(filenamePn("XEON.6248R-v2.PNG")).toBe("XEON.6248R-v2");
  fireEvent.click(getButton("用此编号查找"));
  const create = await findButton("明确新建 DDR4-2666P-R_1 并归档");
  expect(payloads).toHaveLength(0); fireEvent.click(create);
  const retry = await findButton("重试原次归档");
  const manual = screen.getByLabelText("手动输入或搜索归属 PN");
  fireEvent.change(manual, { target: { value: "DIFFERENT" } });
  expect((manual as HTMLInputElement).value).toBe("DDR4-2666P-R_1");
  fireEvent.click(retry); await waitFor(() => expect(payloads).toHaveLength(2));
  expect(payloads[0]).toEqual(payloads[1]); expect(payloads[0]).toMatchObject({ new_pn: "DDR4-2666P-R_1", expected_revision: 3 });
  await screen.findByText("目标已固定，后台归档中，请勿重新创建或改挂。");
  expect(mock.mock.calls.some(([path]) => String(path) === "/api/images")).toBe(false);
}, 15_000);
it("已有相近候选同一OCR原值不丢项，按目标ID确认而非把OCR新建", async () => {
  const known = ["A", "A", "B", "C", "D", "E", "F"].map((id) => ({ raw_pn: "6248R", pn_norm: "6248R", confidence: .9, match_type: "similar" as const, pn: { id, pn_display: `XEON.${id}`, pn_norm: `XEON.${id}`, brand: "Intel", category_major: "CPU" } }));
  const fresh = Array.from({ length: 10 }, (_, i) => ({ raw_pn: `NEW-${i}`, pn_norm: `NEW-${i}`, confidence: .7, match_type: "new" as const, pn: null }));
  item = { ...base, candidates: [...fresh, ...known] };
  let confirmed: Record<string, unknown> | undefined;
  api((path, init) => { if (path.endsWith("/confirm")) { confirmed = JSON.parse(String(init.body)); return json({ ...item, status: "assigning" }); } }); mount();
  const candidate = await findButton("XEON.B");
  expect(screen.getAllByText("已有资料")).toHaveLength(5);
  expect(queryButton(/XEON.F/)).toBeNull();
  expect(screen.getAllByText("待确认新 PN")).toHaveLength(10);
  expect(screen.getAllByText("待确认新 PN").every((tag) => tag.classList.contains("capture-candidate-new"))).toBe(true); expect(candidate.querySelector(".capture-candidate-existing")).toBeTruthy();
  fireEvent.click(candidate); fireEvent.click(getButton("确认归入 XEON.B"));
  await waitFor(() => expect(confirmed?.pn_id).toBe("B")); expect(confirmed?.new_pn).toBeUndefined();
});
it("手动改字使旧迟到lookup失效，不继续旧确认", async () => {
  let finish!: (response: Response) => void;
  api((path) => { if (path.includes("/lookup?raw=OLD")) return new Promise((resolve) => { finish = resolve; }); }); mount();
  const manual = await screen.findByLabelText("手动输入或搜索归属 PN");
  fireEvent.change(manual, { target: { value: "OLD" } }); fireEvent.click(getButton("按完整 PN 查找／准备新建"));
  await waitFor(() => expect(finish).toBeTypeOf("function"));
  fireEvent.change(manual, { target: { value: "NEW" } });
  await act(async () => finish(json({ id: "old", pn_display: "OLD" })));
  expect(queryButton("确认归入 OLD")).toBeNull();
  expect((getButton("先选择或查找 PN") as HTMLButtonElement).disabled).toBe(true);
});
it("别人认领时不能直接确认，可明确接管；服务器接收中不是已保存", async () => {
  item = { ...base, claimed_by: { id: "employee-A", username: "同事甲" } };
  api(); mount();
  await screen.findByText("同事甲 正在处理");
  expect(getButton("明确接管")).toBeTruthy();
  expect((getButton("先选择或查找 PN") as HTMLButtonElement).disabled).toBe(true);
});

it("409归属冲突后读取当前版本，清旧目标且不能直接重试旧新建", async () => {
  const payloads: unknown[] = [];
  api((path, init) => {
    if (path.endsWith("/confirm")) { payloads.push(JSON.parse(String(init.body))); item = { ...item, revision: 4 }; return json({ detail: "同事已修改，请重新核对" }, 409); }
  }); mount();
  fireEvent.click(await findButton("用此编号查找"));
  fireEvent.click(await findButton("明确新建 DDR4-2666P-R_1 并归档"));
  await screen.findByText(/状态已被其他操作更新/);
  expect(payloads).toHaveLength(1);
  expect(queryButton("重试原次归档")).toBeNull();
  expect((getButton("先选择或查找 PN") as HTMLButtonElement).disabled).toBe(true);
});
it("group_id传到服务器保留拍摄顺序，识别为空不会创建商品", async () => {
  item = { ...base, recognition_requested: true, recognition_status: "done" };
  const mock = api();
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={["/inbox?group_id=batch-A&item=shared"]}><InboxPage /></MemoryRouter></ConfigProvider>);
  await screen.findByText("未识别出可用 PN，请手动查找；不会自动新建商品。");
  expect(mock.mock.calls.some(([path]) => String(path).includes("group_id=batch-A"))).toBe(true);
  expect(mock.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
});
it("批量归档响应未知时保留原选择与目标，禁止筛选清空造成失去重试入口", async () => {
  const calls: InboxConfirm[] = [];
  api((path, init) => {
    if (path.startsWith("/api/pn/suggest?")) return json({ items: [{ id: "target", pn_display: "PN-TARGET", pn_norm: "PN-TARGET" }], query: "PN" });
    if (path.endsWith("/confirm")) { calls.push(JSON.parse(String(init.body))); return calls.length === 1 ? json({ detail: "网络结果未知" }, 503) : json({ ...item, status: "assigning" }); }
  });
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter><InboxPage /></MemoryRouter></ConfigProvider>);
  fireEvent.click(await screen.findByLabelText(`选择 ${item.filename}`));
  fireEvent.change(screen.getByLabelText("所选照片归属 PN"), { target: { value: "PN" } });
  fireEvent.click(await findOption("PN-TARGET"));
  fireEvent.click(getButton("确认这 1 张归到所选 PN"));
  const retry = await findButton("重试原次归档");
  await waitFor(() => expect((screen.getByLabelText("只看我上传") as HTMLInputElement).disabled).toBe(true));
  expect((screen.getByLabelText(`选择 ${item.filename}`) as HTMLInputElement).disabled).toBe(true);
  expect((getButton("清除选择") as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(retry); await waitFor(() => expect(calls).toHaveLength(2)); expect(calls[0]).toEqual(calls[1]);
}, 15_000);

it("照片已收妥但缩略图失败仍可明确重试后台处理，不重新上传或自动归档", async () => {
  item = { ...base, processing_stage: "thumbnail", task_status: "failed", error_code: "temporarily_unavailable", error_message: "缩略图未生成" };
  const mock = api((path) => { if (path.endsWith("/retry")) { item = { ...item, task_status: "queued", revision: 4 }; return json(item, 202); } }); mount();
  fireEvent.click(await findButton("重试后台处理"));
  await screen.findByText("已提交后台重试。");
  expect(mock.mock.calls.filter(([, init]) => init?.method === "POST").map(([path]) => path)).toEqual(["/api/inbox/shared/retry"]);
});
it("识别物品品类与候选一致性标记按服务端结果展示", async () => {
  const known = [
    { raw_pn: "HUC101812CS4204", pn_norm: "HUC101812CS4204", confidence: .9, match_type: "exact" as const, category_consistency: "consistent" as const, pn: { id: "disk", pn_display: "HUC101812CS4204", pn_norm: "HUC101812CS4204", brand: "HPE", category_major: "硬盘" } },
    { raw_pn: "P00643-003", pn_norm: "P00643-003", confidence: .8, match_type: "exact" as const, category_consistency: "mismatch" as const, pn: { id: "cpu", pn_display: "P00643-003", pn_norm: "P00643-003", brand: "HPE", category_major: "处理器" } },
    { raw_pn: "MIXED-100", pn_norm: "MIXED-100", confidence: .7, match_type: "exact" as const, category_consistency: "unknown" as const, pn: { id: "mixed", pn_display: "MIXED-100", pn_norm: "MIXED-100", brand: "", category_major: "服务器配件" } },
  ];
  item = { ...base, candidates: known, recognition_requested: true, recognition_status: "done", recognition_item_category: "硬盘", recognition_category_confidence: 0.86 };
  api(); mount();
  expect((await screen.findByText("硬盘", { selector: "strong" })).closest("p")?.textContent).toContain("识别物品：");
  expect(screen.getByText(/置信度 86%/)).toBeTruthy();
  expect(screen.getAllByText("品类一致")).toHaveLength(1);
  expect(screen.getAllByText("品类不符")).toHaveLength(1);
  expect(screen.getAllByText("品类未知")).toHaveLength(1);
  await screen.findByText("识别品类与该商品品类不符，请核对是否库内品类有误");
});
it("旧识别结果没有品类字段时不显示品类行与标记，候选仍可用", async () => {
  item = { ...base, recognition_requested: true, recognition_status: "done", candidates: [{ raw_pn: "OLD-1", pn_norm: "OLD-1", confidence: .9, match_type: "exact", pn: { id: "old", pn_display: "OLD-1", pn_norm: "OLD-1", brand: "", category_major: "" } }] };
  api(); mount();
  await findButton("OLD-1");
  expect(screen.queryByText(/识别物品/)).toBeNull();
  expect(screen.queryByText("品类一致")).toBeNull();
  expect(screen.queryByText("品类不符")).toBeNull();
  expect(screen.queryByText("品类未知")).toBeNull();
});
it("识别进行中缩短轮询间隔，完成后回到常规间隔", async () => {
  item = { ...base, processing_stage: "recognize", task_status: "queued", recognition_requested: true, recognition_status: "pending" };
  let reads = 0;
  api((path) => { if (path === "/api/inbox/shared") { reads += 1; if (reads >= 3) item = { ...base, recognition_requested: true, recognition_status: "done" }; } return undefined; });
  mount();
  await screen.findByText("上传人：同事甲");
  // 排队识别期间按 1 秒轮询：2.5 秒内应完成至少 3 次读取。
  await waitFor(() => expect(reads).toBeGreaterThanOrEqual(3), { timeout: 2500 });
  const settled = reads;
  // 识别完成后回到 4 秒间隔：1.2 秒观察窗内不再高频读取（容许一次边界跳动）。
  await new Promise((resolve) => setTimeout(resolve, 1200));
  expect(reads - settled).toBeLessThanOrEqual(1);
}, 10_000);
