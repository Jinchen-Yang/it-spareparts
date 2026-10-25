// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import AliasMergePage from "../pages/AliasMergePage";
import { onUnauthorized, setCsrfToken } from "../api/client";
import type { AliasMerge, MergePreview } from "../api/aliases";
import { json, product } from "./export-fixtures";

const source = { ...product, id: "source-pn", pn_display: "SOURCE-PN", skus: product.skus.map((sku) => ({ ...sku, pn_id: "source-pn", qty_on_hand: sku.grade === "good" ? 2 : 1 })) };
const target = { ...product, id: "target-pn", pn_display: "MASTER-PN", skus: product.skus.map((sku) => ({ ...sku, pn_id: "target-pn", qty_on_hand: sku.grade === "good" ? 3 : 4 })) };
const preview: MergePreview = {
  source: { pn_id: source.id, pn: source.pn_display, brand: "来源品牌", summary: "来源说明", gallery_revision: 1, updated_at: source.updated_at, skus: source.skus, images: [] },
  target: { pn_id: target.id, pn: target.pn_display, brand: "主品牌", summary: "主商品说明", gallery_revision: 2, updated_at: target.updated_at, skus: target.skus, images: [] },
  quantities: { good: 5, bad: 5 }, version_token: "a".repeat(64), images: [
    { source_image_id: "image-new", target_image_id: null, filename: "SOURCE-PN_1.jpg", action: "copy", result_status: "gallery", is_defect: false },
    { source_image_id: "image-dup", target_image_id: "target-dup", filename: "SOURCE-PN_2.jpg", action: "deduplicate", result_status: "gallery", is_defect: true },
    { source_image_id: "image-deleted", target_image_id: "target-deleted", filename: "SOURCE-PN_3.jpg", action: "keep_deleted", result_status: "deleted", is_defect: false },
  ],
};
const job: AliasMerge = { id: "job-one", source_pn_id: source.id, target_pn_id: target.id, source_pn: source.pn_display, target_pn: target.pn_display, status: "queued", copied: 0, total: 1, attempts: 0, error_code: null, created_at: "2026-10-11T00:00:00Z", applied_at: null };
const emptyHistory = { items: [], total: 0, page: 1, page_size: 20 };
beforeEach(() => {
  configure({ asyncUtilTimeout: 5_000 }); setCsrfToken("offline-csrf");
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
});
afterEach(() => { cleanup(); setCsrfToken(null); onUnauthorized(null); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
function Location() { const location = useLocation(); const navigate = useNavigate(); return <><output data-testid="location">{location.pathname}{location.search}</output><button onClick={() => navigate("/aliases?source=other-source")}>测试切换来源</button></>; }
function view(path = "/aliases?source=source-pn") {
  return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={[path]}><Location /><Routes><Route path="/aliases" element={<AliasMergePage />} /><Route path="/pn/:id" element={<h1>主 PN 详情</h1>} /></Routes></MemoryRouter></ConfigProvider>);
}
function usual(path: string): Response {
  if (path === "/api/pn/source-pn") return json(source);
  if (path.startsWith("/api/pn/suggest?")) return json({ items: [source, target], query: "MASTER" });
  if (path === "/api/alias-merges/preview") return json({ ...preview, internal_sn: "SN-NEVER-RENDER" });
  if (path === "/api/alias-merges/job-one") return json(job);
  return json(emptyHistory);
}
async function readyPreview() {
  await screen.findByRole("heading", { name: "SOURCE-PN" });
  fireEvent.change(screen.getByRole("combobox", { name: "搜索主 PN" }), { target: { value: "MASTER" } });
  await screen.findByRole("option", { name: /MASTER-PN/ });
  expect(screen.getByRole("option", { name: /SOURCE-PN/ }).getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(screen.getByRole("option", { name: /MASTER-PN/ }));
  fireEvent.click(screen.getByRole("button", { name: "预览合并" }));
  await screen.findByText("确认合并内容");
}
function accept() { fireEvent.click(screen.getByRole("checkbox", { name: /我已核对主 PN/ })); }

it("选择真实主PN，明确核对数量/资料/去重和瑕疵后才提交快照，完成后跳主PN", async () => {
  let finish = false;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path === "/api/alias-merges" && init?.method === "POST") return json(job, 202);
    if (path === "/api/alias-merges/job-one" && finish) return json({ ...job, status: "applied", copied: 1 });
    return usual(path);
  });
  vi.stubGlobal("fetch", mock); view(); await readyPreview();
  expect(screen.getAllByText("5 件")).toHaveLength(2);
  expect(screen.getByText("商品资料保留主 PN 的当前内容")).toBeTruthy();
  expect(screen.getByText("已有同图，合并为一份")).toBeTruthy();
  expect(screen.getByText("瑕疵图")).toBeTruthy();
  expect(screen.getByText("保持主 PN 删除状态")).toBeTruthy();
  expect(screen.queryByText("SN-NEVER-RENDER")).toBeNull();
  expect(screen.getByRole("button", { name: "确认合并到 MASTER-PN" }).hasAttribute("disabled")).toBe(true);
  accept(); fireEvent.click(screen.getByRole("button", { name: "确认合并到 MASTER-PN" }));
  await screen.findByText("等待处理");
  const [, options] = mock.mock.calls.find(([path, init]) => path === "/api/alias-merges" && init?.method === "POST")!;
  expect(JSON.parse(String(options?.body))).toEqual({ source_pn_id: source.id, target_pn_id: target.id, version_token: preview.version_token, idempotency_key: expect.stringMatching(/^[0-9a-f-]{36}$/) });
  expect(new Headers(options?.headers).get("X-CSRF-Token")).toBe("offline-csrf");
  finish = true; fireEvent.click(screen.getByRole("button", { name: "刷新任务" }));
  await screen.findByRole("heading", { name: "主 PN 详情" });
  expect(screen.getByTestId("location").textContent).toBe("/pn/target-pn");
}, 30_000);

