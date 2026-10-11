// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { ApiError } from "../api/client";
import { registerImage, signUpload, uploadToOss, type ImageRegistration, type PnImage, type UploadTicket } from "../api/images";
import type { MatchedPn } from "../api/uploads";
import { PnUploadQueue, type PnUploadItem } from "../uploads/PnUploadQueue";

vi.mock("../api/images", async (original) => ({ ...await original<typeof import("../api/images")>(), signUpload: vi.fn(), uploadToOss: vi.fn(), registerImage: vi.fn() }));
const pnA: MatchedPn = { id: "a", pn_display: "PN-A", pn_norm: "PN-A", brand: null, category_major: null };
const pnB: MatchedPn = { ...pnA, id: "b", pn_display: "PN-B", pn_norm: "PN-B" };
const selected = (name = "任意照片_1.jpg") => ({ file: new File(["photo"], name, { type: "image/jpeg" }), relativePath: name });
const ticket = (id: string): UploadTicket => ({ upload_id: id, method: "POST", url: "https://offline.example", fields: {}, headers: {}, expires_at: "2099-01-01", max_bytes: 20971520 });
const image = (id: string, pnId = "a"): PnImage => ({ id, pn_id: pnId, file_no: 1, filename: "PN-A_1.jpg", url: "https://offline.example/original", thumb_url: "https://offline.example/thumb", width: 100, height: 100, bytes: 5, content_type: "image/jpeg", source: "upload", status: "gallery", sort_order: 0, is_defect: false, thumbnail_status: "ready", created_at: "2026-10-11" });
const queues: PnUploadQueue[] = [];
function create(concurrency = 3) {
  let items: PnUploadItem[] = [];
  const registered = vi.fn();
  const queue = new PnUploadQueue((value) => { items = value; }, registered, concurrency);
  queues.push(queue);
  return { queue, registered, items: () => items };
}
beforeEach(() => {
  let count = 0;
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => `blob:${++count}`); static revokeObjectURL = vi.fn(); });
  vi.mocked(signUpload).mockImplementation(async () => ticket(`ticket-${++count}`));
  vi.mocked(uploadToOss).mockResolvedValue();
  vi.mocked(registerImage).mockImplementation(async (input) => ({ image: image(input.upload_id, input.pn_id), duplicate: false, restored: false, gallery_revision: 1 }));
});
afterEach(() => { queues.splice(0).forEach((queue) => queue.dispose()); vi.unstubAllGlobals(); vi.resetAllMocks(); });

