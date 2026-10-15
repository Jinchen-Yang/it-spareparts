// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfigProvider } from "antd";
import PnAiPanel, { safeSourceUrl } from "../components/PnAiPanel";
import { onUnauthorized, setCsrfToken } from "../api/client";
import type { AgentRun, ResearchHistory, ResearchJob } from "../api/agents";
import type { CloudServiceStatus } from "../api/cloud-service";
import { useCloudService } from "../components/CloudServiceProvider";
import { json, product } from "./export-fixtures";

vi.mock("../components/CloudServiceProvider", () => ({ useCloudService: vi.fn() }));
const session = vi.hoisted(() => ({ userId: "staff-one" }));
vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: session.userId } }) }));
const cloudReady: CloudServiceStatus = { state: "ready", reason_code: null, message: "", paused_at: null, next_probe_at: null, last_probe_at: null, recovered_at: "2026-10-12T00:19:36Z" };
const job: ResearchJob = { id: "job-one", pn_id: product.id, capabilities: ["text"], status: "done", attempts: 1, manual_request_id: "manual-request-one", error: null, created_at: "2026-10-11T00:00:00Z", started_at: "2026-10-11T00:00:01Z", finished_at: "2026-10-11T00:00:02Z" };
const run: AgentRun = {
  id: "run-one", job_id: job.id, pn_id: product.id, attempt: 1, status: "done", threshold: 0.7, pn_revision: 1, cost_tokens: 123,
  steps: [{ node: "search", input: { pn: product.pn_display }, output: "<img src=x onerror=alert(1)>" }], models: { search: { provider: "stub", model: "offline" } }, error: null,
  created_at: job.created_at, finished_at: job.finished_at,
  result: { fields: [
    { field: "summary", value: "<img src=x onerror=alert(1)>", confidence: 0.7, eligible: false, source_urls: ["javascript:alert(1)", "https://official.example/source"] },
    { field: "brand", value: "模型品牌", confidence: 0.99, eligible: true, source_urls: ["https://official.example/brand"] },
    { field: "good_title", value: "补全后的好件标题", confidence: 0.9, eligible: true, source_urls: [] },
  ], applied_fields: ["good_title"], skipped_fields: ["summary", "brand"], images: [{ url: "https://remote.example/track.jpg", source_url: "https://official.example/source", confidence: 0.9, eligible: false, has_foreign_watermark: true }], image_results: [{ image_id: "candidate-one", status: "candidate", source_url: "https://official.example/source" }], missing_image: true },
};

it("缺少原研究记录的图片恢复失败仍明确可见，不显示永久补全中", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ latest_job: null, runs: [], threshold: 0.7, image_recoveries: [{ image_id: "old-image", status: "failed", attempts: 3, error_code: "evidence_missing", message: "无法核实原图片来源，请人工核查。", updated_at: "2026-10-12T00:00:00Z" }] })));
  view();
  await screen.findByText("恢复未完成");
  expect(screen.getByText("无法核实原图片来源，请人工核查。")).toBeTruthy();
  expect(screen.queryByText("补全中")).toBeNull();
  expect(screen.queryByText(/后台正在核对原图/)).toBeNull();
});

