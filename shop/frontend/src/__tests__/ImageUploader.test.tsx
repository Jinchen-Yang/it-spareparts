// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import ImageUploader from "../components/ImageUploader";
import { uploadResumable, cancelResumable, type ResumableUploadOptions } from "../api/resumable";
import type { ImageRegistration } from "../api/images";

vi.mock("../api/resumable", async (original) => ({ ...await original<typeof import("../api/resumable")>(), uploadResumable: vi.fn(), cancelResumable: vi.fn() }));
// 归档结果常为缩略图 pending，队列轮询经 ../api 的 getPn 回读；测试固定为无图，避免打到真实网络层。
vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), getPn: vi.fn(async () => ({ images: [] })) }));
const pn = { id: "a", pn_display: "PN-A", pn_norm: "PN-A", brand: null, category_major: null };
const result = (options: ResumableUploadOptions): ImageRegistration => ({ image: { id: options.state!.clientRequestId, pn_id: options.pnId, filename: "已归档.jpg", thumbnail_status: "pending", thumb_url: null } as ImageRegistration["image"], duplicate: false, restored: false, gallery_revision: 1 });
const files = (count = 1) => Array.from({ length: count }, (_, i) => new File(["picture"], `照片${i}.jpg`, { type: "image/jpeg" }));
const select = (count = 1) => fireEvent.change(screen.getByLabelText("选择上传图片"), { target: { files: files(count) } });
beforeEach(() => {
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:local"); static revokeObjectURL = vi.fn(); });
  vi.mocked(uploadResumable).mockImplementation(async (_file, options) => result(options));
  vi.mocked(cancelResumable).mockResolvedValue();
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetAllMocks(); });

it("归档失败后重试同一会话，保持固定PN及瑕疵标记", async () => {
  vi.mocked(uploadResumable).mockImplementationOnce(async (_file, options) => { await options.onState?.({ ...options.state!, uploadId: "same-session" }); options.onStage?.("registering"); throw new Error("归档暂时失败"); });
  const registered = vi.fn(); render(<ImageUploader pnId="a" pn={pn} isDefect onRegistered={registered} />);
  select(); await screen.findByText("已上传，归档待重试");
  fireEvent.click(screen.getByRole("button", { name: "重试 PN-A 照片0.jpg" }));
  await waitFor(() => expect(registered).toHaveBeenCalledOnce());
  expect(vi.mocked(uploadResumable).mock.calls[1][1]).toMatchObject({ pnId: "a", isDefect: true, state: { uploadId: "same-session" } });
});
it("11张整批拒绝，10张可追加，成功后使用已有缩略图", async () => {
  vi.mocked(uploadResumable).mockImplementation(async (_file, options) => { const registered = result(options); return { ...registered, image: { ...registered.image, thumbnail_status: "ready", thumb_url: "https://offline.example/thumb" } }; });
  const registered = vi.fn(); render(<ImageUploader pnId="a" pn={pn} onRegistered={registered} />);
  select(11); expect(screen.getByRole("alert").textContent).toContain("本次未上传"); expect(uploadResumable).not.toHaveBeenCalled();
  select(10); await waitFor(() => expect(registered).toHaveBeenCalledTimes(10));
  expect(screen.getAllByRole("img")).toHaveLength(10);
  expect(screen.getAllByRole("img").every((image) => image.getAttribute("src") === "https://offline.example/thumb")).toBe(true);
  select(); await waitFor(() => expect(registered).toHaveBeenCalledTimes(11));
  expect(screen.queryByRole("alert")).toBeNull();
});
it("切换详情PN不停止旧任务或改挂照片，卸载所属队列才中止", async () => {
  const signals: AbortSignal[] = []; const finishes: (() => void)[] = [];
  vi.mocked(uploadResumable).mockImplementation((_file, options) => {
    options.onStage?.("uploading"); signals.push(options.signal!);
    return new Promise((resolve, reject) => { finishes.push(() => resolve(result(options))); options.signal?.addEventListener("abort", () => reject(new DOMException("暂停", "AbortError"))); });
  });
  const view = render(<ImageUploader pnId="a" pn={pn} onRegistered={vi.fn()} />);
  select(); await waitFor(() => expect(signals).toHaveLength(1));
  view.rerender(<ImageUploader pnId="b" pn={{ ...pn, id: "b", pn_display: "PN-B" }} onRegistered={vi.fn()} />);
  select(); await waitFor(() => expect(signals).toHaveLength(2)); expect(signals[0].aborted).toBe(false);
  expect(vi.mocked(uploadResumable).mock.calls.map(([, options]) => options.pnId)).toEqual(["a", "b"]);
  await act(async () => finishes[0]());
  view.unmount(); expect(signals[1].aborted).toBe(true);
});