it("确认响应丢失后沿同一幂等键重试，不产生第二份合并", async () => {
  const keys: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input) === "/api/alias-merges" && init?.method === "POST") {
      keys.push(JSON.parse(String(init.body)).idempotency_key);
      if (keys.length === 1) throw new TypeError("offline");
      return json(job, 202);
    }
    return usual(String(input));
  }));
  view(); await readyPreview(); accept(); fireEvent.click(screen.getByRole("button", { name: "确认合并到 MASTER-PN" }));
  await screen.findByText(/上次请求结果尚未确认/);
  expect(screen.getByRole("button", { name: "重新读取预览" }).hasAttribute("disabled")).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "重试同一次确认" }));
  await screen.findByText("等待处理");
  expect(keys).toHaveLength(2); expect(keys[1]).toBe(keys[0]);
}, 30_000);

it("409丢弃旧预览并要求再次确认，预留冲突能进入已有任务", async () => {
  let previews = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input) === "/api/alias-merges/preview") return json({ ...preview, version_token: (++previews === 1 ? "a" : "b").repeat(64) });
    if (String(input) === "/api/alias-merges" && init?.method === "POST") return json({ detail: { message: "PN 已被另一个合并任务预留", merge_id: job.id } }, 409);
    return usual(String(input));
  }));
  view(); await readyPreview(); accept(); fireEvent.click(screen.getByRole("button", { name: "确认合并到 MASTER-PN" }));
  await screen.findByText("PN 已被另一个合并任务预留");
  expect(screen.queryByText("确认合并内容")).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "预览合并" }));
  await screen.findByText("确认合并内容");
  expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
  accept(); fireEvent.click(screen.getByRole("button", { name: "确认合并到 MASTER-PN" }));
  fireEvent.click(await screen.findByRole("button", { name: "查看占用中的合并任务" }));
  await screen.findByText("等待处理");
}, 30_000);

it("失败任务可继续或取消，处理中禁用再次操作并保留已复制数量", async () => {
  let status: AliasMerge["status"] = "failed";
  let resolveRetry: ((value: Response) => void) | undefined;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.endsWith("/retry")) return new Promise<Response>((resolve) => { resolveRetry = resolve; });
    if (path.endsWith("/cancel")) { status = "cancelled"; return json({ ...job, status, copied: 1, total: 2 }); }
    if (path === "/api/alias-merges/job-one") return json({ ...job, status, copied: 1, total: 2, error_code: "cloud_copy_or_publish_failed" });
    return usual(path);
  }));
  view("/aliases?job=job-one"); await screen.findByText("合并未完成");
  expect(screen.getByText("已复制 1 / 2 张图片")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "继续合并" }));
  expect(screen.getByRole("button", { name: "取消合并并解除预留" }).hasAttribute("disabled")).toBe(true);
  await act(async () => { status = "queued"; resolveRetry!(json({ ...job, status, copied: 1, total: 2 })); });
  await screen.findByText("等待处理");
  fireEvent.click(screen.getByRole("button", { name: "取消合并并解除预留" }));
  await screen.findByText("合并已取消，数量未合并，两边 PN 可以继续编辑。");
  expect(screen.queryByRole("button", { name: "继续合并" })).toBeNull();
}, 30_000);

