// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { ApiError } from "../api/client";
import { uploadResumable, cancelResumable, ResumableUploadError, type ResumableSession, type ResumableUploadOptions } from "../api/resumable";
import { getInbox, type InboxItem } from "../api/inbox";
import type { ImageRegistration, PnImage } from "../api/images";
import { PnUploadQueue, type PnUploadItem, type QueueOptions } from "../uploads/PnUploadQueue";
import type { SavedUpload } from "../uploads/uploadPersistence";

vi.mock("../api/resumable", async (original) => ({ ...await original<typeof import("../api/resumable")>(), uploadResumable: vi.fn(), cancelResumable: vi.fn() }));
// 生产路径的收件箱回读默认走真实 getInbox；这里替换为替身，验证不传 options.readInbox 时的回退。
vi.mock("../api/inbox", async (original) => ({ ...await original<typeof import("../api/inbox")>(), getInbox: vi.fn() }));
const pn = (id = "A") => ({ id, pn_display: `PN-${id}`, pn_norm: `PN-${id}`, brand: null, category_major: null });
const selected = (name = "普通背面.jpg", bytes = 1000) => ({ file: new File([new Uint8Array(bytes)], name, { type: "image/jpeg" }), relativePath: name });
const result = (id: string, pnId = "A"): ImageRegistration => ({ image: { id, pn_id: pnId, file_no: 1, filename: `PN-${pnId}_1.jpg`, url: "https://offline.example/original", thumb_url: "https://offline.example/thumb", width: 100, height: 100, bytes: 1000, content_type: "image/jpeg", source: "upload", status: "gallery", sort_order: 0, is_defect: false, thumbnail_status: "ready", created_at: "2026-10-11" } as PnImage, duplicate: false, restored: false, gallery_revision: 1 });
const queues: PnUploadQueue[] = [];
function create(options: QueueOptions = {}, concurrency = 3) {
  let items: PnUploadItem[] = [];
  const registered = vi.fn();
  const queue = new PnUploadQueue((value) => { items = value; }, registered, concurrency, options);
  queues.push(queue);
  return { queue, registered, items: () => items };
}
function pendingUpload(_file: File, options: ResumableUploadOptions) {
  options.onStage?.("uploading");
  return new Promise<ImageRegistration>((_resolve, reject) => options.signal?.addEventListener("abort", () => reject(new DOMException("暂停", "AbortError")), { once: true }));
}
it("欠费等待不丢会话和文件，恢复沿原会话继续且不恢复人工暂停项", async () => {
  const persistence = { load: vi.fn(async () => []), save: vi.fn(async (_items: SavedUpload[]) => {}), close: vi.fn() };
  vi.mocked(uploadResumable).mockImplementationOnce(async (_file, options) => {
    await options.onState?.({ ...options.state!, uploadId: "cloud-wait-session" });
    options.onStage?.("registering");
    throw new ApiError(503, "云账号欠费，等待恢复", { code: "cloud_paused", reason_code: "debt" });
  });
  const state = create({ persistence }, 1);
  await state.queue.initialized;
  const [a] = state.queue.add(pn("A"), [selected("a.jpg")]);
  const [b] = state.queue.add(pn("B"), [selected("b.jpg")]);
  await waitFor(() => expect(state.items().map((item) => item.stage)).toEqual(["waiting_cloud", "waiting_cloud"]));
  const [c] = state.queue.add(pn("C"), [selected("c.jpg")]);
  state.queue.pause(b);
  await state.queue.flush();
  expect(vi.mocked(uploadResumable)).toHaveBeenCalledTimes(1);
  expect(persistence.save.mock.calls.at(-1)?.[0]).toHaveLength(3);
  expect(persistence.save.mock.calls.at(-1)?.[0].find((item) => item.id === a)?.state.uploadId).toBe("cloud-wait-session");
  expect(state.items().every((item) => !!item.previewUrl)).toBe(true);
  state.queue.setCloudServicePaused(null);
  await waitFor(() => expect(state.registered).toHaveBeenCalledTimes(2));
  expect(state.items().find((item) => item.id === c)?.stage).toBe("done");
  expect(state.items().find((item) => item.id === b)?.stage).toBe("paused");
  const calls = vi.mocked(uploadResumable).mock.calls;
  expect(calls.map(([, options]) => options.pnId).sort()).toEqual(["A", "A", "C"]);
  const resumed = calls.filter(([, options]) => options.pnId === "A")[1][1];
  expect(resumed.state?.uploadId).toBe("cloud-wait-session");
  expect(resumed.state?.clientRequestId).toBe(calls[0][1].state?.clientRequestId);
  expect(state.items().filter((item) => item.stage === "failed")).toHaveLength(0);
});