it("云等待沿原尝试显示等待原因而不是假装持续补全", async () => {
  vi.mocked(useCloudService).mockReturnValue({ ...cloudReady, state: "paused", reason_code: "debt", recovered_at: null });
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL) => String(path) === "/api/pn/pn-export" ? json(product) : json({ latest_job: { ...job, status: "queued", attempts: 1, error: "云图片服务欠费，已保留进度" }, runs: [{ ...run, status: "waiting_cloud", attempt: 1 }], threshold: 0.7, image_recoveries: [] })));
  view();
  await screen.findByText("第 1 次 · 等待云服务恢复", { exact: false });
  expect(screen.getByText("已完成的资料和图片进度已保留，云服务恢复后继续本次任务。")).toBeTruthy();
  expect(screen.queryByText("补全中")).toBeNull();
  expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(true);
});
const history: ResearchHistory = { latest_job: job, runs: [run], threshold: 0.8 };
beforeEach(() => {
  configure({ asyncUtilTimeout: 5_000 }); setCsrfToken("offline-csrf"); session.userId = "staff-one";
  vi.mocked(useCloudService).mockReturnValue(null);
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
});
afterEach(() => { cleanup(); setCsrfToken(null); onUnauthorized(null); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
function view(onPnChange = vi.fn()) { return { ...render(<ConfigProvider theme={{ token: { motion: false } }}><PnAiPanel pnId={product.id} onPnChange={onPnChange} /></ConfigProvider>), onPnChange }; }

it("云服务恢复后原尝试显示排队续跑，实际运行和完成只跟随任务记录", async () => {
  vi.mocked(useCloudService).mockReturnValue({ ...cloudReady, state: "paused", reason_code: "unavailable", recovered_at: null });
  let current: ResearchHistory = { ...history, latest_job: { ...job, status: "queued", finished_at: null }, runs: [{ ...run, status: "waiting_cloud", finished_at: null, result: {} }] };
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL) => path === "/api/pn/pn-export" ? json(product) : json(current)));
  const state = view();
  fireEvent.click(await screen.findByText(/第 1 次 · 等待云服务恢复/));
  await screen.findByRole("button", { name: "刷新本次记录" });

  vi.mocked(useCloudService).mockReturnValue(cloudReady);
  state.rerender(<ConfigProvider theme={{ token: { motion: false } }}><PnAiPanel pnId={product.id} onPnChange={state.onPnChange} /></ConfigProvider>);
  expect(screen.getByText(/第 1 次 · 排队续跑/)).toBeTruthy();
  expect(screen.getAllByText("排队续跑")).toHaveLength(2);
  expect(screen.getByText("云服务已恢复，等待继续原任务；已完成的资料和图片进度已保留。")).toBeTruthy();
  expect(screen.queryByText(/等待云服务恢复/)).toBeNull();
  expect(screen.queryByText("已完成")).toBeNull();
  expect(screen.queryByText("补全中")).toBeNull();
  expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(true);
  expect(state.onPnChange).not.toHaveBeenCalled();

  current = { ...current, latest_job: { ...job, status: "running", finished_at: null }, runs: [{ ...current.runs[0], status: "running" }] };
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await screen.findByText("补全中");
  expect(screen.getByText(/第 1 次 · 进行中/)).toBeTruthy();
  expect(screen.queryByText("已完成")).toBeNull();
  expect(screen.queryByText(/排队续跑/)).toBeNull();

  current = { ...current, latest_job: job, runs: [{ ...current.runs[0], status: "done", finished_at: run.finished_at }] };
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await screen.findByText(/第 1 次 · 已完成/);
  await waitFor(() => expect(state.onPnChange).toHaveBeenCalledWith(product));
  expect(screen.queryByText("补全中")).toBeNull();
}, 20_000);

it("云状态尚未读取时等待原尝试续跑，不推断暂停、恢复或完成", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ ...history, latest_job: { ...job, status: "queued" }, runs: [{ ...run, status: "waiting_cloud", finished_at: null, result: {} }] })));
  view();
  await screen.findByText(/第 1 次 · 等待续跑/);
  expect(screen.getByText("正在确认云服务状态，原任务进度已保留，等待续跑。")).toBeTruthy();
  expect(screen.queryByText(/等待云服务恢复/)).toBeNull();
  expect(screen.queryByText(/云服务已恢复/)).toBeNull();
  expect(screen.queryByText("已完成")).toBeNull();
});

it("云服务就绪时新排队任务仍显示等待处理，不假装是中断任务续跑", async () => {
  vi.mocked(useCloudService).mockReturnValue(cloudReady);
  vi.stubGlobal("fetch", vi.fn(async () => json({ ...history, latest_job: { ...job, status: "queued" }, runs: [] })));
  view();
  await screen.findByText("等待处理");
  expect(screen.queryByText(/排队续跑/)).toBeNull();
  expect(screen.queryByText(/等待云服务恢复/)).toBeNull();
  expect(screen.queryByText("已完成")).toBeNull();
});

it("按实际生效状态区分已写入、人工资料保留和待核对，不把阈值边界或高分直接算成功", async () => {
  const mock = vi.fn(async (path: RequestInfo | URL) => path === "/api/pn/pn-export" ? json(product) : path === "/api/agent-runs/run-one" ? json(run) : json(history));
  vi.stubGlobal("fetch", mock); const state = view();
  await screen.findByText(/可信度严格大于 80%/);
  fireEvent.click(screen.getByText(/第 1 次 · 已完成/));
  await screen.findByText("本次阈值：严格大于 70% · 用量：123 词元");
  expect(screen.getAllByText("待人工核对").length).toBeGreaterThan(0);
  expect(screen.getByText("保留现有资料")).toBeTruthy();
  expect(screen.getByText("已写入商品")).toBeTruthy();
  expect(screen.getByText("待核对候选图")).toBeTruthy();
  expect(screen.getAllByText("<img src=x onerror=alert(1)>").length).toBeGreaterThan(0);
  expect(document.querySelector("img")).toBeNull();
  expect(document.querySelector('a[href^="javascript:"]')).toBeNull();
  const source = screen.getAllByRole("link", { name: /official.example/ })[0];
  expect(source.getAttribute("rel")).toBe("noopener noreferrer");
  expect(source.getAttribute("referrerpolicy")).toBe("no-referrer");
  await waitFor(() => expect(state.onPnChange).toHaveBeenCalledWith(product));
  fireEvent.click(screen.getByRole("button", { name: "刷新本次记录" }));
  await waitFor(() => expect(mock.mock.calls.some(([path]) => path === "/api/agent-runs/run-one")).toBe(true));
}, 30_000);

