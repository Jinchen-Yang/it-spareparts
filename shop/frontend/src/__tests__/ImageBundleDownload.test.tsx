// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import ImageBundleDownload from "../components/ImageBundleDownload";
import { onUnauthorized, setCsrfToken } from "../api/client";
import { archive, bundle, json, options, product } from "./export-fixtures";

beforeEach(() => {
  configure({ asyncUtilTimeout: 5_000 });
  setCsrfToken("offline-csrf");
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
});
afterEach(() => { cleanup(); setCsrfToken(null); onUnauthorized(null); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
function view(grade: "good" | "bad" = "bad") { return render(<ConfigProvider theme={{ token: { motion: false } }}><ImageBundleDownload pn={product} grade={grade} onPnChange={vi.fn()} /></ConfigProvider>); }
async function open() { fireEvent.click(screen.getByRole("button", { name: "打包下载图片" })); const dialog = await screen.findByRole("dialog"); await within(dialog).findByText(/可导出/); return dialog; }

it("坏件可以只选一张瑕疵图加水印，ZIP链接直接交给浏览器且不下载到应用内存", async () => {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (input === "/api/pn/pn-export") return json(product);
    if (String(input).endsWith("/bundle?grade=bad")) return json(options);
    if (input === "/api/pn/pn-export/bundle") return json({ ...bundle, status: "done", archives: [archive] }, 202);
    if (input === "/api/bundles/bundle-1") return json({ ...bundle, status: "done", archives: [archive] });
    throw new Error(`意外请求 ${input} ${init?.method}`);
  });
  vi.stubGlobal("fetch", mock); view(); const dialog = await open();
  fireEvent.click(within(dialog).getByRole("radio", { name: "选择部分图片" }));
  const selected = within(dialog).getAllByRole("checkbox");
  expect(selected).toHaveLength(4);
  fireEvent.click(selected[0]); fireEvent.click(selected[1]); fireEvent.click(selected[3]);
  fireEvent.click(within(dialog).getByRole("button", { name: "生成 ZIP 下载" }));
  const download = await within(dialog).findByRole("link", { name: /下载第 1 包/ });
  expect(download.getAttribute("href")).toBe(archive.url);
  expect(download.getAttribute("rel")).toBe("noopener noreferrer");
  expect(download.getAttribute("referrerpolicy")).toBe("no-referrer");
  expect(download.getAttribute("target")).toBe("_blank");
  const creation = mock.mock.calls.find(([path, init]) => path === "/api/pn/pn-export/bundle" && init?.method === "POST")!;
  expect(JSON.parse(String(creation[1]?.body))).toEqual({ grade: "bad", expected_revision: 7, watermark: true, image_ids: ["defect"] });
  expect(new Headers(creation[1]?.headers).get("X-CSRF-Token")).toBe("offline-csrf");
  expect(mock.mock.calls.some(([path]) => String(path).startsWith("https://offline.example"))).toBe(false);
}, 30_000);

it("后端未配置时明确失败；重试整套好件任务可以从排队刷新为完成", async () => {
  let creations = 0, checks = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (input === "/api/pn/pn-export") return json(product);
    if (String(input).endsWith("/bundle?grade=good")) return json({ ...options, grade: "good", image_count: 2, total_bytes: 2 * 1024 * 1024, watermark_available: false });
    if (input === "/api/pn/pn-export/bundle") {
      expect(JSON.parse(String(init?.body))).toEqual({ grade: "good", expected_revision: 7, watermark: false });
      return ++creations === 1 ? json({ detail: "云端图片服务未配置" }, 503) : json({ ...bundle, grade: "good" }, 202);
    }
    if (input === "/api/bundles/bundle-1") return json(++checks === 1 ? { ...bundle, status: "running" } : { ...bundle, status: "done", archives: [archive] });
    throw new Error(`意外请求 ${input}`);
  }));
  view("good"); const dialog = await open();
  expect(within(dialog).getByRole("checkbox", { name: "在导出副本添加配置好的水印" }).hasAttribute("disabled")).toBe(true);
  fireEvent.click(within(dialog).getByRole("button", { name: "生成 ZIP 下载" }));
  await within(dialog).findByText("云端图片服务未配置");
  expect(within(dialog).queryByText(/已排队/)).toBeNull();
  fireEvent.click(within(dialog).getByRole("button", { name: "生成 ZIP 下载" }));
  await within(dialog).findByText(/正在生成 ZIP/);
  fireEvent.click(within(dialog).getByRole("button", { name: "刷新下载状态与链接" }));
  await within(dialog).findByRole("link", { name: /下载第 1 包/ });
}, 30_000);