it("普通503只标记该文件失败，不错误暂停其他商品", async () => {
  vi.mocked(uploadResumable).mockRejectedValueOnce(new ApiError(503, "普通存储错误", { code: "other_error" }));
  const state = create({}, 1);
  state.queue.add(pn("A"), [selected("a.jpg")]); state.queue.add(pn("B"), [selected("b.jpg")]);
  await waitFor(() => expect(state.items().map((item) => item.stage)).toEqual(["failed", "done"]));
  expect(state.items()[0].retryable).toBe(true);
});

it("云暂停时贴码照明确报等待错误，不永久占住上传槽", async () => {
  const state = create(); state.queue.setCloudServicePaused("等待云服务恢复");
  await expect(state.queue.acquireUploadSlot(new AbortController().signal)).rejects.toMatchObject({ status: 503, detail: { code: "cloud_paused" } });
  state.queue.setCloudServicePaused(null);
  const release = await state.queue.acquireUploadSlot(new AbortController().signal); release();
  state.queue.add(pn(), [selected()]);
  await waitFor(() => expect(state.registered).toHaveBeenCalledTimes(1));
});
beforeEach(() => {
  let id = 0;
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => `blob:${++id}`); static revokeObjectURL = vi.fn(); });
  vi.mocked(uploadResumable).mockImplementation(async (file, options) => {
    options.onStage?.("signing"); await options.onState?.({ ...options.state!, uploadId: options.state?.uploadId || `upload-${++id}` });
    options.onStage?.("uploading"); options.onProgress?.({ loaded: file.size, total: file.size });
    options.onStage?.("registering"); return result(`image-${id}`, options.pnId);
  });
  vi.mocked(cancelResumable).mockResolvedValue();
});
afterEach(() => { queues.splice(0).forEach((queue) => queue.dispose()); vi.useRealTimers(); vi.unstubAllGlobals(); vi.resetAllMocks(); });

