// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { createElement, StrictMode } from "react";
import { useBatchCapture } from "../capture/useBatchCapture";
import { acquireCaptureOwnership, type CapturePersistence, type SavedCaptureGroup } from "../capture/batchCapturePersistence";

const photo = () => new File(["offline image"], "label.png", { type: "image/png" });
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; };
beforeEach(() => { vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:offline"); static revokeObjectURL = vi.fn(); }); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("切页立即返回先等上页最后存储完成，再恢复同一批原图；不进行网络请求", async () => {
  let stored: SavedCaptureGroup[] = [], delay = false;
  const barrier = deferred<void>();
  const persistence: CapturePersistence = { load: vi.fn(async () => stored), save: vi.fn(async (groups) => { if (delay) await barrier.promise; stored = groups; }), close: vi.fn() };
  const fetch = vi.fn(); vi.stubGlobal("fetch", fetch);
  const first = renderHook(() => useBatchCapture({ userId: "route-test", persistence, cloudPausedMessage: "云服务暂停" }));
  await waitFor(() => expect(first.result.current.ready).toBe(true));
  await act(async () => { await first.result.current.addPhotos([photo(), photo()]); });
  const ids = first.result.current.groups.map((group) => group.id);
  act(() => first.result.current.selectGroup(ids[1])); expect(first.result.current.activeGroupId).toBe(ids[1]);
  delay = true; first.unmount();
  const second = renderHook(() => useBatchCapture({ userId: "route-test", persistence, cloudPausedMessage: "云服务暂停" }));
  await act(async () => { await Promise.resolve(); });
  expect(second.result.current.ready).toBe(false); expect(persistence.load).toHaveBeenCalledOnce();
  await act(async () => { barrier.resolve(); });
  await waitFor(() => expect(second.result.current.ready).toBe(true));
  expect(second.result.current.groups.map((group) => group.id)).toEqual(ids);
  expect(second.result.current.groups.every((group) => group.phase === "paused")).toBe(true); expect(fetch).not.toHaveBeenCalled();
});

it("用户切换不把前一用户的组或当前选择带入下一用户", async () => {
  const a = { load: async () => [], save: vi.fn(async (_groups: SavedCaptureGroup[]) => {}), close: vi.fn() };
  const b = { load: async () => [], save: vi.fn(async (_groups: SavedCaptureGroup[]) => {}), close: vi.fn() };
  const hook = renderHook(({ userId }) => useBatchCapture({ userId, persistence: userId === "a" ? a : b, cloudPausedMessage: "暂停" }), { initialProps: { userId: "a" } });
  await waitFor(() => expect(hook.result.current.ready).toBe(true)); await act(async () => { await hook.result.current.addPhotos([photo()]); });
  expect(hook.result.current.groups).toHaveLength(1); hook.rerender({ userId: "b" });
  await waitFor(() => expect(hook.result.current.ready).toBe(true)); expect(hook.result.current.groups).toEqual([]); expect(hook.result.current.activeGroupId).toBeNull();
  expect(a.save.mock.calls.at(-1)?.[0]).toHaveLength(1);
});

it("StrictMode双挂载不清空待恢复任务，离页取消退出保护监听", async () => {
  let saved: SavedCaptureGroup[] = [{ id: "restored", order: 0, name: "label.png", file: photo(), prepared: null, ticket: null, candidates: [], selected: null, newPn: null, fixed: false, completed: false, reviewed: false }];
  const persistence: CapturePersistence = { load: vi.fn(async () => saved), save: vi.fn(async (groups) => { saved = groups; }), close: vi.fn() };
  const hook = renderHook(() => useBatchCapture({ userId: "strict-test", persistence }), { wrapper: ({ children }) => createElement(StrictMode, null, children) });
  await waitFor(() => expect(hook.result.current.ready).toBe(true)); expect(hook.result.current.groups.map((group) => group.id)).toEqual(["restored"]);
  expect(persistence.save).not.toHaveBeenCalled();
  const leaving = new Event("beforeunload", { cancelable: true }); window.dispatchEvent(leaving); expect(leaving.defaultPrevented).toBe(true);
  hook.unmount();
  const left = new Event("beforeunload", { cancelable: true }); window.dispatchEvent(left); expect(left.defaultPrevented).toBe(false);
});

it("浏览器独占锁按用户隔离，第二标签等待，离页释放后才取得处理权", async () => {
  const waiting: { name: string; signal: AbortSignal; callback: () => Promise<void>; resolve: () => void; reject: (error: unknown) => void }[] = [];
  const held = new Set<string>();
  function pump() {
    for (const entry of [...waiting]) {
      if (held.has(entry.name)) continue;
      waiting.splice(waiting.indexOf(entry), 1); held.add(entry.name);
      void entry.callback().then(entry.resolve, entry.reject).finally(() => { held.delete(entry.name); pump(); });
    }
  }
  const request = vi.fn((name: string, options: { signal: AbortSignal }, callback: () => Promise<void>) => new Promise<void>((resolve, reject) => {
    const entry = { name, signal: options.signal, callback, resolve, reject }; waiting.push(entry);
    options.signal.addEventListener("abort", () => { const index = waiting.indexOf(entry); if (index >= 0) { waiting.splice(index, 1); reject(new DOMException("aborted", "AbortError")); } }, { once: true }); pump();
  }));
  vi.stubGlobal("navigator", { locks: { request } });
  const a = acquireCaptureOwnership("same"), b = acquireCaptureOwnership("same"), other = acquireCaptureOwnership("other");
  let bGranted = false; void b.acquired.then(() => { bGranted = true; });
  await a.acquired; await other.acquired; expect(bGranted).toBe(false);
  a.release(); await b.acquired; expect(bGranted).toBe(true);
  b.release(); other.release();
  expect(request.mock.calls.map(([name]) => name)).toEqual(["pn-label-capture:same", "pn-label-capture:same", "pn-label-capture:other"]);
});

it("没有Web Locks明确降级到本页临时队列，不打开共享IndexedDB", async () => {
  vi.stubGlobal("navigator", {});
  const open = vi.fn(); vi.stubGlobal("indexedDB", { open });
  const hook = renderHook(() => useBatchCapture({ userId: "no-locks", cloudPausedMessage: "暂停" }));
  await waitFor(() => expect(hook.result.current.ready).toBe(true)); await act(async () => { await hook.result.current.addPhotos([photo()]); });
  expect(hook.result.current.storageNotice).toContain("仅保留在本页"); expect(hook.result.current.groups).toHaveLength(1); expect(open).not.toHaveBeenCalled();
});
