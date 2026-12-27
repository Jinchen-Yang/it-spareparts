// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { BatchCaptureQueue, type BatchCaptureOptions } from "../capture/BatchCaptureQueue";
import { setCsrfToken } from "../api/client";
import type { Pn } from "../api/types";
import type { CapturePersistence, SavedCaptureGroup } from "../capture/batchCapturePersistence";

vi.mock("../capture/compressPhonePhoto", () => ({ compressPhonePhoto: vi.fn(async (file: File) => new File([file], file.name, { type: "image/jpeg" })) }));
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const product = (id = "PN-A"): Pn => ({ id, pn_display: id, pn_norm: id, source: "self", fill_status: "confirmed", confidence: null, brand: "测试厂商", category_major: "内存", category_minor: null, summary: "测试产品", specs: {}, has_image: false, main_image: null, gallery_revision: 0, images: [], candidates: [], created_at: "2026-10-12", updated_at: "2026-10-12", skus: [] });
const candidate = (id = "PN-A") => ({ raw_pn: id, pn_norm: id, confidence: 0.9, pn: { id, pn_display: id, pn_norm: id, brand: null, category_major: null } });
const photo = (name = "label.png") => new File([`synthetic:${name}`], name, { type: "image/png" });
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; };
const queues: BatchCaptureQueue[] = [];
function create(options: BatchCaptureOptions = {}) { const queue = new BatchCaptureQueue(() => {}, options); queues.push(queue); return queue; }
function memory(seed: SavedCaptureGroup[] = []) {
  let saved = seed;
  const persistence: CapturePersistence = { load: vi.fn(async () => saved), save: vi.fn(async (next) => { saved = next; }), close: vi.fn() };
  return { persistence, read: () => saved };
}
function server(handler?: (path: string, body: any, init: RequestInit | undefined) => Response | Promise<Response> | undefined) {
  let next = 0;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input), body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    const override = handler?.(path, body, init); if (override) return override;
    if (path === "/api/uploads/sign") return json({ upload_id: `ticket-${++next}`, method: "POST", url: "https://offline.example/oss", fields: { signature: "not-durable" }, headers: {}, expires_at: new Date(Date.now() + 3600_000).toISOString(), max_bytes: 20971520 });
    if (path === "https://offline.example/oss") return new Response(null, { status: 204 });
    if (path === "/api/recognize") return json({ candidates: [candidate()] });
    if (path.startsWith("/api/pn/lookup?")) return json(product(new URL(`https://offline.example${path}`).searchParams.get("raw")!));
    if (path.startsWith("/api/pn/")) return json(product(path.split("/").at(-1)));
    if (path === "/api/pn") return json(product(body.pn_display), 201);
    if (path === "/api/images") return json({ duplicate: false, restored: false }, 201);
    throw new Error(`unexpected path: ${path}`);
  });
  vi.stubGlobal("fetch", mock); return mock;
}
const registrations = (mock: ReturnType<typeof server>) => mock.mock.calls.filter(([path]) => path === "/api/images").map(([, init]) => JSON.parse(String(init?.body)));
beforeEach(() => { setCsrfToken("offline-csrf"); vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:label"); static revokeObjectURL = vi.fn(); }); });
afterEach(async () => { for (const queue of queues.splice(0)) { queue.dispose(); await queue.flush(); } setCsrfToken(null); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("每张照片独立的批量贴码队列", () => {
  it("识别最多两个并发，按加入順序保留独立组，相同PN不合组也不自动登记", async () => {
    const requests: ReturnType<typeof deferred<Response>>[] = [];
    const mock = server((path) => { if (path === "/api/recognize") { const request = deferred<Response>(); requests.push(request); return request.promise; } });
    const queue = create();
    const ids = await queue.addPhotos([photo("1.png"), photo("2.png"), photo("3.png")]);
    await waitFor(() => expect(requests).toHaveLength(2));
    requests[1].resolve(json({ candidates: [candidate()] }));
    await waitFor(() => expect(requests).toHaveLength(3));
    requests[2].resolve(json({ candidates: [candidate()] })); requests[0].resolve(json({ candidates: [candidate()] }));
    await waitFor(() => expect(queue.snapshot().map((group) => group.phase)).toEqual(["review", "review", "review"]));
    expect(queue.snapshot().map((group) => group.id)).toEqual(ids);
    expect(queue.snapshot().map((group) => group.candidates[0].pn!.id)).toEqual(["PN-A", "PN-A", "PN-A"]);
    expect(registrations(mock)).toEqual([]);
  });
  it("只允许首个未完成组确认，票据与各自选定PN严格对应", async () => {
    const mock = server(), queue = create(); const [a, b] = await queue.addPhotos([photo("a.png"), photo("b.png")]);
    await waitFor(() => expect(queue.snapshot().every((group) => group.phase === "review")).toBe(true));
    await queue.chooseCandidate(a, candidate("PN-A")); await queue.chooseCandidate(b, candidate("PN-B"));
    await queue.confirm(b); expect(registrations(mock)).toEqual([]);
    await queue.confirm(a); await queue.confirm(b);
    expect(registrations(mock)).toEqual([{ upload_id: "ticket-1", pn_id: "PN-A", source: "phone" }, { upload_id: "ticket-2", pn_id: "PN-B", source: "phone" }]);
    expect(queue.snapshot().every((group) => group.phase === "complete")).toBe(true);
    expect(queue.snapshot()[0].selected?.id).toBe("PN-A");
  });
  it("A迟到查询与OCR不能改变B或A后来手输的新归属", async () => {
    const staleOcr = deferred<Response>(), staleLookup = deferred<Response>();
    server((path, body) => path === "/api/recognize" && body.upload_id === "ticket-1" ? staleOcr.promise : path === "/api/pn/PN-OLD" ? staleLookup.promise : undefined);
    const queue = create(); const [a, b] = await queue.addPhotos([photo("a.png"), photo("b.png")]);
    await waitFor(() => expect(queue.snapshot()[0].phase).toBe("recognizing"));
    const old = queue.chooseCandidate(a, candidate("PN-OLD"));
    await queue.lookup(a, "PN-NEW"); await queue.lookup(b, "PN-B");
    staleOcr.resolve(json({ candidates: [candidate("PN-WRONG")] })); staleLookup.resolve(json(product("PN-OLD"))); await old;
    expect(queue.snapshot().map((group) => group.selected?.id)).toEqual(["PN-NEW", "PN-B"]);
    expect(queue.snapshot()[0].candidates).toEqual([]);
  });
  it("先落原图再请求，上传复用全局槽且识别前释放", async () => {
    const gate = deferred<void>(), release = vi.fn(); let entered = false;
    const saved = memory(); saved.persistence.save = vi.fn(async () => gate.promise);
    const mock = server((path) => { if (path === "/api/recognize") { entered = true; expect(release).toHaveBeenCalledOnce(); } return undefined; });
    const acquire = vi.fn(async () => release), queue = create({ persistence: saved.persistence, acquireUploadSlot: acquire });
    const added = queue.addPhotos([photo()]); await waitFor(() => expect(saved.persistence.save).toHaveBeenCalled());
    expect(mock).not.toHaveBeenCalled(); gate.resolve(); await added;
    await waitFor(() => expect(entered).toBe(true)); expect(acquire).toHaveBeenCalledOnce();
  });
  it("刷新恢复待确认原图和有效票据，不保存OSS签名和图库签名URL，不重传或自动登记", async () => {
    const mock = server((path) => path === "/api/pn/PN-A" ? json({ ...product(), main_image: { url: "https://secret.example/signed?token=private" } }) : undefined);
    const state = memory(), queue = create({ persistence: state.persistence }); const [id] = await queue.addPhotos([photo()]);
    await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review")); await queue.chooseCandidate(id, candidate()); await queue.flush(); queue.dispose(); await queue.flush();
    const metadata = JSON.stringify(state.read()); expect(metadata).not.toContain("not-durable"); expect(metadata).not.toContain("secret.example"); expect(state.read()[0].file).toBeInstanceOf(File);
    const before = mock.mock.calls.length, restored = create({ persistence: state.persistence }); await restored.initialized;
    expect(mock.mock.calls.length).toBe(before); expect(restored.snapshot()[0]).toMatchObject({ phase: "review", selected: { id: "PN-A" }, ticketReady: true });
    await restored.confirm(id); expect(registrations(mock)).toEqual([{ upload_id: "ticket-1", pn_id: "PN-A", source: "phone" }]);
    expect(mock.mock.calls.filter(([path]) => path === "/api/uploads/sign")).toHaveLength(1);
  });
  it("过期未确认票据要求明确重新上传，原图和选定PN仍保留", async () => {
    const mock = server(), state = memory(), queue = create({ persistence: state.persistence }); const [id] = await queue.addPhotos([photo()]);
    await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review")); await queue.chooseCandidate(id, candidate()); await queue.flush(); queue.dispose(); await queue.flush();
    state.read()[0].ticket!.expires_at = "2000-01-01T00:00:00Z";
    const restored = create({ persistence: state.persistence }); await restored.initialized;
    expect(restored.snapshot()[0]).toMatchObject({ ticketReady: false, expired: true }); await restored.confirm(id); expect(registrations(mock)).toEqual([]);
    restored.retry(id); await waitFor(() => expect(restored.snapshot()[0]).toMatchObject({ phase: "review", ticketReady: true, expired: false }));
    await restored.confirm(id); expect(registrations(mock)[0]).toMatchObject({ upload_id: "ticket-2", pn_id: "PN-A" });
  });
  it("未知登记结果保留固定PN，刷新后即便票据过期也先用原票据确认结果", async () => {
    let attempts = 0; const mock = server((path) => path === "/api/images" && ++attempts === 1 ? json({ detail: "暂不可用" }, 503) : undefined);
    const state = memory(), queue = create({ persistence: state.persistence }); const [id] = await queue.addPhotos([photo()]);
    await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review")); await queue.chooseCandidate(id, candidate()); await queue.confirm(id);
    queue.clearSelection(id); await queue.lookup(id, "PN-WRONG"); queue.remove(id); expect(queue.snapshot()[0].selected?.id).toBe("PN-A");
    await queue.flush(); queue.dispose(); await queue.flush(); state.read()[0].ticket!.expires_at = "2000-01-01T00:00:00Z";
    const restored = create({ persistence: state.persistence }); await restored.initialized; await restored.confirm(id);
    expect(registrations(mock)).toHaveLength(2); expect(registrations(mock)[1]).toEqual(registrations(mock)[0]); expect(restored.snapshot()[0].phase).toBe("complete");
  });
  it("未登记过期410之后重传仍绑定已确认PN", async () => {
    let attempts = 0; const mock = server((path) => path === "/api/images" && ++attempts === 1 ? json({ detail: "已过期" }, 410) : undefined);
    const queue = create(); const [id] = await queue.addPhotos([photo()]); await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review"));
    await queue.chooseCandidate(id, candidate()); await queue.confirm(id); expect(queue.snapshot()[0].ticketReady).toBe(false);
    queue.retry(id); await waitFor(() => expect(queue.snapshot()[0].phase).toBe("complete"));
    expect(registrations(mock).map((input) => input.pn_id)).toEqual(["PN-A", "PN-A"]);
    expect(JSON.parse(String(mock.mock.calls.filter(([path]) => path === "/api/uploads/sign").at(-1)?.[1]?.body)).pn_id).toBe("PN-A");
  });
  it("单张OCR失败仍可手输，另一组不受影响", async () => {
    const mock = server((path, body) => path === "/api/recognize" && body.upload_id === "ticket-1" ? json({ detail: "视觉暂不可用" }, 503) : undefined);
    const queue = create(); const [a] = await queue.addPhotos([photo("a.png"), photo("b.png")]); await waitFor(() => expect(queue.snapshot().every((group) => group.phase === "review")).toBe(true));
    expect(queue.snapshot()[0].error).toBe("视觉暂不可用"); expect(queue.snapshot()[1].candidates).toHaveLength(1);
    await queue.lookup(a, "PN-A"); await queue.confirm(a); expect(registrations(mock)).toHaveLength(1);
  });
  it("离页取消临时网络，迟到OCR不覆盖持久化任务，回来可继续", async () => {
    const stale = deferred<Response>(); let first = true;
    server((path) => path === "/api/recognize" && first ? (first = false, stale.promise) : undefined);
    const state = memory(), queue = create({ persistence: state.persistence }); const [id] = await queue.addPhotos([photo()]);
    await waitFor(() => expect(queue.snapshot()[0].phase).toBe("recognizing")); queue.dispose(); await queue.flush();
    stale.resolve(json({ candidates: [candidate("PN-OLD")] })); await Promise.resolve();
    const restored = create({ persistence: state.persistence }); await restored.initialized;
    expect(restored.snapshot()[0]).toMatchObject({ phase: "paused", candidates: [], ticketReady: true }); restored.retry(id);
    await waitFor(() => expect(restored.snapshot()[0]).toMatchObject({ phase: "review", candidates: [candidate()] }));
  });
  it("每次最多十张，可以继续追加且保留拍照顺序", async () => {
    server(); const queue = create(); await expect(queue.addPhotos(Array.from({ length: 11 }, () => photo()))).rejects.toThrow("最多选择 10");
    await queue.addPhotos(Array.from({ length: 10 }, (_, i) => photo(`${i}.png`))); await queue.addPhotos([photo("10.png")]);
    expect(queue.snapshot().map((group) => group.order)).toEqual(Array.from({ length: 11 }, (_, i) => i));
  });
  it("存储失败明确警告，只保留当前页能力而不伪称可刷新恢复", async () => {
    server(); const onStorageError = vi.fn(); const queue = create({ persistence: { load: async () => [], save: async () => { throw new Error("quota"); }, close: () => {} }, onStorageError });
    await queue.addPhotos([photo()]); await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review"));
    expect(onStorageError).toHaveBeenCalledOnce(); expect(onStorageError.mock.calls[0][0]).toContain("请勿关闭页面");
  });
  it("已完成组移除只清本地，不发删除图片或撤销请求", async () => {
    const mock = server(), queue = create(); const [id] = await queue.addPhotos([photo()]); await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review"));
    await queue.chooseCandidate(id, candidate()); await queue.confirm(id); const before = mock.mock.calls.length; queue.remove(id);
    expect(queue.snapshot()).toEqual([]); expect(mock.mock.calls.length).toBe(before);
  });
  it("新PN并发创建409先查回商品再次核对，不自动登记", async () => {
    let lookups = 0;
    const mock = server((path) => path.startsWith("/api/pn/lookup?") && ++lookups === 1 ? json({ detail: "not found" }, 404) : path === "/api/pn" ? json({ detail: "already exists" }, 409) : undefined);
    const queue = create(); const [id] = await queue.addPhotos([photo()]); await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review"));
    await queue.lookup(id, "PN-NEW"); expect(queue.snapshot()[0].newPn).toBe("PN-NEW");
    await queue.confirm(id); expect(registrations(mock)).toEqual([]); expect(queue.snapshot()[0]).toMatchObject({ phase: "review", selected: { id: "PN-NEW" }, fixed: false });
    await queue.confirm(id); expect(registrations(mock)[0].pn_id).toBe("PN-NEW");
  });
  it("明确确认新PN才创建并把本组原票据登记到返回的商品ID", async () => {
    const mock = server((path) => path.startsWith("/api/pn/lookup?") ? json({ detail: "not found" }, 404) : path === "/api/pn" ? json(product("new-product-id"), 201) : undefined);
    const queue = create(); const [id] = await queue.addPhotos([photo()]); await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review"));
    await queue.lookup(id, "LABEL-NEW"); expect(mock.mock.calls.some(([path]) => path === "/api/pn")).toBe(false);
    await queue.confirm(id);
    expect(JSON.parse(String(mock.mock.calls.find(([path]) => path === "/api/pn")?.[1]?.body))).toEqual({ pn_display: "LABEL-NEW" });
    expect(registrations(mock)).toEqual([{ upload_id: "ticket-1", pn_id: "new-product-id", source: "phone" }]);
  });
  it("新PN创建迟到后不恢复已清除的归属，也不登记图片", async () => {
    const lateCreate = deferred<Response>();
    const mock = server((path) => path.startsWith("/api/pn/lookup?") && path.endsWith("PN-NEW") ? json({ detail: "not found" }, 404) : path === "/api/pn" ? lateCreate.promise : undefined);
    const queue = create(); const [id] = await queue.addPhotos([photo()]); await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review"));
    await queue.lookup(id, "PN-NEW"); const saving = queue.confirm(id); await waitFor(() => expect(queue.snapshot()[0].phase).toBe("saving"));
    queue.clearSelection(id); await queue.lookup(id, "PN-OTHER"); lateCreate.resolve(json(product("PN-NEW"))); await saving;
    expect(queue.snapshot()[0].selected?.id).toBe("PN-OTHER"); expect(registrations(mock)).toEqual([]);
  });
  it("真实cloud_paused响应保持各组票据，恢复识别后仍等人工确认", async () => {
    let paused = true;
    const mock = server((path) => path === "/api/recognize" && paused ? json({ detail: "云服务等待恢复", code: "cloud_paused", reason_code: "debt" }, 503) : undefined);
    const queue = create(); await queue.addPhotos([photo("a.png"), photo("b.png")]);
    await waitFor(() => expect(queue.snapshot().every((group) => group.phase === "waiting_cloud")).toBe(true));
    expect(queue.snapshot().every((group) => group.ticketReady)).toBe(true); paused = false; queue.setCloudPaused(null);
    await waitFor(() => expect(queue.snapshot().every((group) => group.phase === "review")).toBe(true));
    expect(registrations(mock)).toEqual([]); expect(mock.mock.calls.filter(([path]) => path === "/api/uploads/sign")).toHaveLength(2);
  });
  it("恢复读取尚未结束就离页，不用空快照覆盖已有原图任务", async () => {
    const loading = deferred<SavedCaptureGroup[]>();
    const persistence: CapturePersistence = { load: () => loading.promise, save: vi.fn(async () => {}), close: vi.fn() };
    const queue = create({ persistence }); const disposed = queue.dispose();
    loading.resolve([]); await disposed;
    expect(persistence.save).not.toHaveBeenCalled(); expect(persistence.close).toHaveBeenCalledOnce();
    await queue.dispose(); expect(persistence.close).toHaveBeenCalledOnce();
  });
  it("读取持久存储失败后不写空快照或新组，保留原库以供恢复", async () => {
    server(); const persistence: CapturePersistence = { load: async () => { throw new Error("cannot read"); }, save: vi.fn(async () => {}), close: vi.fn() };
    const notice = vi.fn(), queue = create({ persistence, onStorageError: notice }); await queue.initialized;
    await queue.addPhotos([photo()]); await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review")); await queue.flush(); await queue.dispose();
    expect(persistence.save).not.toHaveBeenCalled(); expect(notice).toHaveBeenCalledOnce();
  });
  it("恢复后的手动待继续组不因cloud ready自动启动", async () => {
    const mock = server(), memoryStore = memory(), queue = create({ persistence: memoryStore.persistence }); queue.setCloudPaused("暂停");
    const [id] = await queue.addPhotos([photo()]); await queue.dispose();
    const restored = create({ persistence: memoryStore.persistence }); await restored.initialized;
    restored.setCloudPaused("暂停"); restored.setCloudPaused(null);
    expect(restored.snapshot()[0].phase).toBe("paused"); expect(mock).not.toHaveBeenCalled();
    restored.retry(id); await waitFor(() => expect(restored.snapshot()[0].phase).toBe("review"));
  });
  it("识别物品品类随组保存并恢复，旧记录无品类字段按空值兼容", async () => {
    server((path) => path === "/api/recognize" ? json({
      item_category: "硬盘", category_confidence: 0.88,
      candidates: [{ ...candidate("DISK-1"), match_type: "exact", category_consistency: "consistent" }],
    }) : undefined);
    const state = memory(), queue = create({ persistence: state.persistence });
    const [id] = await queue.addPhotos([photo("disk.png")]);
    await waitFor(() => expect(queue.snapshot()[0].phase).toBe("review"));
    expect(queue.snapshot()[0]).toMatchObject({ itemCategory: "硬盘", categoryConfidence: 0.88 });
    expect(queue.snapshot()[0].candidates[0].category_consistency).toBe("consistent");
    await queue.flush(); queue.dispose(); await queue.flush();
    const persisted = state.read()[0];
    expect(persisted.itemCategory).toBe("硬盘");
    expect(persisted.candidates[0].category_consistency).toBe("consistent");
    const restored = create({ persistence: state.persistence }); await restored.initialized;
    expect(restored.snapshot()[0]).toMatchObject({ itemCategory: "硬盘", categoryConfidence: 0.88 });
    // 旧版本写入的记录没有品类字段：恢复为 null，不报错。
    const legacy = memory([{ id: "legacy", order: 1, name: "old.png", file: photo("old.png"), prepared: null, ticket: null, candidates: [candidate("OLD-1")], selected: null, newPn: null, fixed: false, completed: false, reviewed: true }]);
    const legacyQueue = create({ persistence: legacy.persistence }); await legacyQueue.initialized;
    expect(legacyQueue.snapshot()[0].itemCategory).toBeNull();
    expect(legacyQueue.snapshot()[0].categoryConfidence).toBeNull();
  });
});
