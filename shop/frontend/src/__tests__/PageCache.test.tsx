// @vitest-environment jsdom
import { StrictMode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { focusManager, QueryClient, useQuery } from "@tanstack/react-query";
import { PageCacheProvider, usePageCache, createPageCache, invalidatePageMutation, rememberStock, mergeProductSnapshot } from "../cache/PageCache";
import { onUnauthorized, request, setCsrfToken } from "../api/client";
import type { Pn, Sku } from "../api";

const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; }
let currentCache: QueryClient;
function Probe({ name = "products", label = "商品" }: { name?: string; label?: string }) {
  const cache = usePageCache(); currentCache = cache;
  const query = useQuery({ queryKey: [name], queryFn: ({ signal }) => request<{ value: string }>(`/api/${name}`, { signal }), refetchOnMount: "always" }, cache);
  return <div aria-label={label}>{query.data?.value || "读取中"}{query.error && <span>{query.error.message}</span>}</div>;
}
beforeEach(() => { setCsrfToken("session-A"); focusManager.setFocused(true); });
afterEach(() => { cleanup(); setCsrfToken(null); onUnauthorized(null); focusManager.setFocused(undefined); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("同一账号同一请求去重，离页再进同步显示旧数据并后台刷新", async () => {
  const first = deferred<Response>(), refreshed = deferred<Response>();
  const fetcher = vi.fn().mockImplementationOnce(() => first.promise).mockImplementationOnce(() => refreshed.promise);
  vi.stubGlobal("fetch", fetcher);
  const view = render(<PageCacheProvider><Probe /><Probe label="第二处商品" /></PageCacheProvider>);
  expect(fetcher).toHaveBeenCalledTimes(1);
  await act(async () => { first.resolve(json({ value: "已缓存库存 4" })); });
  await screen.findAllByText("已缓存库存 4");
  view.rerender(<PageCacheProvider><p>其他页面</p></PageCacheProvider>);
  view.rerender(<PageCacheProvider><Probe /></PageCacheProvider>);
  expect(screen.getByLabelText("商品").textContent).toBe("已缓存库存 4");
  expect(fetcher).toHaveBeenCalledTimes(2);
  await act(async () => { refreshed.resolve(json({ value: "新库存 5" })); });
  await screen.findByText("新库存 5");
  for (const [, options] of fetcher.mock.calls) expect(options.cache).toBe("no-store");
});

it("账号边界立即清缓存并取消旧请求，迟到响应不能进入新账号", async () => {
  const late = deferred<Response>(); let oldSignal: AbortSignal | undefined;
  vi.stubGlobal("fetch", vi.fn((_path: string, options: RequestInit) => {
    if (!oldSignal) { oldSignal = options.signal as AbortSignal; return late.promise; }
    return Promise.resolve(json({ value: "员工乙数据" }));
  }));
  const view = render(<PageCacheProvider key="A"><Probe /></PageCacheProvider>);
  const oldCache = currentCache;
  oldCache.setQueryData(["private-data"], "员工甲私有数据");
  setCsrfToken("session-B");
  view.rerender(<PageCacheProvider key="B"><Probe /></PageCacheProvider>);
  expect(oldSignal?.aborted).toBe(true);
  expect(oldCache.getQueryCache().getAll()).toHaveLength(0);
  await screen.findByText("员工乙数据");
  await act(async () => { late.resolve(json({ value: "员工甲迟到数据" })); });
  expect(screen.queryByText("员工甲迟到数据")).toBeNull();
  expect(currentCache.getQueryData(["products"])).toEqual({ value: "员工乙数据" });
});

it("后台刷新收到401后清空并隐藏缓存，旧账号迟到401不能注销新账号", async () => {
  const unauthorized = vi.fn(); onUnauthorized(unauthorized);
  const late = deferred<Response>();
  vi.stubGlobal("fetch", vi.fn().mockImplementationOnce(() => late.promise).mockResolvedValueOnce(json({ value: "缓存数据" })).mockResolvedValueOnce(json({ detail: "登录过期" }, 401)));
  const oldRequest = request("/api/old-request").catch((error) => error);
  setCsrfToken("session-B");
  render(<PageCacheProvider><Probe /></PageCacheProvider>);
  await screen.findByText("缓存数据");
  await act(async () => { late.resolve(json({ detail: "旧账号过期" }, 401)); await oldRequest; });
  expect(unauthorized).not.toHaveBeenCalled();
  expect(screen.getByText("缓存数据")).toBeTruthy();
  await act(async () => { await currentCache.refetchQueries(); });
  expect(unauthorized).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("缓存数据")).toBeNull();
  expect(currentCache.getQueryCache().getAll()).toHaveLength(0);
});

it("库存与共享待办在窗口重新聚焦时立即重新验证，即便未超过15秒", async () => {
  let round = 0;
  const fetcher = vi.fn(async (path: string) => json({ value: `${path}-${round}` })); vi.stubGlobal("fetch", fetcher);
  render(<PageCacheProvider><Probe /><Probe name="inbox" label="待办" /></PageCacheProvider>);
  await screen.findByText("/api/products-0"); await screen.findByText("/api/inbox-0");
  await act(async () => { focusManager.setFocused(false); round = 1; focusManager.setFocused(true); });
  await screen.findByText("/api/products-1"); await screen.findByText("/api/inbox-1");
  expect(fetcher).toHaveBeenCalledTimes(4);
});

it.each([
  ["/api/sku/good/adjust", ["products", "pn", "catalog-tasks"]],
  ["/api/images/image-id", ["products", "pn"]],
  ["/api/pn/pn-id", ["products", "pn", "catalog-tasks"]],
  ["/api/inbox/item/confirm", ["inbox", "products", "pn", "catalog-tasks"]],
])("成功变更 %s 只使相关查询失效", async (path, affected) => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ value: "已读取" })));
  render(<PageCacheProvider><Probe /></PageCacheProvider>);
  await screen.findByText("已读取");
  for (const key of ["pn", "catalog-tasks", "inbox", "unrelated"]) currentCache.setQueryData([key, "cached"], { id: key });
  await act(async () => { await request(path, { method: "POST", body: {} }); });
  await waitFor(() => {
    for (const key of ["pn", "catalog-tasks", "inbox"]) expect(currentCache.getQueryState([key, "cached"])?.isInvalidated).toBe(affected.includes(key));
  });
  expect(currentCache.getQueryState(["unrelated", "cached"])?.isInvalidated).toBe(false);
});