it("关闭对话框中断状态请求和轮询，重开保留任务；410明确提示重新生成", async () => {
  let statusSignal: AbortSignal | undefined;
  let expired = false;
  let checks = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (input === "/api/pn/pn-export") return json(product);
    if (String(input).endsWith("/bundle?grade=bad")) return json(options);
    if (input === "/api/pn/pn-export/bundle") return json(bundle, 202);
    if (input === "/api/bundles/bundle-1") {
      checks += 1;
      if (expired) return json({ detail: "导出已过期" }, 410);
      statusSignal = init?.signal as AbortSignal;
      return new Promise<Response>((_resolve, reject) => statusSignal?.addEventListener("abort", () => reject(new DOMException("取消", "AbortError"))));
    }
    throw new Error(`意外请求 ${input}`);
  }));
  view(); let dialog = await open();
  fireEvent.click(within(dialog).getByRole("button", { name: "生成 ZIP 下载" }));
  await waitFor(() => expect(statusSignal).toBeDefined());
  vi.useFakeTimers();
  fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
  expect(statusSignal?.aborted).toBe(true);
  await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
  expect(checks).toBe(1);
  vi.useRealTimers(); expired = true;
  fireEvent.click(screen.getByRole("button", { name: "查看图片下载进度" }));
  dialog = await screen.findByRole("dialog");
  await within(dialog).findByText("这个导出文件已过期，请重新生成。");
  expect(within(dialog).queryByRole("link", { name: /下载第/ })).toBeNull();
}, 30_000);

it("401走统一会话失效处理，不继续创建或显示下载成功", async () => {
  const expired = vi.fn(); onUnauthorized(expired);
  vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "请重新登录" }, 401)));
  view(); fireEvent.click(screen.getByRole("button", { name: "打包下载图片" }));
  await screen.findByText("请重新登录");
  expect(expired).toHaveBeenCalled();
  expect(screen.queryByRole("link", { name: /下载第/ })).toBeNull();
}, 30_000);

it("超大图库默认选可处理子集；409刷新后要求重新核对，不自动重复提交", async () => {
  let revision = 7;
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    if (input === "/api/pn/pn-export") return json({ ...product, gallery_revision: revision });
    if (String(input).endsWith("/bundle?grade=bad")) return json({ ...options, gallery_revision: revision, limits: { ...options.limits, max_images: 2 } });
    if (input === "/api/pn/pn-export/bundle") { revision = 8; return json({ detail: "图集版本已变更" }, 409); }
    throw new Error(`意外请求 ${input}`);
  });
  vi.stubGlobal("fetch", mock); view(); const dialog = await open();
  expect(within(dialog).getByText(/已选 2 张/)).toBeTruthy();
  fireEvent.click(within(dialog).getByRole("radio", { name: "整套图片" }));
  expect(within(dialog).getByRole("button", { name: "生成 ZIP 下载" }).hasAttribute("disabled")).toBe(true);
  fireEvent.click(within(dialog).getByRole("radio", { name: "选择部分图片" }));
  fireEvent.click(within(dialog).getByRole("button", { name: "生成 ZIP 下载" }));
  await within(dialog).findByText("图集已更新，已刷新图片；请重新核对选择后生成。");
  expect(mock.mock.calls.filter(([path]) => path === "/api/pn/pn-export/bundle")).toHaveLength(1);
}, 30_000);