it("隐藏页面暂停任务轮询，卸载中断请求并忽略迟到完成", async () => {
  let reads = 0;
  let delayed: ((value: Response) => void) | undefined;
  let signal: AbortSignal | null | undefined;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input) === "/api/alias-merges/job-one") {
      reads += 1; if (reads > 1) { signal = init?.signal; return new Promise<Response>((resolve) => { delayed = resolve; }); }
      return json(job);
    }
    return usual(String(input));
  }));
  const state = view("/aliases?job=job-one"); await screen.findByText("等待处理");
  vi.useFakeTimers(); vi.spyOn(document, "hidden", "get").mockReturnValue(true); fireEvent(document, new Event("visibilitychange"));
  await act(async () => { await vi.advanceTimersByTimeAsync(20_000); }); expect(reads).toBe(1);
  vi.spyOn(document, "hidden", "get").mockReturnValue(false); fireEvent(document, new Event("visibilitychange"));
  await act(async () => { await vi.advanceTimersByTimeAsync(5_000); }); expect(reads).toBe(2);
  state.unmount(); expect(signal?.aborted).toBe(true);
  await act(async () => { delayed!(json({ ...job, status: "applied" })); });
  expect(screen.queryByRole("heading", { name: "主 PN 详情" })).toBeNull();
}, 30_000);

it("401清除预览与选中的PN，不保留可再次提交的旧快照", async () => {
  const expired = vi.fn(); onUnauthorized(expired);
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => String(input) === "/api/alias-merges" && init?.method === "POST" ? json({ detail: "请重新登录" }, 401) : usual(String(input))));
  view(); await readyPreview(); accept(); fireEvent.click(screen.getByRole("button", { name: "确认合并到 MASTER-PN" }));
  await screen.findByText("请重新登录"); expect(expired).toHaveBeenCalled();
  expect(screen.queryByText("确认合并内容")).toBeNull();
  expect(screen.queryByRole("heading", { name: "SOURCE-PN" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "MASTER-PN" })).toBeNull();
}, 30_000);

it("路由切换来源PN会清除旧快照和人工确认，不能提交上一组PN", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => String(input) === "/api/pn/other-source" ? json({ ...source, id: "other-source", pn_display: "OTHER-SOURCE" }) : usual(String(input))));
  view(); await readyPreview(); accept();
  fireEvent.click(screen.getByRole("button", { name: "测试切换来源" }));
  await screen.findByRole("heading", { name: "OTHER-SOURCE" });
  expect(screen.queryByText("确认合并内容")).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "确认合并到 MASTER-PN" })).toBeNull();
}, 30_000);

it("重新选择立即使预览与人工确认失效，输入匹配PN也必须点选后重新预览", async () => {
  const mock = vi.fn(async (input: RequestInfo | URL) => usual(String(input)));
  vi.stubGlobal("fetch", mock); view(); await readyPreview(); accept();
  fireEvent.click(screen.getByRole("button", { name: "重新选择主 PN" }));
  expect(screen.queryByText("确认合并内容")).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  const input = screen.getByRole("combobox", { name: "搜索主 PN" });
  fireEvent.change(input, { target: { value: "MASTER-PN" } });
  fireEvent.keyDown(input, { key: "Enter" });
  await screen.findByRole("option", { name: /MASTER-PN/ });
  expect(screen.getByRole("button", { name: "预览合并" }).hasAttribute("disabled")).toBe(true);
  expect(mock.mock.calls.filter(([url]) => String(url) === "/api/alias-merges/preview")).toHaveLength(1);
  fireEvent.keyDown(input, { key: "ArrowDown" });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(screen.queryByText("确认合并内容")).toBeNull();
  expect(screen.getByRole("button", { name: "预览合并" }).hasAttribute("disabled")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "预览合并" }));
  await screen.findByText("确认合并内容");
  expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
  const urls = mock.mock.calls.map(([url]) => String(url)).filter((url) => url.startsWith("/api/pn/suggest?"));
  expect(urls).toHaveLength(2); expect(urls.every((url) => url.endsWith("&limit=10"))).toBe(true);
}, 30_000);

it("已写穿主数据的合并任务禁止取消并显示原因，仍可重试", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path === "/api/alias-merges/job-one") return json({ ...job, status: "failed", itsp_written: true, error_code: "cloud_copy_or_publish_failed" });
    if (path.endsWith("/retry")) return json({ ...job, status: "queued", itsp_written: true });
    return usual(path);
  }));
  view("/aliases?job=job-one");
  await screen.findByText("合并未完成");
  expect(screen.getByRole("button", { name: "取消合并并解除预留" }).hasAttribute("disabled")).toBe(true);
  expect(screen.getByText("主数据已合并，只能重试，不能取消")).toBeTruthy();
  expect(screen.getByRole("button", { name: "继续合并" }).hasAttribute("disabled")).toBe(false);
}, 30_000);