it("变更使旧GET作废，未知写入结果与失败不把缓存假装更新成功", async () => {
  const cache = createPageCache(), pending = deferred<{ count: number }>(); let signal: AbortSignal | undefined;
  cache.setQueryData(["pn", "p1"], { count: 1 });
  const old = cache.fetchQuery({ queryKey: ["pn", "p1"], staleTime: 0, queryFn: (ctx) => { signal = ctx.signal; return pending.promise; } }).catch(() => undefined);
  await invalidatePageMutation(cache, { path: "/api/sku/s1/adjust", method: "POST" });
  expect(signal?.aborted).toBe(true);
  pending.resolve({ count: 0 }); await old;
  expect(cache.getQueryData(["pn", "p1"])).toEqual({ count: 1 });
  expect(cache.getQueryState(["pn", "p1"])?.isInvalidated).toBe(true);
  cache.clear();
});

it("失败写请求不失效缓存；刷新暂时断网保留已有内容并显示错误", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json({ value: "已读库存" })).mockResolvedValueOnce(json({ detail: "版本冲突" }, 409)).mockRejectedValueOnce(new TypeError("offline")));
  render(<PageCacheProvider><Probe /></PageCacheProvider>);
  await screen.findByText("已读库存");
  currentCache.setQueryData(["pn", "p1"], { id: "p1" });
  await expect(request("/api/pn/p1", { method: "PATCH", body: {} })).rejects.toMatchObject({ status: 409 });
  expect(currentCache.getQueryState(["pn", "p1"])?.isInvalidated).toBe(false);
  await act(async () => { await currentCache.refetchQueries({ queryKey: ["products"] }); });
  expect(screen.getByLabelText("商品").textContent).toContain("已读库存");
  expect(await screen.findByText("连接失败，请检查网络后重试")).toBeTruthy();
});