it("仅点击才提交文字能力与稳定请求ID，携带CSRF且无force或自造阈值", async () => {
  const message = "同一人工请求已受理，已返回原任务";
  const mock = vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (String(path).endsWith("/refill")) return json({ job, created: false, message }, 202);
    if (path === "/api/pn/pn-export") return json(product);
    expect(init?.method).toBe("GET"); return json(history);
  });
  vi.stubGlobal("fetch", mock); view();
  await screen.findByText(/第 1 次 · 已完成/);
  fireEvent.click(screen.getByRole("button", { name: "补全文字资料" }));
  await screen.findByText(message);
  const call = mock.mock.calls.find(([path]) => String(path).endsWith("/refill"))!;
  expect(call[1]?.method).toBe("POST");
  expect(JSON.parse(String(call[1]?.body))).toEqual({ request_id: expect.stringMatching(/^[0-9a-f-]{36}$/), capabilities: ["text"], max_searches: 2 });
  expect(new Headers(call[1]?.headers).get("X-CSRF-Token")).toBe("offline-csrf");
}, 20_000);

it("失败任务使用原任务ID显式重试，不走24小时普通复用入口", async () => {
  const failed = { ...job, status: "failed" as const, attempts: 3, error: "图片未完成" };
  const mock = vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (String(path).endsWith("/retry-research")) return json({ job: { ...job, id: "job-retry", status: "queued", attempts: 0 }, created: true, message: "已创建失败重试任务" }, 202);
    if (path === "/api/pn/pn-export") return json(product);
    expect(init?.method).toBe("GET");
    return json({ ...history, latest_job: failed, runs: [{ ...run, status: "failed" }] });
  });
  vi.stubGlobal("fetch", mock); view();
  fireEvent.click(await screen.findByRole("button", { name: "重试文字补全" }));
  await screen.findByText("已创建失败重试任务");
  const call = mock.mock.calls.find(([path]) => String(path).endsWith("/retry-research"))!;
  expect(call[1]?.method).toBe("POST");
  expect(JSON.parse(String(call[1]?.body))).toEqual({ job_id: "job-one", request_id: expect.stringMatching(/^[0-9a-f-]{36}$/), capabilities: ["text"], max_searches: 2 });
  expect(new Headers(call[1]?.headers).get("X-CSRF-Token")).toBe("offline-csrf");
  expect(mock.mock.calls.some(([path]) => String(path).endsWith("/refill"))).toBe(false);
}, 20_000);

it("隐藏页面暂停轮询，完成后刷新商品资料，离开页面中断在途记录请求", async () => {
  let reads = 0;
  const mock = vi.fn(async (path: RequestInfo | URL) => {
    if (path === "/api/pn/pn-export") return json(product);
    return json(++reads === 1 ? { ...history, latest_job: { ...job, status: "queued" }, runs: [] } : history);
  });
  vi.stubGlobal("fetch", mock); const state = view(); await screen.findByText("等待处理");
  vi.useFakeTimers();
  vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  fireEvent(document, new Event("visibilitychange"));
  await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
  expect(reads).toBe(1);
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  fireEvent(document, new Event("visibilitychange"));
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  expect(reads).toBe(2); expect(state.onPnChange).toHaveBeenCalledWith(product);
  vi.useRealTimers();
  let signal: AbortSignal | undefined;
  vi.stubGlobal("fetch", vi.fn((_path, init?: RequestInit) => { signal = init?.signal as AbortSignal; return new Promise<Response>((_resolve, reject) => signal?.addEventListener("abort", () => reject(new DOMException("取消", "AbortError")))); }));
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  expect(signal).toBeDefined(); state.unmount(); expect(signal?.aborted).toBe(true);
}, 20_000);

