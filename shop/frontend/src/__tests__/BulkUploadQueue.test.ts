// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { setCsrfToken } from "../api/client";
import type { MatchedPn } from "../api/uploads";
import { BulkUploadQueue, type BulkUploadItem } from "../uploads/BulkUploadQueue";

const pnA: MatchedPn = { id: "pn-a", pn_display: "PART-A", pn_norm: "PART-A", brand: "品牌甲", category_major: null };
const pnB: MatchedPn = { id: "pn-b", pn_display: "PART-B", pn_norm: "PART-B", brand: null, category_major: null };
const queues: BulkUploadQueue[] = [];
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const file = (name: string, relativePath = name) => ({ file: new File(["picture"], name, { type: "image/jpeg" }), relativePath });

function createQueue() {
  let items: BulkUploadItem[] = [];
  const queue = new BulkUploadQueue((value) => { items = value; });
  queues.push(queue);
  return { queue, items: () => items };
}

function matchResponse(names: string[], pn: MatchedPn | null = null) {
  return json({ items: names.map((filename) => ({ filename, raw_pn: filename.replace(/\.jpg$/i, ""), pn_norm: filename.replace(/\.jpg$/i, "").toUpperCase(), pn })) });
}

function transfers(match: (names: string[]) => Response | Promise<Response>, register: (body: { pn_id: string; upload_id: string }) => Response | Promise<Response> = () => json({ duplicate: false, restored: false }, 201)) {
  let next = 0;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    if (input === "/api/uploads/match") return match(JSON.parse(String(init?.body)).filenames);
    if (input === "/api/uploads/sign") return json({ upload_id: `ticket-${++next}`, method: "POST", url: "https://offline.example/oss", fields: {}, headers: {}, expires_at: "2099-01-01T00:00:00Z", max_bytes: 20 * 1024 * 1024 });
    if (input === "https://offline.example/oss") return new Response(null, { status: 204 });
    if (input === "/api/images") return register(JSON.parse(String(init?.body)));
    throw new Error(`未登记的请求 ${input}`);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

beforeEach(() => {
  setCsrfToken("offline-csrf");
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:offline-image"); static revokeObjectURL = vi.fn(); });
});
afterEach(() => { queues.splice(0).forEach((queue) => queue.dispose()); setCsrfToken(null); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("电脑批量上传队列", () => {
  it("批量收集时不逐文件复制通知列表，分批匹配后完整保序", async () => {
    transfers((names) => matchResponse(names));
    const changed = vi.fn();
    const queue = new BulkUploadQueue(changed);
    queues.push(queue);
    const ids = Array.from({ length: 1_000 }, (_, index) => queue.add(file(`${index}.jpg`)));
    expect(changed).not.toHaveBeenCalled();
    await queue.match(ids);
    expect(changed).toHaveBeenCalledTimes(6);
    expect(changed.mock.calls[5][0].map((item: BulkUploadItem) => item.name)).toEqual(Array.from({ length: 1_000 }, (_, index) => `${index}.jpg`));
  });

  it("超过 200 个文件分批匹配，保留同名文件与路径，未匹配时不创建 PN 或上传", async () => {
    const mock = transfers((names) => matchResponse(names));
    const state = createQueue();
    const ids = Array.from({ length: 201 }, (_, index) => state.queue.add(file("相同照片.jpg", `文件夹-${index}/相同照片.jpg`)));
    await state.queue.match(ids);
    expect(mock).toHaveBeenCalledTimes(2);
    expect(mock.mock.calls.map(([, init]) => JSON.parse(String(init?.body)).filenames.length)).toEqual([200, 1]);
    expect(state.items()).toHaveLength(201);
    expect(state.items().every((item) => item.stage === "unmatched")).toBe(true);
    expect(new Set(state.items().map((item) => item.relativePath)).size).toBe(201);
    expect(new Headers(mock.mock.calls[0][1]?.headers).get("X-CSRF-Token")).toBe("offline-csrf");
  });

  it("自动匹配后直接归档，登记网络失败只重试原票据且不再上传 OSS", async () => {
    let attempts = 0;
    const mock = transfers((names) => matchResponse(names, pnA), () => {
      if (++attempts === 1) throw new TypeError("临时断网");
      return json({ duplicate: true, restored: false });
    });
    const state = createQueue();
    const id = state.queue.add(file("part-a.jpg"));
    await state.queue.match([id]);
    await waitFor(() => expect(state.items()[0].stage).toBe("failed"));
    expect(state.items()[0].uploaded).toBe(true);
    state.queue.retry(id);
    await waitFor(() => expect(state.items()[0].stage).toBe("duplicate"));
    expect(mock.mock.calls.filter(([path]) => path === "/api/uploads/sign")).toHaveLength(1);
    const ossCalls = mock.mock.calls.filter(([path]) => path === "https://offline.example/oss");
    expect(ossCalls).toHaveLength(1);
    expect(ossCalls[0][1]?.credentials).toBe("omit");
    const bodies = mock.mock.calls.filter(([path]) => path === "/api/images").map(([, init]) => JSON.parse(String(init?.body)));
    expect(bodies).toEqual([{ pn_id: pnA.id, upload_id: "ticket-1", source: "upload" }, { pn_id: pnA.id, upload_id: "ticket-1", source: "upload" }]);
  });

  it("手动归档时固定每张照片的目标 PN，后续选择不会改挂已排队照片", async () => {
    const mock = transfers((names) => matchResponse(names));
    const state = createQueue();
    const ids = [state.queue.add(file("正面.jpg")), state.queue.add(file("背面.jpg"))];
    await state.queue.match(ids);
    state.queue.assign([ids[0]], pnA);
    state.queue.assign(ids, pnB);
    await waitFor(() => expect(state.items().every((item) => item.stage === "done")).toBe(true));
    const assigned = mock.mock.calls.filter(([path]) => path === "/api/images").map(([, init]) => JSON.parse(String(init?.body)).pn_id);
    expect(assigned).toEqual([pnA.id, pnB.id]);
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(2);
  });

  it("匹配请求失败显示可重试错误，不当成未匹配；重试后仍可正常手动归档", async () => {
    let attempts = 0;
    transfers((names) => ++attempts === 1 ? json({ detail: "暂时无法匹配" }, 503) : matchResponse(names));
    const state = createQueue();
    const id = state.queue.add(file("背面.jpg"));
    await state.queue.match([id]);
    expect(state.items()[0]).toMatchObject({ stage: "failed", failureStep: "match", retryable: true, error: "暂时无法匹配" });
    state.queue.retry(id);
    await waitFor(() => expect(state.items()[0].stage).toBe("unmatched"));
    state.queue.assign([id], pnB);
    await waitFor(() => expect(state.items()[0].stage).toBe("done"));
  });

  it("永久登记错误释放旧票据并要求重选，无法反复提交同一坏文件", async () => {
    const mock = transfers((names) => matchResponse(names, pnA), () => json({ detail: "图片内容无效" }, 422));
    const state = createQueue();
    const id = state.queue.add(file("PART-A.jpg"));
    await state.queue.match([id]);
    await waitFor(() => expect(state.items()[0].stage).toBe("failed"));
    expect(state.items()[0]).toMatchObject({ retryable: false, error: "图片内容无效 请重新选择这张图片上传。" });
    state.queue.retry(id);
    expect(mock.mock.calls.filter(([path]) => path === "/api/images")).toHaveLength(1);
  });

  it("离开页面中断请求、释放本地预览，不继续排队上传", async () => {
    let signal: AbortSignal | undefined;
    transfers((names) => matchResponse(names));
    const state = createQueue();
    const ids = [state.queue.add(file("正面.jpg")), state.queue.add(file("背面.jpg"))];
    await state.queue.match(ids);
    const mock = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
      signal = init?.signal as AbortSignal;
      return new Promise<Response>((_, reject) => { signal!.addEventListener("abort", () => reject(new DOMException("中断", "AbortError"))); });
    });
    vi.stubGlobal("fetch", mock);
    state.queue.assign([ids[0]], pnA);
    await waitFor(() => expect(signal).toBeDefined());
    state.queue.dispose();
    expect(signal?.aborted).toBe(true);
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(2);
    state.queue.assign([ids[1]], pnB);
    expect(mock).toHaveBeenCalledOnce();
  });
});