describe("认证用户级上传队列", () => {
  it("单次11张整批拒绝，10张成功后可以继续追加", async () => {
    const state = create();
    const files = Array.from({ length: 11 }, (_, index) => selected(`${index}.jpg`));
    expect(() => state.queue.add(pn(), files)).toThrow("每次最多上传 10 张");
    expect(uploadResumable).not.toHaveBeenCalled(); expect(URL.createObjectURL).not.toHaveBeenCalled();
    state.queue.add(pn(), files.slice(0, 10)); state.queue.add(pn(), files.slice(10));
    await waitFor(() => expect(state.registered).toHaveBeenCalledTimes(11));
    expect(state.items()).toHaveLength(11);
  });

  it("120张/ABC多轮加入仍只有3个文件槽、固定PN、全部完成无丢项", async () => {
    let active = 0, maxActive = 0;
    const completes: (() => void)[] = [];
    vi.mocked(uploadResumable).mockImplementation((file, options) => {
      active += 1; maxActive = Math.max(maxActive, active); options.onStage?.("uploading");
      return new Promise((resolve) => completes.push(() => { active -= 1; resolve(result(file.name, options.pnId)); }));
    });
    const state = create();
    for (let batch = 0; batch < 12; batch++) state.queue.add(pn("ABC"[batch % 3]), Array.from({ length: 10 }, (_, index) => selected(`C-${batch}-${index}.jpg`)));
    await waitFor(() => expect(completes).toHaveLength(3));
    while (state.registered.mock.calls.length < 120) {
      completes.splice(0).forEach((done) => done());
      await new Promise((resolve) => setTimeout(resolve, 0));
    }
    expect(maxActive).toBe(3); expect(active).toBe(0);
    expect(state.items()).toHaveLength(120); expect(state.items().every((item) => item.stage === "done")).toBe(true);
    expect(state.items().every((item) => item.previewUrl === undefined)).toBe(true);
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(120);
    expect(vi.mocked(uploadResumable).mock.calls.filter(([, options]) => options.pnId === "A")).toHaveLength(40);
    expect(new Set(vi.mocked(uploadResumable).mock.calls.map(([, options]) => options.state?.clientRequestId)).size).toBe(120);
  });

  it.each([false, true])("归档成功或已有同图（duplicate=%s）立即释放原图Blob，无需等待缩略图加载", async (duplicate) => {
    vi.mocked(uploadResumable).mockImplementation(async (_file, options) => ({ ...result("registered", options.pnId), duplicate, image: { ...result("registered", options.pnId).image, thumb_url: null, thumbnail_status: "pending" } }));
    const state = create(); state.queue.add(pn(), [selected()]);
    const preview = state.items()[0].previewUrl;
    expect(preview).toBeTruthy();
    await waitFor(() => expect(state.items()[0].stage).toBe(duplicate ? "duplicate" : "done"));
    expect(state.items()[0].previewUrl).toBeUndefined();
    expect(URL.revokeObjectURL).toHaveBeenCalledExactlyOnceWith(preview);
    state.queue.clearFinished(); state.queue.dispose();
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(1);
  });

  it("缩略图仍在处理时队列自身限时回读，就绪后更新条目并停止轮询", async () => {
    vi.mocked(uploadResumable).mockImplementation(async (_file, options) => ({ ...result("polling", options.pnId), image: { ...result("polling", options.pnId).image, thumb_url: null, thumbnail_status: "pending" } }));
    let ready = false;
    const fetchPnImages = vi.fn(async (): Promise<PnImage[]> => [ready
      ? { ...result("polling", "A").image, thumbnail_status: "ready", thumb_url: "https://offline.example/thumb-ready" }
      : { ...result("polling", "A").image, thumb_url: null, thumbnail_status: "pending" }]);
    const state = create({ fetchPnImages, thumbnailPollMs: 20 });
    state.queue.add(pn("A"), [selected()]);
    await waitFor(() => expect(state.items()[0].stage).toBe("done"));
    expect(state.items()[0].image?.thumbnail_status).toBe("pending");
    expect(state.items()[0].previewUrl).toBeUndefined();
    await waitFor(() => expect(fetchPnImages.mock.calls.length).toBeGreaterThanOrEqual(2));
    ready = true;
    await waitFor(() => expect(state.items()[0].image?.thumb_url).toBe("https://offline.example/thumb-ready"));
    const calls = fetchPnImages.mock.calls.length;
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(fetchPnImages.mock.calls.length).toBeLessThanOrEqual(calls + 1);
  });

  it("单次回读失败不中止轮询，下一轮就绪即更新", async () => {
    vi.mocked(uploadResumable).mockImplementation(async (_file, options) => ({ ...result("polling", options.pnId), image: { ...result("polling", options.pnId).image, thumb_url: null, thumbnail_status: "pending" } }));
    const fetchPnImages = vi.fn((_pnId: string): Promise<PnImage[]> => fetchPnImages.mock.calls.length === 1
      ? Promise.reject(new Error("暂时无法读取"))
      : Promise.resolve([{ ...result("polling", "A").image, thumbnail_status: "ready", thumb_url: "https://offline.example/thumb-ready" }]));
    const state = create({ fetchPnImages, thumbnailPollMs: 5 });
    state.queue.add(pn("A"), [selected()]);
    await waitFor(() => expect(state.items()[0].image?.thumb_url).toBe("https://offline.example/thumb-ready"));
    expect(fetchPnImages).toHaveBeenCalledTimes(2);
  });

  it("dispose 中止缩略图轮询，不再回读", async () => {
    vi.mocked(uploadResumable).mockImplementation(async (_file, options) => ({ ...result("polling", options.pnId), image: { ...result("polling", options.pnId).image, thumb_url: null, thumbnail_status: "pending" } }));
    const fetchPnImages = vi.fn(async (_pnId: string): Promise<PnImage[]> => [{ ...result("polling", "A").image, thumb_url: null, thumbnail_status: "pending" }]);
    const state = create({ fetchPnImages, thumbnailPollMs: 5 });
    state.queue.add(pn("A"), [selected()]);
    await waitFor(() => expect(fetchPnImages.mock.calls.length).toBeGreaterThanOrEqual(1));
    state.queue.dispose();
    const calls = fetchPnImages.mock.calls.length;
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(fetchPnImages.mock.calls.length).toBe(calls);
  });

  it("同一PN多张共享一次缩略图轮询；轮数封顶后不再增长（每张登记各有完整预算）", async () => {
    vi.mocked(uploadResumable).mockImplementation(async (_file, options) => ({ ...result("polling", options.pnId), image: { ...result("polling", options.pnId).image, thumb_url: null, thumbnail_status: "pending" } }));
    const fetchPnImages = vi.fn(async (_pnId: string): Promise<PnImage[]> => []);
    const state = create({ fetchPnImages, thumbnailPollMs: 1 });
    state.queue.add(pn("A"), [selected("a.jpg"), selected("b.jpg")]);
    await waitFor(() => expect(state.items().every((item) => item.stage === "done")).toBe(true));
    await waitFor(() => expect(fetchPnImages.mock.calls.length).toBeGreaterThanOrEqual(12));
    const calls = fetchPnImages.mock.calls.length;
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(fetchPnImages.mock.calls.length).toBe(calls);
    expect(calls).toBeLessThanOrEqual(13); // 两张并发登记共享一次轮询，至多续期一次
    expect(fetchPnImages.mock.calls.every(([pnId]) => pnId === "A")).toBe(true);
    expect(state.items().every((item) => item.stage === "done")).toBe(true);
  });

  it("共享收件箱收妥但缩略图未生成时，按收据限时回读补齐队列预览", async () => {
    const receipt = (thumb_url: string | null): InboxItem => ({ id: "inbox-1", upload_id: "u1", group_id: "g1", source: "phone", filename: "贴码.jpg", status: "ready", revision: 1, processing_stage: null, task_status: null, created_at: "2026-10-12", updated_at: "2026-10-12", uploaded_by: { id: "u", username: "拍照员" }, bytes: 100, candidates: [], recognition_status: "pending", thumb_url } as InboxItem);
    let ready = false;
    vi.mocked(getInbox).mockImplementation(async () => receipt(ready ? "https://offline.example/inbox-thumb" : null));
    // 不传 options.readInbox，走生产默认的 getInbox 回退。
    const state = create({ intakeTransport: vi.fn(async () => ({ upload_id: "u1" } as ResumableSession)), receive: vi.fn(async () => receipt(null)), thumbnailPollMs: 20 });
    state.queue.add(pn("A"), [selected()], { intake: { groupId: "g1", recognize: false } });
    await waitFor(() => expect(state.items()[0].stage).toBe("done"));
    expect(state.items()[0].previewUrl).toBeUndefined();
    expect(state.items()[0].inbox?.thumb_url ?? null).toBeNull();
    await waitFor(() => expect(vi.mocked(getInbox).mock.calls.length).toBeGreaterThanOrEqual(2));
    ready = true;
    await waitFor(() => expect(state.items()[0].inbox?.thumb_url).toBe("https://offline.example/inbox-thumb"));
  });

  it("同PN后续上传为在途轮询续期，不因剩余轮数耗尽而失去覆盖", async () => {
    vi.mocked(uploadResumable).mockImplementation(async (_file, options) => ({ ...result("polling", options.pnId), image: { ...result("polling", options.pnId).image, thumb_url: null, thumbnail_status: "pending" } }));
    const fetchPnImages = vi.fn(async (_pnId: string): Promise<PnImage[]> => []);
    const state = create({ fetchPnImages, thumbnailPollMs: 5 });
    state.queue.add(pn("A"), [selected("a.jpg")]);
    await waitFor(() => expect(fetchPnImages.mock.calls.length).toBeGreaterThanOrEqual(2));
    state.queue.add(pn("A"), [selected("b.jpg")]);
    await waitFor(() => expect(fetchPnImages.mock.calls.length).toBeGreaterThan(12));
  });

  it("旧图就绪与同PN新图登记在同轮完成，过期的停止结果不能结束新图轮询", async () => {
    let firstRead!: (images: PnImage[]) => void;
    let secondUpload!: (value: ImageRegistration) => void;
    const pending = (id: string): ImageRegistration => ({ ...result(id, "A"), image: { ...result(id, "A").image, thumb_url: null, thumbnail_status: "pending" } });
    let secondReady = false;
    vi.mocked(uploadResumable).mockImplementation((file) => file.name === "a.jpg"
      ? Promise.resolve(pending("first"))
      : new Promise((resolve) => { secondUpload = resolve; }));
    const fetchPnImages = vi.fn((_pn: string): Promise<PnImage[]> => fetchPnImages.mock.calls.length === 1
      ? new Promise((resolve) => { firstRead = resolve; })
      : Promise.resolve([result("first", "A").image, secondReady ? result("second", "A").image : pending("second").image]));
    const state = create({ fetchPnImages, thumbnailPollMs: 5 });
    state.queue.add(pn("A"), [selected("a.jpg")]);
    await waitFor(() => expect(fetchPnImages).toHaveBeenCalledTimes(1));
    state.queue.add(pn("A"), [selected("b.jpg")]);
    await waitFor(() => expect(typeof secondUpload).toBe("function"));
    // 同步释放两个在途响应，确定性覆盖旧 step 返回 false 与新登记之间的微任务交接。
    firstRead([result("first", "A").image]);
    secondUpload(pending("second"));
    await waitFor(() => expect(state.items().every((item) => item.stage === "done")).toBe(true));
    await waitFor(() => expect(fetchPnImages.mock.calls.length).toBeGreaterThanOrEqual(2));
    secondReady = true;
    await waitFor(() => expect(state.items().find((item) => item.image?.id === "second")?.image?.thumbnail_status).toBe("ready"));
    const calls = fetchPnImages.mock.calls.length;
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(fetchPnImages).toHaveBeenCalledTimes(calls);
  });

  it("暂停立刻继续必须等旧传输收尾，不并行启动同一文件且保留原会话", async () => {
    let releaseAbort!: () => void;
    vi.mocked(uploadResumable).mockImplementationOnce(async (_file, options) => {
      await options.onState?.({ ...options.state!, uploadId: "same-session" }); options.onStage?.("uploading");
      return new Promise((_resolve, reject) => { releaseAbort = () => reject(new DOMException("暂停", "AbortError")); });
    });
    const state = create({}, 1), [id] = state.queue.add(pn(), [selected()]);
    await waitFor(() => expect(state.items()[0].stage).toBe("uploading"));
    const preview = state.items()[0].previewUrl;
    state.queue.pause(id); expect(state.items()[0].stage).toBe("paused");
    expect(state.items()[0].previewUrl).toBe(preview); expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    state.queue.resume(id);
    await Promise.resolve(); expect(uploadResumable).toHaveBeenCalledOnce();
    releaseAbort(); await waitFor(() => expect(state.items()[0].stage).toBe("done"));
    expect(vi.mocked(uploadResumable).mock.calls[1][1].state?.uploadId).toBe("same-session");
    expect(cancelResumable).not.toHaveBeenCalled();
  });

  it("全部暂停后新增任务保持暂停，继续后所有PN使用同一限流", async () => {
    vi.mocked(uploadResumable).mockImplementation(pendingUpload);
    const state = create(); state.queue.add(pn(), [selected(), selected(), selected()]);
    await waitFor(() => expect(uploadResumable).toHaveBeenCalledTimes(3));
    state.queue.pauseAll(); state.queue.add(pn("B"), [selected()]);
    expect(state.items().every((item) => item.stage === "paused")).toBe(true);
    await Promise.resolve(); state.queue.resumeAll();
    await waitFor(() => expect(uploadResumable).toHaveBeenCalledTimes(6));
    expect(state.items().filter((item) => item.stage === "uploading")).toHaveLength(3);
  });

  it("未确认PN的贴码上传与商品队列共享3个槽，等待时可取消", async () => {
    const state = create();
    const leases = await Promise.all(Array.from({ length: 3 }, () => state.queue.acquireUploadSlot(new AbortController().signal)));
    state.queue.add(pn(), [selected()]); await Promise.resolve(); expect(uploadResumable).not.toHaveBeenCalled();
    const cancelled = new AbortController();
    const waiting = state.queue.acquireUploadSlot(cancelled.signal);
    cancelled.abort(); await expect(waiting).rejects.toMatchObject({ name: "AbortError" });
    leases[0](); await waitFor(() => expect(state.items()[0].stage).toBe("done"));
    leases[1](); leases[2](); leases[0]();
  });

  it("网络失败可续原会话，过期必须明确重新上传换幂等键", async () => {
    vi.mocked(uploadResumable).mockImplementationOnce(async (_file, options) => { await options.onState?.({ ...options.state!, uploadId: "retained" }); throw new ApiError(502, "临时断网"); });
    const state = create(), [id] = state.queue.add(pn(), [selected()]);
    await waitFor(() => expect(state.items()[0].stage).toBe("failed"));
    expect(state.items()[0].previewUrl).toBeTruthy(); expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    vi.mocked(uploadResumable).mockRejectedValueOnce(new ResumableUploadError("expired", "已过期", true));
    state.queue.retry(id); await waitFor(() => expect(state.items()[0].restartRequired).toBe(true));
    expect(vi.mocked(uploadResumable).mock.calls[1][1].state?.uploadId).toBe("retained");
    state.queue.retry(id); expect(uploadResumable).toHaveBeenCalledTimes(2);
    state.queue.restart(id); await waitFor(() => expect(state.items()[0].stage).toBe("done"));
    expect(vi.mocked(uploadResumable).mock.calls[2][1].state?.clientRequestId).not.toBe(vi.mocked(uploadResumable).mock.calls[0][1].state?.clientRequestId);
  });

  it("超时释放槽位并保留续传状态，后续任务继续执行", async () => {
    vi.useFakeTimers(); vi.mocked(uploadResumable).mockImplementationOnce(pendingUpload);
    const state = create({ timeoutMs: 500 }, 1); state.queue.add(pn(), [selected(), selected("second.jpg")]);
    await vi.advanceTimersByTimeAsync(510);
    expect(state.items()[0]).toMatchObject({ stage: "failed", retryable: true });
    expect(state.items()[0].error).toContain("长时间没有响应");
    expect(state.items()[1].stage).toBe("done");
  });

  it("速度与ETA按实际字节计算，空闲时归零；进度通知节流但终态立即", async () => {
    vi.useFakeTimers(); let progress!: NonNullable<ResumableUploadOptions["onProgress"]>;
    vi.mocked(uploadResumable).mockImplementation((file, options) => { progress = options.onProgress!; return pendingUpload(file, options); });
    const state = create(); state.queue.add(pn(), [selected()]); await vi.advanceTimersByTimeAsync(0);
    progress({ loaded: 0, total: 1000 });
    await vi.advanceTimersByTimeAsync(1000); progress({ loaded: 250, total: 1000 }); await vi.advanceTimersByTimeAsync(250);
    expect(state.items()[0]).toMatchObject({ bytes: 250, speed: 250, eta: 3, progress: 25 });
    await vi.advanceTimersByTimeAsync(4000); state.queue.tick(); expect(state.items()[0].speed).toBe(0);
    state.queue.pauseAll(); expect(state.items()[0].stage).toBe("paused");
  });

  it("刷新恢复File和完整会话，默认暂停；用户继续后复用同一uploadId", async () => {
    const file = selected().file;
    const saved: SavedUpload = { id: 7, pn: pn(), file, source: "upload", isDefect: false, prepare: false, prepared: false, state: { clientRequestId: "same-request", uploadId: "old-session", fingerprint: { name: file.name, size: file.size, type: file.type, lastModified: file.lastModified, sha256: "abc" } } };
    const persistence = { load: vi.fn(async () => [saved]), save: vi.fn(async () => {}), close: vi.fn() };
    const state = create({ persistence }); await state.queue.initialized;
    expect(state.items()[0]).toMatchObject({ id: 7, stage: "paused" }); expect(uploadResumable).not.toHaveBeenCalled();
    state.queue.resume(7); await waitFor(() => expect(state.items()[0].stage).toBe("done")); await state.queue.flush();
    expect(vi.mocked(uploadResumable).mock.calls[0][1].state).toEqual(saved.state);
    expect(persistence.save).toHaveBeenLastCalledWith([]);
  });

  it("大量连续入队合并持久化快照，不为每张图片积压一次整队列写入", async () => {
    const persistence = { load: vi.fn(async () => [] as SavedUpload[]), save: vi.fn(async (_items: SavedUpload[]) => {}), close: vi.fn() };
    const state = create({ persistence }); await state.queue.initialized; state.queue.pauseAll(); persistence.save.mockClear();
    let release!: () => void;
    persistence.save.mockImplementationOnce(() => new Promise<void>((resolve) => { release = resolve; }));
    for (let batch = 0; batch < 12; batch++) state.queue.add(pn(), Array.from({ length: 10 }, () => selected()));
    expect(persistence.save).toHaveBeenCalledOnce();
    release(); await state.queue.flush();
    expect(persistence.save.mock.calls.length).toBeLessThanOrEqual(3);
    expect(persistence.save.mock.calls[persistence.save.mock.calls.length - 1]?.[0]).toHaveLength(120);
    expect(uploadResumable).not.toHaveBeenCalled();
  });

  it("存储权限失败明确提示且本会话仍可上传；取消才清理云端", async () => {
    const notice = vi.fn();
    vi.mocked(uploadResumable).mockImplementation(pendingUpload);
    const state = create({ persistence: { load: async () => { throw new Error("quota"); }, save: vi.fn(), close: vi.fn() }, onStorageError: notice });
    await state.queue.initialized; expect(notice.mock.calls[0][0]).toContain("刷新或关闭后需重新选择");
    const [id] = state.queue.add(pn(), [selected()]); await waitFor(() => expect(state.items()[0].stage).toBe("uploading"));
    state.queue.cancel(id); expect(state.items()[0].stage).toBe("cancelled"); expect(cancelResumable).toHaveBeenCalledOnce();
  });
});