it("未配置或401只显示实际错误，未读取阈值时不能发起请求或伪造完成", async () => {
  const expired = vi.fn(); onUnauthorized(expired);
  vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "请重新登录" }, 401)));
  view(); await screen.findByText("请重新登录");
  expect(expired).toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(true);
  expect(screen.queryByText("已完成")).toBeNull();
  expect(screen.queryByText(/严格大于 70%/)).toBeNull();
}, 20_000);

it("编辑期间暂缓的资料不会被记为已同步，下一次刷新重新读取最新PN", async () => {
  let productReads = 0;
  const mock = vi.fn(async (path: RequestInfo | URL) => {
    if (path === "/api/pn/pn-export") return json({ ...product, summary: `最新资料 ${++productReads}` });
    return json(history);
  });
  vi.stubGlobal("fetch", mock);
  const accept = vi.fn().mockReturnValueOnce(false).mockReturnValue(true);
  view(accept);
  await waitFor(() => expect(accept).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await waitFor(() => expect(accept).toHaveBeenCalledTimes(2));
  expect(accept.mock.calls[1][0].summary).toBe("最新资料 2");
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await waitFor(() => expect(mock.mock.calls.filter(([path]) => String(path).includes("/runs?")).length).toBe(3));
  expect(productReads).toBe(2);
}, 20_000);

it("来源地址拒绝脚本、文件、相对地址与带凭据URL", () => {
  for (const url of ["javascript:alert(1)", "data:text/html,hi", "file:///etc/passwd", "/local", "https://user:pass@example.com"]) expect(safeSourceUrl(url)).toBeNull();
  expect(safeSourceUrl("https://official.example/source")).toBe("https://official.example/source");
});


it("新建后不自动请求研究，旧自动任务暂停后可以人工补文字", async () => {
  const mock = vi.fn(async (_path: RequestInfo | URL, init?: RequestInit) => {
    expect(init?.method).toBe("GET");
    return json({ latest_job: { ...job, status: "paused", manual_request_id: null, error: "旧自动研究任务已暂停，请人工点击发起新请求" }, runs: [], threshold: 0.7 });
  });
  vi.stubGlobal("fetch", mock); view();
  await screen.findByText("旧自动研究任务已暂停，请人工点击发起新请求");
  expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false);
  expect(screen.getByRole("button", { name: "查找图片" }).hasAttribute("disabled")).toBe(false);
  expect(screen.queryByText(/新建 PN 会自动排队/)).toBeNull();
  expect(screen.queryByText("补全中")).toBeNull();
});

it("新人工请求排队时不沿用旧任务的云等待状态", async () => {
  vi.mocked(useCloudService).mockReturnValue(cloudReady);
  vi.stubGlobal("fetch", vi.fn(async () => json({ ...history, latest_job: { ...job, id: "new-manual-job", status: "queued" }, runs: [{ ...run, status: "waiting_cloud", finished_at: null, result: {} }] })));
  view();
  await screen.findByText("等待处理");
  expect(screen.queryByText("云服务已恢复，等待继续原任务；已完成的资料和图片进度已保留。")).toBeNull();
});

it("断线后重放同一人工请求内容，另选图片使用独立请求", async () => {
  const writes: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (String(path).endsWith("/refill")) {
      writes.push(JSON.parse(String(init?.body)));
      if (writes.length === 1) throw new TypeError("offline");
      return json({ job, created: false, message: "人工请求已处理" }, 202);
    }
    return json(path === "/api/pn/pn-export" ? product : history);
  }));
  view();
  fireEvent.click(await screen.findByRole("button", { name: "补全文字资料" }));
  await screen.findByText("连接失败，请检查网络后重试");
  fireEvent.click(screen.getByRole("button", { name: "补全文字资料" }));
  await screen.findByText("人工请求已处理");
  await waitFor(() => expect(screen.getByRole("button", { name: "查找图片" }).hasAttribute("disabled")).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "查找图片" }));
  await waitFor(() => expect(writes).toHaveLength(3));
  expect(writes[1]).toEqual(writes[0]);
  expect(writes[2]).toEqual({ request_id: expect.stringMatching(/^[0-9a-f-]{36}$/), capabilities: ["images"], max_searches: 2 });
  expect(writes[2].request_id).not.toBe(writes[0].request_id);
});