describe("直接拖入 PN 的照片队列", () => {
  it("单次超过10张整批拒绝，10张成功后仍可追加", async () => {
    const state = create();
    const files = Array.from({ length: 11 }, (_, index) => selected(`${index}.jpg`));
    expect(() => state.queue.add(pnA, files)).toThrow("每次最多上传 10 张图片，本次未上传");
    expect(state.items()).toEqual([]);
    expect(signUpload).not.toHaveBeenCalled();
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    state.queue.add(pnA, files.slice(0, 10));
    await waitFor(() => expect(state.registered).toHaveBeenCalledTimes(10));
    state.queue.add(pnA, files.slice(10));
    await waitFor(() => expect(state.registered).toHaveBeenCalledTimes(11));
    expect(state.items()).toHaveLength(11);
  });

  it("立即预览并固定投放PN，不读取文件名归类，最多三个并发且允许连续加入其他PN", async () => {
    const completions: (() => void)[] = [];
    vi.mocked(uploadToOss).mockImplementation((_file, _ticket, _signal, progress) => new Promise<void>((resolve) => { progress?.(43); completions.push(resolve); }));
    const state = create();
    state.queue.add(pnA, [selected("背面.jpg"), selected("侧面.jpg"), selected("PN-B_1.jpg"), selected("第四张.jpg")]);
    state.queue.add(pnB, [selected("PN-A.jpg")]);
    expect(state.items().every((item) => item.previewUrl)).toBe(true);
    await waitFor(() => expect(uploadToOss).toHaveBeenCalledTimes(3));
    expect(state.items().map((item) => item.stage)).toEqual(["uploading", "uploading", "uploading", "queued", "queued"]);
    expect(state.items()[0].progress).toBe(43);
    completions.splice(0).forEach((resolve) => resolve());
    await waitFor(() => expect(uploadToOss).toHaveBeenCalledTimes(5));
    completions.splice(0).forEach((resolve) => resolve());
    await waitFor(() => expect(state.items().every((item) => item.stage === "done")).toBe(true));
    expect(vi.mocked(signUpload).mock.calls.map(([input]) => input.pn_id)).toEqual(["a", "a", "a", "a", "b"]);
    expect(vi.mocked(registerImage).mock.calls.map(([input]) => input.pn_id)).toEqual(["a", "a", "a", "a", "b"]);
    expect(state.registered).toHaveBeenCalledTimes(5);
  });

  it("云端归档响应丢失时只重试原票据，成功后显示PN文件名且OSS图加载后释放预览", async () => {
    const state = create();
    vi.mocked(registerImage).mockRejectedValueOnce(new ApiError(502, "云端暂时未完成"));
    const [id] = state.queue.add(pnA, [selected()]);
    await waitFor(() => expect(state.items()[0].stage).toBe("failed"));
    expect(state.items()[0]).toMatchObject({ uploaded: true, retryable: true });
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    state.queue.retry(id);
    await waitFor(() => expect(state.items()[0].stage).toBe("done"));
    expect(signUpload).toHaveBeenCalledOnce(); expect(uploadToOss).toHaveBeenCalledOnce();
    expect(vi.mocked(registerImage).mock.calls[0][0]).toEqual(vi.mocked(registerImage).mock.calls[1][0]);
    expect(state.items()[0].image?.filename).toBe("PN-A_1.jpg");
    state.queue.previewLoaded(id);
    expect(URL.revokeObjectURL).toHaveBeenCalledOnce();
  });

  it("取消上传中与等待中的照片不会挂图，其他PN队列继续", async () => {
    let aborted = false;
    vi.mocked(uploadToOss).mockImplementationOnce((_file, _ticket, signal) => new Promise((_resolve, reject) => signal?.addEventListener("abort", () => { aborted = true; reject(new DOMException("取消", "AbortError")); })));
    const state = create(1);
    const [first, second] = state.queue.add(pnA, [selected("1.jpg"), selected("2.jpg")]);
    state.queue.add(pnB, [selected("3.jpg")]);
    await waitFor(() => expect(state.items()[0].stage).toBe("uploading"));
    state.queue.cancel(second); state.queue.cancel(first);
    await waitFor(() => expect(state.items()[2].stage).toBe("done"));
    expect(aborted).toBe(true);
    expect(state.items().map((item) => item.stage)).toEqual(["cancelled", "cancelled", "done"]);
    expect(registerImage).toHaveBeenCalledOnce();
    expect(vi.mocked(registerImage).mock.calls[0][0].pn_id).toBe("b");
  });

  it("归档开始后取消不会误报已删除；重复图合并一张并保留其他PN的图", async () => {
    let finish!: (value: ImageRegistration) => void;
    vi.mocked(registerImage).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    const state = create(1);
    const [id] = state.queue.add(pnA, [selected()]);
    await waitFor(() => expect(state.items()[0].stage).toBe("registering"));
    state.queue.cancel(id);
    expect(state.items()[0].stage).toBe("registering");
    finish({ image: image("same"), duplicate: false, restored: false, gallery_revision: 1 });
    await waitFor(() => expect(state.items()[0].stage).toBe("done"));
    vi.mocked(registerImage).mockResolvedValueOnce({ image: image("same"), duplicate: true, restored: false, gallery_revision: 1 });
    state.queue.add(pnA, [selected("又一张.jpg")]);
    await waitFor(() => expect(state.items()).toHaveLength(1));
    expect(state.items()[0].stage).toBe("duplicate");
    expect(URL.revokeObjectURL).toHaveBeenCalledOnce();
  });

  it("坏文件不上传，永久验证错误要求重新选择，离开页面中断并释放全部预览", async () => {
    const state = create();
    const bad = { file: new File(["txt"], "bad.txt", { type: "text/plain" }), relativePath: "bad.txt" };
    vi.mocked(registerImage).mockRejectedValue(new ApiError(422, "图片内容无效"));
    state.queue.add(pnA, [bad, selected()]);
    await waitFor(() => expect(state.items()[1].stage).toBe("failed"));
    expect(state.items().every((item) => !item.retryable)).toBe(true);
    expect(signUpload).toHaveBeenCalledOnce();
    state.queue.dispose();
    expect(URL.revokeObjectURL).toHaveBeenCalledOnce();
  });
});
