import { afterEach, expect, it, vi } from "vitest";
import { ApiError, onUnauthorized, setCsrfToken } from "../api/client";
import { exportInventory } from "../api/inventory";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  setCsrfToken(null);
  onUnauthorized(null);
});

it("大目录导出在 60 秒后仍能完成，沿用账号凭据和禁缓存请求", async () => {
  vi.useFakeTimers();
  let finish!: (response: Response) => void;
  let requestSignal: AbortSignal | undefined;
  const fetch = vi.fn((_path: string, options: RequestInit) => new Promise<Response>((resolve, reject) => {
    finish = resolve;
    requestSignal = options.signal as AbortSignal;
    requestSignal.addEventListener("abort", () => reject(new DOMException("取消", "AbortError")), { once: true });
  }));
  vi.stubGlobal("fetch", fetch);
  setCsrfToken("account-A");
  const downloading = exportInventory("stock");
  const outcome = downloading.then((blob) => ({ blob }), (error: unknown) => ({ error }));
  await vi.advanceTimersByTimeAsync(61_000);
  expect(requestSignal?.aborted).toBe(false);
  finish(new Response("PN,数量\nA,5", { headers: { "Content-Type": "text/csv" } }));
  const result = await outcome;
  expect("blob" in result && await result.blob.text()).toBe("PN,数量\nA,5");
  expect(fetch.mock.calls[0][1]).toMatchObject({ credentials: "same-origin", cache: "no-store" });
});

it("延长导出仍遵守主动取消，且不返回取消前的文件", async () => {
  let finish!: (response: Response) => void;
  vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; })));
  const controller = new AbortController();
  const downloading = exportInventory("stock", controller.signal);
  controller.abort();
  finish(new Response("取消前的文件"));
  await expect(downloading).rejects.toMatchObject({ name: "AbortError" });
});

it("导出期间切换账号丢弃旧文件；401 继续清除全局登录", async () => {
  let finish!: (response: Response) => void;
  vi.stubGlobal("fetch", vi.fn().mockImplementationOnce(() => new Promise<Response>((resolve) => { finish = resolve; }))
    .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "登录已失效" }), { status: 401 })));
  setCsrfToken("account-A");
  const downloading = exportInventory("products");
  setCsrfToken("account-B");
  finish(new Response("旧账号的文件"));
  await expect(downloading).rejects.toMatchObject({ name: "AbortError" });
  const expired = vi.fn();
  onUnauthorized(expired);
  await expect(exportInventory("stock")).rejects.toBeInstanceOf(ApiError);
  expect(expired).toHaveBeenCalledTimes(1);
});