it("快速重复点击只提交一次，切换账号取消旧请求并使用新请求ID", async () => {
  const writes: { body: Record<string, unknown>; signal: AbortSignal }[] = [];
  let finish: ((response: Response) => void) | undefined;
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (String(path).endsWith("/refill")) {
      writes.push({ body: JSON.parse(String(init?.body)), signal: init?.signal as AbortSignal });
      return new Promise<Response>((resolve) => { finish = resolve; });
    }
    return json({ latest_job: null, runs: [], threshold: 0.7 });
  }));
  const state = view();
  const button = await screen.findByRole("button", { name: "补全文字资料" });
  await waitFor(() => expect(button.hasAttribute("disabled")).toBe(false));
  fireEvent.click(button); fireEvent.click(button);
  expect(writes).toHaveLength(1);
  const oldFinish = finish;
  session.userId = "staff-two";
  state.rerender(<ConfigProvider theme={{ token: { motion: false } }}><PnAiPanel pnId={product.id} onPnChange={state.onPnChange} /></ConfigProvider>);
  expect(writes[0].signal.aborted).toBe(true);
  await waitFor(() => expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "补全文字资料" }));
  expect(writes).toHaveLength(2);
  expect(writes[1].body.request_id).not.toBe(writes[0].body.request_id);
  await act(async () => { oldFinish!(json({ job, created: true, message: "旧账号请求" }, 202)); });
  expect(screen.queryByText("旧账号请求")).toBeNull();
  expect(state.onPnChange).not.toHaveBeenCalled();
  state.unmount();
});

it("切换PN后不重放前一PN网络失败的请求ID", async () => {
  const writes: { path: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (String(path).endsWith("/refill")) {
      writes.push({ path: String(path), body: JSON.parse(String(init?.body)) });
      throw new TypeError("offline");
    }
    return json({ latest_job: null, runs: [], threshold: 0.7 });
  }));
  const state = view();
  await waitFor(() => expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "补全文字资料" }));
  await screen.findByText("连接失败，请检查网络后重试");
  state.rerender(<ConfigProvider theme={{ token: { motion: false } }}><PnAiPanel pnId="pn-other" onPnChange={state.onPnChange} /></ConfigProvider>);
  await waitFor(() => expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "补全文字资料" }));
  await screen.findByText("连接失败，请检查网络后重试");
  expect(writes[0].path).toBe("/api/pn/pn-export/refill");
  expect(writes[1].path).toBe("/api/pn/pn-other/refill");
  expect(writes[1].body.request_id).not.toBe(writes[0].body.request_id);
});

it("图片云暂停只禁用找图，不阻止人工文字请求或误报云等待", async () => {
  vi.mocked(useCloudService).mockReturnValue({ ...cloudReady, state: "paused", reason_code: "unavailable" });
  const writes: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (String(path).endsWith("/refill")) {
      writes.push(JSON.parse(String(init?.body)));
      return json({ job: { ...job, status: "queued" }, created: true, message: "文字请求已排队" }, 202);
    }
    return json({ latest_job: writes.length ? { ...job, status: "queued" } : null, runs: [], threshold: 0.7 });
  }));
  view();
  await waitFor(() => expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false));
  expect(screen.getByRole("button", { name: "查找图片" }).hasAttribute("disabled")).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "补全文字资料" }));
  await screen.findByText("文字请求已排队");
  expect(writes[0].capabilities).toEqual(["text"]);
  expect(screen.getByText("等待处理")).toBeTruthy();
  expect(screen.queryByText("等待云服务恢复")).toBeNull();
});

it("另一员工先重试后的409刷新历史，再次点击不再重放旧失败任务", async () => {
  const writes: { path: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "POST") {
      writes.push({ path: String(path), body: JSON.parse(String(init.body)) });
      if (String(path).endsWith("/retry-research")) return json({ detail: "原任务已有人工重试记录，请打开该记录或重新选择研究能力" }, 409);
      return json({ job: { ...job, id: "new-click-job", status: "queued" }, created: true, message: "新人工请求已排队" }, 202);
    }
    return json({ latest_job: writes.length ? { ...job, id: "other-staff-finished-job" } : { ...job, status: "failed" }, runs: [], threshold: 0.7 });
  }));
  view();
  await waitFor(() => expect(screen.getByRole("button", { name: "重试文字补全" }).hasAttribute("disabled")).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "重试文字补全" }));
  await screen.findByText("原任务已有人工重试记录，请打开该记录或重新选择研究能力");
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false));
  expect(writes).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "补全文字资料" }));
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(writes[1].path).toBe("/api/pn/pn-export/refill");
  expect(writes[1].body.job_id).toBeUndefined();
  expect(writes[1].body.request_id).not.toBe(writes[0].body.request_id);
});


