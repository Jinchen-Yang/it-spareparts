// @vitest-environment jsdom
import { beforeEach, afterEach, it, expect, vi, describe } from "vitest";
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
function mount(entry = "/inbox?item=shared") { return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={[entry]}><InboxPage /></MemoryRouter></ConfigProvider>); }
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
describe("收件箱读取与抽屉轮询调度（fake timers）", () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });
  const flush = async (ms = 0) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
  const setVisibility = (value: DocumentVisibilityState) => {
    Object.defineProperty(document, "visibilityState", { value, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
  };
  const recognizingItem = () => ({ ...base, processing_stage: "recognize" as const, task_status: "queued" as const, recognition_requested: true, recognition_status: "pending" as const });

  it.each(["首次读取", "轮询刷新"])("共享待办%s失败明确提示读取阶段，点击重试立即读取并清除错误", async (stage) => {
    let reads = 0, fail = stage === "首次读取";
    const times: number[] = [];
    api((path) => { if (path.startsWith("/api/inbox?")) { reads += 1; times.push(Date.now()); if (fail) return json({ detail: "服务暂不可用" }, 503); } return undefined; });
    mount("/inbox");
    await flush(1);
    if (stage === "轮询刷新") {
      expect(screen.getByLabelText(`处理 ${item.filename}`)).toBeTruthy();
      fail = true;
      await flush(5000);
    }
    const alert = screen.getByText("读取共享待办失败：服务暂不可用").closest(".ant-alert");
    expect(alert?.classList.contains("ant-alert-error")).toBe(true);
    const retry = getButton("重试读取");
    expect(alert?.contains(retry)).toBe(true);
    expect(retry.style.minHeight).toBe("44px");
    const before = reads, now = Date.now();
    fail = false;
    fireEvent.click(retry);
    await flush(1);
    expect(reads).toBe(before + 1);
    expect(times.at(-1)).toBe(now);
    expect(screen.queryByText(/读取共享待办失败/)).toBeNull();
    expect(screen.getByLabelText(`处理 ${item.filename}`)).toBeTruthy();
  });

  it("抽屉首次读取失败明确提示读取阶段，可立即重试且恢复后清除", async () => {
    let reads = 0, fail = true;
    api((path) => { if (path === "/api/inbox/shared") { reads += 1; return fail ? json({ detail: "服务暂不可用" }, 503) : json(item); } return undefined; });
    mount();
    await flush();
    const alert = screen.getByText("读取照片状态失败：服务暂不可用").closest(".ant-alert");
    expect(alert?.classList.contains("ant-alert-error")).toBe(true);
    const retry = getButton("重试读取");
    expect(alert?.contains(retry)).toBe(true);
    expect(retry.style.minHeight).toBe("44px");
    const before = reads, now = Date.now();
    fail = false;
    fireEvent.click(retry);
    await flush();
    expect(reads).toBe(before + 1);
    expect(Date.now()).toBe(now);
    expect(screen.queryByText(/读取照片状态失败/)).toBeNull();
    expect(screen.getByText("上传人：同事甲")).toBeTruthy();
  });

  it("轮询 tick 遇在途读取让路，不抢断慢请求", async () => {
    item = recognizingItem();
    let reads = 0;
    api((path) => { if (path === "/api/inbox/shared") { reads += 1; return reads === 1 ? json(item) : new Promise<Response>(() => {}); } return undefined; });
    mount();
    await flush(0);
    // 首读成功进入识别中后，调度器立即补读一次；该读取一直挂起未返回。
    expect(reads).toBe(2);
    expect(screen.getByText("上传人：同事甲")).toBeTruthy();
    await flush(3000);
    // 1s/2s/3s 的 tick 全部让路在途读取：不 abort 也不重发（旧实现每次 tick 抢断重发，永远拿不到结果）。
    expect(reads).toBe(2);
  }, 10_000);

  it("读取出错指数退避 1s→2s→4s 封顶，成功后复位回 1s", async () => {
    item = recognizingItem();
    let reads = 0, fail = true; const times: number[] = [];
    // fake timers 同步接管 Date.now，直接按假时钟记录每次读取时刻。
    api((path) => { if (path === "/api/inbox/shared") { reads += 1; times.push(Date.now()); if (reads > 1 && fail) return json({ detail: "服务暂不可用" }, 503); return json(item); } return undefined; });
    mount();
    // t=0：首读成功进入识别中；识别态切换的立即补读即第 1 次失败 → 下次退避 2s。
    await flush(0);
    // t=2000 第 2 次失败 → 封顶 4s；走到 t=4000 仍不到期，不应有新读取。
    await flush(2000);
    await flush(2000);
    expect(reads).toBe(3);
    // t=6000 第 3 次失败仍封顶 4s。
    await flush(2000);
    fail = false;
    // t=10000 成功 → 复位回 1s 节奏（11000、12000）。
    await flush(4000);
    await flush(1000);
    await flush(1000);
    const deltas = times.map((value) => value - times[0]);
    expect(deltas).toEqual([0, 0, 2000, 6000, 10000, 11000, 12000]);
  }, 10_000);

  it("识别中退避期间可立即重试读取，错误提示位于抽屉顶部且恢复后清除", async () => {
    item = { ...recognizingItem(), thumb_url: "/synthetic-photo.jpg" };
    let reads = 0, fail = true;
    api((path) => { if (path === "/api/inbox/shared") { reads += 1; return reads > 1 && fail ? json({ detail: "读取暂不可用" }, 503) : json(item); } return undefined; });
    mount();
    await flush();
    expect(reads).toBe(2);
    const review = document.querySelector(".inbox-review")!;
    const alert = screen.getByText("读取照片状态失败：读取暂不可用").closest(".ant-alert");
    expect(review.firstElementChild).toBe(alert);
    const retry = getButton("重试读取");
    expect(retry.style.minHeight).toBe("44px");
    expect(alert?.contains(retry)).toBe(true);
    const now = Date.now();
    fail = false;
    fireEvent.click(retry);
    await flush();
    // 不推进 2s 退避时钟，用户点击便产生第 3 次读取。
    expect(Date.now()).toBe(now);
    expect(reads).toBe(3);
    expect(screen.queryByText(/读取照片状态失败/)).toBeNull();
    expect(screen.getByText("上传人：同事甲")).toBeTruthy();
  });

  it("页面隐藏暂停轮询，回到可见立即读一次并恢复", async () => {
    item = recognizingItem();
    let reads = 0;
    api((path) => { if (path === "/api/inbox/shared") { reads += 1; return json(item); } return undefined; });
    mount();
    await flush(0);
    expect(reads).toBe(2);
    act(() => { setVisibility("hidden"); });
    await flush(10_000);
    // 隐藏期间不排任何定时器。
    expect(reads).toBe(2);
    act(() => { setVisibility("visible"); });
    await flush(0);
    // 回到可见立即读一次。
    expect(reads).toBe(3);
    await flush(1000);
    // 并恢复识别中的 1s 节奏。
    expect(reads).toBe(4);
  }, 10_000);

  it("识别完成后回到 4s 常规间隔", async () => {
    item = recognizingItem();
    let reads = 0;
    api((path) => { if (path === "/api/inbox/shared") { reads += 1; if (reads >= 3) item = { ...base, recognition_requested: true, recognition_status: "done" }; return json(item); } return undefined; });
    mount();
    await flush(0);
    // 首读与识别态切换补读都在 t=0。
    expect(reads).toBe(2);
    await flush(1000);
    // t=1000 第 3 次读取返回识别完成 → 状态切换立即补读第 4 次，此后按 4s。
    expect(reads).toBe(4);
    expect(screen.getByText("未识别出可用 PN，请手动查找；不会自动新建商品。")).toBeTruthy();
    await flush(3999);
    expect(reads).toBe(4);
    await flush(1);
    expect(reads).toBe(5);
  }, 10_000);

  it("轮询读取失败单独提示且不遮 item.error_message，非识别错误也保持 4s，恢复后清除", async () => {
    item = { ...base, error_message: "后台处理失败：缩略图未生成" };
    let reads = 0, fail = false; const times: number[] = [];
    api((path) => { if (path === "/api/inbox/shared") { reads += 1; times.push(Date.now()); if (reads >= 2 && fail) return json({ detail: "读取暂不可用" }, 503); return json(item); } return undefined; });
    mount();
    await flush(0);
    const review = () => document.querySelector(".inbox-review")!;
    expect(review()).not.toBeNull();
    expect(review()!.textContent).toContain("后台处理失败：缩略图未生成");
    fail = true;
    // 非识别状态固定 4s 轮询，出错也不退避变长。
    await flush(4000);
    expect(reads).toBe(2);
    expect(screen.getByText(/读取照片状态失败：读取暂不可用/)).toBeTruthy();
    // 读取错误与 item.error_message 同时可见，互不遮挡。
    expect(review()!.textContent).toContain("后台处理失败：缩略图未生成");
    fail = false;
    await flush(4000);
    expect(screen.queryByText(/读取照片状态失败/)).toBeNull();
    expect(review()!.textContent).toContain("后台处理失败：缩略图未生成");
    // 恢复后仍按 4s 继续。
    await flush(4000);
    expect(reads).toBe(4);
  }, 10_000);

  it("mutate 409 冲突提示不被随后的轮询成功清除", async () => {
    api((path) => { if (path.endsWith("/claim")) { item = { ...item, revision: 4 }; return json({ detail: "同事已修改，请重新核对" }, 409); } return undefined; });
    mount();
    await flush(0);
    fireEvent.click(getButton("领取归类"));
    // mutate 失败后的重读与后续多轮轮询都成功，409 提示仍保留（读取成功只清读取错误）。
    await flush(0);
    expect(screen.getByText(/状态已被其他操作更新/)).toBeTruthy();
    await flush(4000);
    await flush(4000);
    expect(screen.getByText(/状态已被其他操作更新/)).toBeTruthy();
    expect(screen.queryByText(/读取照片状态失败/)).toBeNull();
  }, 10_000);

  it("mutate 409 与 item.error_message 各自独立成条，同时可见互不遮挡", async () => {
    item = { ...base, error_message: "后台处理失败：缩略图未生成" };
    api((path) => { if (path.endsWith("/claim")) { item = { ...item, revision: 4 }; return json({ detail: "同事已修改，请重新核对" }, 409); } return undefined; });
    mount();
    await flush(0);
    fireEvent.click(getButton("领取归类"));
    await flush(0);
    // 操作错误（409）与 item.error_message 在抽屉里是两条独立错误提示，同时可见。
    const review = () => document.querySelector(".inbox-review")!;
    const errorAlerts = () => [...review().querySelectorAll(".ant-alert-error")];
    expect(review().textContent).toContain("状态已被其他操作更新");
    expect(errorAlerts().filter((node) => node.textContent?.includes("后台处理失败：缩略图未生成"))).toHaveLength(1);
    expect(errorAlerts().filter((node) => node.textContent?.includes("状态已被其他操作更新"))).toHaveLength(1);
    await flush(4000);
    // 轮询成功不清任何一条。
    expect(review().textContent).toContain("状态已被其他操作更新");
    expect(review().textContent).toContain("后台处理失败：缩略图未生成");
  }, 10_000);

  it("轮询读取错误与操作 409 及后台错误三条同显，点击读取恢复只清读取错误", async () => {
    item = { ...base, error_message: "后台处理失败：缩略图未生成" };
    let fail = false, reads = 0;
    api((path) => {
      if (path.endsWith("/claim")) return json({ detail: "同事已修改，请重新核对" }, 409);
      if (path === "/api/inbox/shared") { reads += 1; return fail ? json({ detail: "读取暂不可用" }, 503) : json(item); }
      return undefined;
    });
    mount();
    await flush();
    fireEvent.click(getButton("领取归类"));
    await flush();
    fail = true;
    await flush(4000);
    const review = document.querySelector(".inbox-review")!;
    expect(review.querySelectorAll(".ant-alert-error")).toHaveLength(3);
    expect(screen.getByText(/状态已被其他操作更新/)).toBeTruthy();
    const before = reads, now = Date.now();
    fail = false;
    fireEvent.click(getButton("重试读取"));
    await flush();
    expect(reads).toBe(before + 1);
    expect(Date.now()).toBe(now);
    expect(screen.queryByText(/读取照片状态失败/)).toBeNull();
    expect(review.querySelectorAll(".ant-alert-error")).toHaveLength(2);
    expect(screen.getByText(/状态已被其他操作更新/)).toBeTruthy();
    expect(review.textContent).toContain("后台处理失败：缩略图未生成");
  });

  it("操作错误与 item.error_message 同文时去重为一条", async () => {
    item = { ...base, error_message: "后台处理失败：缩略图未生成" };
    api((path) => { if (path.endsWith("/claim")) { item = { ...item, revision: 4 }; return json({ detail: "后台处理失败：缩略图未生成" }, 503); } return undefined; });
    mount();
    await flush(0);
    fireEvent.click(getButton("领取归类"));
    await flush(0);
    // 非 409 的操作错误取 detail 原文，恰与 item.error_message 同文时抽屉内只渲染一条。
    const review = () => document.querySelector(".inbox-review")!;
    const errorAlerts = () => [...review().querySelectorAll(".ant-alert-error")];
    expect(errorAlerts().filter((node) => node.textContent?.includes("后台处理失败：缩略图未生成"))).toHaveLength(1);
  }, 10_000);

  it("识别中读取 9s 超时按读取失败退避，非识别读取保持默认 15s 超时", async () => {
    item = recognizingItem();
    let reads = 0;
    const hanging = (init: RequestInit) => new Promise<Response>((_, reject) => {
      init.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    });
    // 第 2 读（识别中补读）与第 4 读（识别完成补读）挂起等超时；第 3 读返回识别完成。
    api((path, init) => { if (path === "/api/inbox/shared") { reads += 1; if (reads === 2 || reads >= 4) return hanging(init); if (reads === 3) return json({ ...base, recognition_requested: true, recognition_status: "done" }); return json(item); } return undefined; });
    mount();
    await flush(0);
    // t=0：首读成功进入识别中，调度器补读第 2 次并挂起。
    expect(reads).toBe(2);
    // 9s 超时前不误判失败。
    await flush(8999);
    expect(screen.queryByText(/读取照片状态失败/)).toBeNull();
    // t=9000 识别中读取超时 → 按读取失败提示并退避（1s×2=2s 后重试）。
    await flush(1);
    expect(screen.getByText(/读取照片状态失败：请求超时/)).toBeTruthy();
    // t=11000 重试成功且返回识别完成 → 读取错误清除，立即补读第 4 次（默认 15s 超时）并挂起。
    await flush(2000);
    expect(reads).toBe(4);
    expect(screen.queryByText(/读取照片状态失败/)).toBeNull();
    // 第 4 读挂起：默认 15s 超时，t=20000（9s 处）不提前失败。
    await flush(9000);
    expect(screen.queryByText(/读取照片状态失败/)).toBeNull();
    await flush(5999);
    expect(screen.queryByText(/读取照片状态失败/)).toBeNull();
    // t=26000 达默认 15s 超时 → 按读取失败提示。
    await flush(1);
    expect(screen.getByText(/读取照片状态失败：请求超时/)).toBeTruthy();
    expect(reads).toBe(4);
  }, 10_000);
});