it("盘点成功立即更新缓存列表和详情，但只更新库存且拒绝旧库存版本", () => {
  const cache = createPageCache();
  const stock: Sku = { id: "s1", pn_id: "p1", grade: "good", qty_on_hand: 2, stock_revision: 1, title: "旧标题", description: "旧描述", desc_status: "pending", desc_confidence: null };
  const product = { id: "p1", catalog_revision: 3, summary: "人工简介", skus: [stock] };
  cache.setQueryData(["pn", "p1"], product);
  cache.setQueryData(["products", { page: 1 }], { items: [product], total: 1 });
  rememberStock(cache, { ...stock, qty_on_hand: 8, stock_revision: 2, description: "读取中的其他资料" });
  rememberStock(cache, stock);
  expect(cache.getQueryData(["pn", "p1"])).toEqual({ ...product, skus: [{ ...stock, qty_on_hand: 8, stock_revision: 2 }] });
  expect(cache.getQueryData(["products", { page: 1 }])).toEqual({ items: [{ ...product, skus: [{ ...stock, qty_on_hand: 8, stock_revision: 2 }] }], total: 1 });
  cache.clear();
});

it("受控120ms网络延迟下，回到页面的数据展示不再等待网络", async () => {
  const fetcher = vi.fn(async () => { await new Promise((resolve) => setTimeout(resolve, 120)); return json({ value: "受控商品数据" }); });
  vi.stubGlobal("fetch", fetcher);
  const coldStart = performance.now();
  const view = render(<PageCacheProvider><Probe /></PageCacheProvider>);
  await screen.findByText("受控商品数据");
  const coldMs = performance.now() - coldStart;
  view.rerender(<PageCacheProvider><p>其他页面</p></PageCacheProvider>);
  const warmStart = performance.now();
  view.rerender(<PageCacheProvider><Probe /></PageCacheProvider>);
  expect(screen.getByText("受控商品数据")).toBeTruthy();
  const warmMs = performance.now() - warmStart;
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(currentCache.getQueryState(["products"])?.fetchStatus).toBe("fetching");
  console.info(JSON.stringify({ scenario: "isolated-component-120ms-latency", cold_ms: Math.round(coldMs), warm_ms: Math.round(warmMs), background_revalidation: true }));
});


it("StrictMode重新挂载后仍能读写同一缓存并在退出时清除", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ value: "严格模式数据" })));
  const view = render(<StrictMode><PageCacheProvider><Probe /></PageCacheProvider></StrictMode>);
  await screen.findByText("严格模式数据");
  expect(currentCache.getQueryData(["products"])).toEqual({ value: "严格模式数据" });
  const cache = currentCache;
  view.unmount();
  expect(cache.getQueryCache().getAll()).toHaveLength(0);
});


it("整条商品回读按资料/图库/库存各自版本合并，不以网络到达顺序覆盖", () => {
  const stock: Sku = { id: "s1", pn_id: "p1", grade: "good", qty_on_hand: 8, stock_revision: 5, title: "新标题", description: "已修改文案", desc_status: "confirmed", desc_confidence: null };
  const current = { id: "p1", catalog_revision: 4, summary: "人工新简介", gallery_revision: 3, images: [], candidates: [], main_image: null, has_image: false, skus: [stock] } as unknown as Pn;
  const incoming = { ...current, catalog_revision: 3, summary: "旧简介", gallery_revision: 2, has_image: true, skus: [{ ...stock, title: "旧标题", qty_on_hand: 2, stock_revision: 1 }] };
  expect(mergeProductSnapshot(current, incoming)).toEqual(current);
  const newerCatalog = { ...incoming, catalog_revision: 5, summary: "另一同事的新简介", skus: [{ ...incoming.skus[0], title: "新版标题" }] };
  expect(mergeProductSnapshot(current, newerCatalog)).toEqual({ ...current, catalog_revision: 5, summary: "另一同事的新简介", skus: [{ ...stock, title: "新版标题" }] });
  const newerImage = { ...incoming, gallery_revision: 4, has_image: true, skus: [{ ...incoming.skus[0], qty_on_hand: 9, stock_revision: 6 }] };
  expect(mergeProductSnapshot(current, newerImage)).toEqual({ ...current, gallery_revision: 4, has_image: true, skus: [{ ...stock, qty_on_hand: 9, stock_revision: 6 }] });
});