it("合法已取消历史任务显示已取消，不冒充暂停且可人工重新发起", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ latest_job: { ...job, status: "cancelled", manual_request_id: null }, runs: [], threshold: 0.7 })));
  view();
  await waitFor(() => expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false));
  expect(screen.queryByText("已取消")).not.toBeNull();
  expect(screen.queryByText("待人工触发")).toBeNull();
  expect(screen.queryByText("补全中")).toBeNull();
});

it("文字与图片各自按活动任务禁用，最新历史完成也不解锁仍活动的文字", async () => {
  const textJob = { ...job, id: "active-text", status: "running", finished_at: null };
  const mock = vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "POST") return json({ job: { ...job, id: "active-images", capabilities: ["images"], status: "queued" }, created: true, message: "图片请求已排队" }, 202);
    return json({ latest_job: job, active_jobs: [textJob], runs: [], threshold: 0.7 });
  });
  vi.stubGlobal("fetch", mock); view();
  await waitFor(() => expect(screen.getByRole("button", { name: "查找图片" }).hasAttribute("disabled")).toBe(false));
  expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "查找图片" }));
  await screen.findByText("图片请求已排队");
  const call = mock.mock.calls.find(([, init]) => init?.method === "POST")!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ request_id: expect.any(String), capabilities: ["images"], max_searches: 2 });
});

it("同一PN两种能力均有活动请求时两按钮都禁用", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ latest_job: job, active_jobs: [{ ...job, id: "active-text", status: "running" }, { ...job, id: "active-images", capabilities: ["images"], status: "queued" }], runs: [], threshold: 0.7 })));
  view();
  await screen.findByText("文字 · 补全中");
  expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(true);
  expect(screen.getByRole("button", { name: "查找图片" }).hasAttribute("disabled")).toBe(true);
});

it("旧响应缺少活动任务列表时仍保守禁用两个入口", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ latest_job: { ...job, status: "running" }, runs: [], threshold: 0.7 })));
  view(); await screen.findByText("补全中");
  expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(true);
  expect(screen.getByRole("button", { name: "查找图片" }).hasAttribute("disabled")).toBe(true);
});

it.each([["text"], ["text", "images"]])("失败历史能力%s不冒充另一能力重试或共用双能力retry_of", async (...capabilities) => {
  const writes: { path: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "POST") {
      writes.push({ path: String(path), body: JSON.parse(String(init.body)) });
      return json({ job, created: true, message: "新图片请求已排队" }, 202);
    }
    return json({ latest_job: { ...job, capabilities, status: "failed" }, active_jobs: [], runs: [], threshold: 0.7 });
  }));
  view();
  fireEvent.click(await screen.findByRole("button", { name: "查找图片" }));
  await screen.findByText("新图片请求已排队");
  expect(writes).toHaveLength(1);
  expect(writes[0].path).toBe("/api/pn/pn-export/refill");
  expect(writes[0].body.capabilities).toEqual(["images"]);
  expect(writes[0].body.job_id).toBeUndefined();
});

it("两种能力的在途点击分别幂等且离开时都取消", async () => {
  const writes: { body: Record<string, unknown>; signal: AbortSignal }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (_path: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "POST") {
      writes.push({ body: JSON.parse(String(init.body)), signal: init.signal as AbortSignal });
      return new Promise<Response>(() => {});
    }
    return json({ latest_job: null, active_jobs: [], runs: [], threshold: 0.7 });
  }));
  const state = view();
  await waitFor(() => expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false));
  const imageButton = screen.getByRole("button", { name: "查找图片" });
  fireEvent.click(screen.getByRole("button", { name: "补全文字资料" }));
  fireEvent.click(imageButton);
  fireEvent.click(imageButton);
  expect(writes).toHaveLength(2);
  expect(writes.map(({ body }) => body.capabilities)).toEqual([["text"], ["images"]]);
  expect(writes[0].body.request_id).not.toBe(writes[1].body.request_id);
  state.unmount();
  expect(writes.every(({ signal }) => signal.aborted)).toBe(true);
});

