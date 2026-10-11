// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import ProductListPage from "../pages/ProductListPage";
import { uploadResumable, type ResumableUploadOptions } from "../api/resumable";
import type { ImageRegistration, PnImage } from "../api/images";
import { PnUploadStrip } from "../components/PnDropUpload";
import type { PnUploadItem } from "../uploads/PnUploadQueue";
vi.mock("../api/resumable", async (original) => ({ ...await original<typeof import("../api/resumable")>(), uploadResumable: vi.fn(), cancelResumable: vi.fn() }));
const pn = (id: string) => ({ id, pn_display: `PN-${id}`, pn_norm: `PN-${id}`, brand: "测试品牌", category_major: null, category_minor: null, fill_status: "pending", has_image: false, main_image: null, skus: [{ grade: "good", qty_on_hand: 5 }, { grade: "bad", qty_on_hand: 2 }] });
const registration = (options: ResumableUploadOptions): ImageRegistration => ({ image: { id: options.state!.clientRequestId, pn_id: options.pnId, filename: `PN-${options.pnId}_1.jpg`, thumb_url: null, thumbnail_status: "pending" } as PnImage, duplicate: false, restored: false, gallery_revision: 1 });
const files = (n: number) => Array.from({ length: n }, (_, i) => new File(["photo"], `PN-B_${i}.jpg`, { type: "image/jpeg" }));
const transfer = (n = 1) => ({ types: ["Files"], items: [], files: files(n) });
function page(mobile = false) { return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter><ProductListPage mobile={mobile} /></MemoryRouter></ConfigProvider>); }
beforeEach(() => {
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:offline"); static revokeObjectURL = vi.fn(); });
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ items: [pn("A"), pn("B")], total: 2 }), { headers: { "Content-Type": "application/json" } })));
  vi.mocked(uploadResumable).mockImplementation(async (_file, options) => registration(options));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetAllMocks(); });

it("拖到PN卡片直接预览与上传，A/B连续加入保持归属且显示实际进度", async () => {
  let finish!: () => void;
  vi.mocked(uploadResumable).mockImplementationOnce((file, options) => {
    options.onStage?.("uploading"); options.onProgress?.({ loaded: file.size * 0.4, total: file.size });
    return new Promise((resolve) => { finish = () => resolve(registration(options)); });
  });
  page(); const a = await screen.findByLabelText("向 PN-A 拖入图片");
  fireEvent.dragEnter(a, { dataTransfer: transfer() }); expect(a.className).toContain("is-drop-active");
  fireEvent.drop(within(a).getByRole("link", { name: "查看 PN-A" }), { dataTransfer: transfer() });
  await within(a).findByAltText("PN-A：PN-B_0.jpg"); await within(a).findByText("上传中 40%");
  const b = screen.getByLabelText("向 PN-B 拖入图片"); fireEvent.drop(b, { dataTransfer: transfer() }); await within(b).findByText("已加入图集");
  expect(vi.mocked(uploadResumable).mock.calls.map(([, options]) => options.pnId)).toEqual(["A", "B"]);
  await act(async () => finish()); await within(a).findByText("PN-A_1.jpg");
});
it.each([false, true])("桌面/手机（%s）选择超过10张整批拒绝，重新选择后归属当前PN", async (mobile) => {
  page(mobile); const row = await screen.findByLabelText("向 PN-A 拖入图片");
  fireEvent.change(within(row).getByLabelText("PN-A 图片文件"), { target: { files: files(11) } });
  expect(within(row).getByRole("alert").textContent).toContain("本次未上传"); expect(uploadResumable).not.toHaveBeenCalled();
  fireEvent.change(within(row).getByLabelText("PN-A 图片文件"), { target: { files: files(1) } }); await within(row).findByText("已加入图集");
  expect(within(row).queryByRole("alert")).toBeNull(); expect(vi.mocked(uploadResumable).mock.calls[0][1].pnId).toBe("A");
});
it("拖入11张整批拒绝，不生成预览或请求", async () => {
  page(); const row = await screen.findByLabelText("向 PN-A 拖入图片"); fireEvent.drop(row, { dataTransfer: transfer(11) });
  expect((await within(row).findByRole("alert")).textContent).toContain("本次未上传"); expect(URL.createObjectURL).not.toHaveBeenCalled(); expect(uploadResumable).not.toHaveBeenCalled();
});
it("已完成图片等待缩略图，缩略图失败不回退原图", async () => {
  const actions = { retry: vi.fn(), cancel: vi.fn(), remove: vi.fn(), previewLoaded: vi.fn() };
  const item: PnUploadItem = { id: 1, pn: pn("A"), name: "背面.jpg", uploaded: true, retryable: false, progress: 100, stage: "done", image: { url: "https://offline.example/original", thumb_url: null, thumbnail_status: "pending" } as PnImage };
  const view = render(<PnUploadStrip items={[item]} actions={actions} />);
  expect(screen.queryByRole("img")).toBeNull();
  expect(screen.getByText("暂无预览")).toBeTruthy();
  view.rerender(<PnUploadStrip items={[{ ...item, image: { ...item.image!, thumb_url: "https://offline.example/thumb", thumbnail_status: "ready" } }]} actions={actions} />);
  expect(screen.getByRole("img").getAttribute("src")).toBe("https://offline.example/thumb");
  fireEvent.load(screen.getByRole("img")); await waitFor(() => expect(actions.previewLoaded).toHaveBeenCalledWith(1));
  fireEvent.error(screen.getByRole("img"));
  expect(screen.queryByRole("img")).toBeNull(); expect(screen.getByText("暂无预览")).toBeTruthy();
});