it("两条新图片尝试挤掉旧文字运行后，轮询仍准确回读结束的文字并刷新商品", async () => {
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const textJob: ResearchJob = { ...job, id: "old-text-job", status: "running", finished_at: null };
  const imageJob: ResearchJob = { ...job, id: "new-image-job", capabilities: ["images"], status: "running", attempts: 3, finished_at: null };
  const textRun: AgentRun = { ...run, id: "old-text-run", job_id: textJob.id, status: "running", result: {}, finished_at: null };
  const imageRuns: AgentRun[] = [
    { ...run, id: "image-attempt-3", job_id: imageJob.id, attempt: 3, status: "running", result: {}, finished_at: null },
    { ...run, id: "image-attempt-2", job_id: imageJob.id, attempt: 2, status: "failed", result: {} },
  ];
  let historyReads = 0, textFinished = false;
  const detailReads: string[] = [];
  const mock = vi.fn(async (path: RequestInfo | URL) => {
    const url = String(path);
    if (url === "/api/pn/pn-export") return json({ ...product, summary: textFinished ? "完成后的文字" : "原商品文字" });
    if (url === "/api/agent-runs/old-text-run") {
      detailReads.push(url);
      return json({ ...textRun, status: "done", finished_at: run.finished_at, result: { applied_fields: ["summary"] } });
    }
    historyReads += 1;
    return json({ latest_job: imageJob, active_jobs: textFinished ? [imageJob] : [textJob, imageJob], runs: historyReads === 1 ? [...imageRuns, textRun] : imageRuns, threshold: 0.7 });
  });
  vi.stubGlobal("fetch", mock);
  vi.useFakeTimers();
  let state!: ReturnType<typeof view>;
  await act(async () => { state = view(); });
  expect(screen.getByText(/第 1 次 · 进行中/)).toBeTruthy();
  expect(state.onPnChange).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  expect(historyReads).toBe(2);
  const previousProductReads = state.onPnChange.mock.calls.length;
  textFinished = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  expect(historyReads).toBe(3);
  expect(detailReads).toEqual(["/api/agent-runs/old-text-run"]);
  expect(state.onPnChange.mock.calls.length).toBeGreaterThan(previousProductReads);
  expect(state.onPnChange).toHaveBeenLastCalledWith(expect.objectContaining({ summary: "完成后的文字" }));
  expect(screen.queryByText(/第 1 次 · 进行中/)).toBeNull();
  expect(screen.getByText(/第 1 次 · 已完成/)).toBeTruthy();
  expect(mock.mock.calls.filter(([path]) => String(path).endsWith("/runs?limit=2"))).toHaveLength(2);
});

it("活动文字没有捕获到运行记录也刷新商品，编辑暂缓后仍可再次同步", async () => {
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const textJob: ResearchJob = { ...job, id: "unseen-text-job", status: "running", finished_at: null };
  const imageJob: ResearchJob = { ...job, id: "image-job", capabilities: ["images"], status: "running", finished_at: null };
  const imageRun: AgentRun = { ...run, job_id: imageJob.id, status: "running", result: {}, finished_at: null };
  let textFinished = false;
  const mock = vi.fn(async (path: RequestInfo | URL) => String(path) === "/api/pn/pn-export"
    ? json({ ...product, summary: "新文字资料" })
    : json({ latest_job: imageJob, active_jobs: textFinished ? [imageJob] : [textJob, imageJob], runs: [imageRun], threshold: 0.7 }));
  vi.stubGlobal("fetch", mock);
  const accept = vi.fn().mockReturnValueOnce(false).mockReturnValue(true);
  vi.useFakeTimers();
  await act(async () => { view(accept); });
  expect(screen.getByText("文字 · 补全中")).toBeTruthy();
  expect(accept).not.toHaveBeenCalled();
  textFinished = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  expect(accept).toHaveBeenCalledTimes(1);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "刷新记录" })); });
  expect(accept).toHaveBeenCalledTimes(2);
  expect(accept).toHaveBeenLastCalledWith(expect.objectContaining({ summary: "新文字资料" }));
  expect(mock.mock.calls.some(([path]) => String(path).includes("/api/agent-runs/"))).toBe(false);
  expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false);
});

it("消失任务的精确运行回读失败时保留原状态，手动刷新再读取真实失败结果", async () => {
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const textJob: ResearchJob = { ...job, id: "text-job", status: "running", finished_at: null };
  const imageJob: ResearchJob = { ...job, id: "image-job", capabilities: ["images"], status: "running", attempts: 3, finished_at: null };
  const textRun: AgentRun = { ...run, id: "text-run", job_id: textJob.id, status: "waiting_cloud", result: {}, finished_at: null };
  const imageRuns: AgentRun[] = [3, 2].map((attempt) => ({ ...run, id: `image-run-${attempt}`, job_id: imageJob.id, attempt, status: "running", result: {}, finished_at: null }));
  let textFinished = false, failDetail = true;
  const detailReads: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL) => {
    const url = String(path);
    if (url === "/api/pn/pn-export") return json(product);
    if (url === "/api/agent-runs/text-run") {
      detailReads.push(url);
      return failDetail ? json({ detail: "读取旧文字记录失败" }, 503) : json({ ...textRun, status: "failed", finished_at: run.finished_at, error: "文字任务未完成" });
    }
    return json({ latest_job: imageJob, active_jobs: textFinished ? [imageJob] : [textJob, imageJob], runs: textFinished ? imageRuns : [...imageRuns, textRun], threshold: 0.7 });
  }));
  vi.useFakeTimers();
  await act(async () => { view(); });
  expect(screen.getByText(/第 1 次 · 等待续跑/)).toBeTruthy();
  textFinished = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  expect(screen.getByText("读取旧文字记录失败")).toBeTruthy();
  expect(screen.getByText(/第 1 次 · 等待续跑/)).toBeTruthy();
  expect(screen.queryByText(/第 1 次 · 已完成/)).toBeNull();
  failDetail = false;
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "刷新记录" })); });
  expect(detailReads).toHaveLength(2);
  expect(screen.getByText(/第 1 次 · 本次未完成/)).toBeTruthy();
  expect(screen.queryByText(/第 1 次 · 等待续跑/)).toBeNull();
});

it("活动列表回到已同步签名时，编辑暂缓的商品回读仍独立继续", async () => {
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const imageJob: ResearchJob = { ...job, id: "image-job", capabilities: ["images"], status: "running", finished_at: null };
  const textJob: ResearchJob = { ...job, id: "unseen-text-job", status: "queued", finished_at: null };
  const imageRun: AgentRun = { ...run, id: "image-run", job_id: imageJob.id, status: "running", result: {}, finished_at: null };
  const oldRun: AgentRun = { ...run, id: "history-done-run", job_id: "history-done-job", result: {} };
  let phase: "initial" | "queued" | "finished" = "initial", historyReads = 0;
  const mock = vi.fn(async (path: RequestInfo | URL) => {
    if (String(path) === "/api/pn/pn-export") return json({ ...product, summary: phase === "finished" ? "结束后最新文字" : "已有文字" });
    historyReads += 1;
    return json({ latest_job: imageJob, active_jobs: phase === "queued" ? [textJob, imageJob] : [imageJob], runs: [imageRun, oldRun], threshold: 0.7 });
  });
  vi.stubGlobal("fetch", mock);
  const accept = vi.fn().mockReturnValueOnce(true).mockReturnValueOnce(false).mockReturnValueOnce(false).mockReturnValue(true);
  vi.useFakeTimers();
  await act(async () => { view(accept); });
  expect(historyReads).toBe(1);
  expect(accept).toHaveBeenCalledTimes(1);
  phase = "queued";
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  expect(historyReads).toBe(2);
  expect(accept).toHaveBeenCalledTimes(2);
  phase = "finished";
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  expect(historyReads).toBe(3);
  expect(accept).toHaveBeenCalledTimes(3);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "刷新记录" })); });
  expect(accept).toHaveBeenCalledTimes(4);
  expect(accept).toHaveBeenLastCalledWith(expect.objectContaining({ summary: "结束后最新文字" }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "刷新记录" })); });
  expect(accept).toHaveBeenCalledTimes(4);
  expect(mock.mock.calls.some(([path]) => String(path).includes("/api/agent-runs/"))).toBe(false);
});

it("同次历史读取的旧running记录与空活动列表不一致时精确回读，不残留补全中标签", async () => {
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const textJob: ResearchJob = { ...job, status: "running", finished_at: null };
  const textRun: AgentRun = { ...run, status: "running", finished_at: null, result: {} };
  let historyReads = 0;
  const detailReads: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: RequestInfo | URL) => {
    const url = String(path);
    if (url === "/api/pn/pn-export") return json(product);
    if (url === "/api/agent-runs/run-one") {
      detailReads.push(url);
      return json({ ...textRun, status: "done", finished_at: run.finished_at, result: { applied_fields: ["summary"] } });
    }
    historyReads += 1;
    return json({ latest_job: textJob, active_jobs: historyReads === 1 ? [textJob] : [], runs: [textRun], threshold: 0.7 });
  }));
  vi.useFakeTimers();
  await act(async () => { view(); });
  expect(screen.getByText("文字 · 补全中")).toBeTruthy();
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
  expect(historyReads).toBe(2);
  expect(detailReads).toEqual(["/api/agent-runs/run-one"]);
  expect(screen.getByText(/第 1 次 · 已完成/)).toBeTruthy();
  expect(screen.queryByText(/第 1 次 · 进行中/)).toBeNull();
  expect(screen.queryByText("文字 · 补全中")).toBeNull();
  expect(screen.getByRole("button", { name: "补全文字资料" }).hasAttribute("disabled")).toBe(false);
});
