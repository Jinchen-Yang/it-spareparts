// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { GlobalUploadProvider, useUploads } from "../uploads/GlobalUploadProvider";
import { uploadResumable, type ResumableUploadOptions } from "../api/resumable";
import type { ImageRegistration } from "../api/images";
import { PnUploadStrip } from "../components/PnDropUpload";
import FloatingUploadPanel, { uploadTotals } from "../components/FloatingUploadPanel";
import { PnUploadQueue, type PnUploadItem } from "../uploads/PnUploadQueue";
vi.mock("../api/resumable", async (original) => ({ ...await original<typeof import("../api/resumable")>(), uploadResumable: vi.fn(), cancelResumable: vi.fn() }));
const outputs: { options: ResumableUploadOptions; finish: () => void }[] = [];
function UploadPage({ name }: { name: string }) {
  const { queue } = useUploads();
  return <main><h1>商品 {name}</h1><button onClick={() => queue?.add({ id: name, pn_display: `PN-${name}`, pn_norm: name, brand: null, category_major: null }, [{ file: new File(["photo"], `${name}.jpg`, { type: "image/jpeg" }), relativePath: `${name}.jpg` }])}>上传 {name}</button><Link to="/B">打开 B</Link><Link to="/C">打开 C</Link></main>;
}
function App({ user = "user-A" }: { user?: string }) {
  return <GlobalUploadProvider key={user} userId={user} persistent={false}><MemoryRouter><Routes><Route path="/" element={<UploadPage name="A" />} /><Route path="/B" element={<UploadPage name="B" />} /><Route path="/C" element={<UploadPage name="C" />} /></Routes></MemoryRouter></GlobalUploadProvider>;
}
beforeEach(() => {
  outputs.length = 0;
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:preview"); static revokeObjectURL = vi.fn(); });
  vi.mocked(uploadResumable).mockImplementation((_file, options) => {
    options.onStage?.("uploading");
    return new Promise((resolve, reject) => {
      outputs.push({ options, finish: () => resolve({ image: { id: options.pnId }, duplicate: false, restored: false, gallery_revision: 1 } as ImageRegistration) });
      options.signal?.addEventListener("abort", () => reject(new DOMException("暂停", "AbortError")));
    });
  });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetAllMocks(); });
it("A/B/C跨路由共用队列，展开/折叠不遮挡页面，任一文件可暂停继续", async () => {
  render(<App />); fireEvent.click(screen.getByRole("button", { name: "上传 A" })); await waitFor(() => expect(outputs).toHaveLength(1));
  fireEvent.click(screen.getByRole("link", { name: "打开 B" })); fireEvent.click(screen.getByRole("button", { name: "上传 B" }));
  fireEvent.click(screen.getByRole("link", { name: "打开 C" })); fireEvent.click(screen.getByRole("button", { name: "上传 C" }));
  await waitFor(() => expect(outputs).toHaveLength(3)); expect(outputs.every(({ options }) => !options.signal?.aborted)).toBe(true);
  const panel = screen.getByLabelText("全局上传面板");
  fireEvent.click(within(panel).getByRole("button", { name: /待完成 3 张/ }));
  expect(within(panel).getAllByRole("listitem")).toHaveLength(3); expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(within(panel).getByRole("button", { name: "暂停 PN-A A.jpg" }));
  await waitFor(() => expect(outputs[0].options.signal?.aborted).toBe(true));
  expect(within(panel).getByText("预计剩余：暂停中")).toBeTruthy();
  fireEvent.click(within(panel).getByRole("button", { name: "继续 PN-A A.jpg" }));
  await waitFor(() => expect(outputs).toHaveLength(4)); expect(outputs[3].options.pnId).toBe("A");
  expect(outputs[3].options.state?.clientRequestId).toBe(outputs[0].options.state?.clientRequestId);
  fireEvent.click(within(panel).getByRole("button", { name: /待完成 3 张/ })); expect(within(panel).queryByRole("list")).toBeNull();
  await act(async () => { outputs.slice(1).forEach(({ finish }) => finish()); });
  fireEvent.click(within(panel).getByRole("button", { name: /上传已完成/ }));
  expect(within(panel).getAllByText("已完成").length).toBeGreaterThan(0);
  expect(within(panel).queryByText("预计剩余：计算中")).toBeNull();
  fireEvent.click(within(panel).getByRole("button", { name: "清理已完成" })); expect(screen.queryByLabelText("全局上传面板")).toBeNull();
});
it("切换认证用户即中止旧请求并隐藏旧用户文件", async () => {
  const view = render(<App />); fireEvent.click(screen.getByRole("button", { name: "上传 A" })); await waitFor(() => expect(outputs).toHaveLength(1));
  view.rerender(<App user="user-B" />);
  expect(outputs[0].options.signal?.aborted).toBe(true); expect(screen.queryByLabelText("全局上传面板")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "上传 A" })); await waitFor(() => expect(outputs).toHaveLength(2));
  expect(outputs[1].options.state?.clientRequestId).not.toBe(outputs[0].options.state?.clientRequestId);
});
it("总进度按字节加权，暂停/失败时不承诺完成时间", () => {
  const base = { id: 1, pn: { id: "a", pn_display: "a", pn_norm: "a", brand: null, category_major: null }, name: "a.jpg", uploaded: false, retryable: false, progress: 50 };
  expect(uploadTotals([{ ...base, stage: "uploading", bytes: 50, totalBytes: 100, speed: 50 }, { ...base, id: 2, stage: "queued", bytes: 0, totalBytes: 900 }])).toMatchObject({ progress: 5, eta: 19, remaining: 2 });
  expect(uploadTotals([{ ...base, stage: "paused", bytes: 50, totalBytes: 100, speed: 99 }])).toMatchObject({ speed: 0, eta: null });
});
it("原文件丢失显示重新选择入口，已有共享任务保留回读入口而不提供无效重传", () => {
  const queue = new PnUploadQueue(vi.fn(), vi.fn());
  const item: PnUploadItem = { id: 1, pn: null, name: "原照片.jpg", stage: "failed", uploaded: false, retryable: false, progress: 0, localFileMissing: true, restartRequired: true, source: "phone", inboxId: "original-inbox", error: "服务端原始文件与本机原文件均不可用，请重新选择图片。" };
  render(<MemoryRouter><FloatingUploadPanel queue={queue} items={[item]} storageNotice={null} restoring={false} /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", { name: /待完成 1 张/ }));
  expect(screen.getByRole("link", { name: "重新选择图片" }).getAttribute("href")).toBe("/m/capture");
  expect(screen.getByRole("link", { name: "查看共享任务" }).getAttribute("href")).toBe("/inbox?item=original-inbox");
  expect(screen.queryByRole("button", { name: "重新上传" })).toBeNull();
  expect(screen.getByRole("alert").textContent).toContain("原文件均不可用"); queue.dispose();
});

it("全局面板成功结果仅用缩略图，暂停和失败保留本地预览", () => {
  const queue = new PnUploadQueue(vi.fn(), vi.fn());
  const base = { id: 1, pn: { id: "a", pn_display: "PN-A", pn_norm: "a", brand: null, category_major: null }, name: "照片.jpg", progress: 100, uploaded: true, retryable: false };
  const image = { id: "image", filename: "已归档.jpg", url: "https://offline.example/original", thumbnail_status: "pending", thumb_url: null } as ImageRegistration["image"];
  const items: PnUploadItem[] = [
    { ...base, stage: "done", image },
    { ...base, id: 2, stage: "duplicate", image: { ...image, thumbnail_status: "ready", thumb_url: "https://offline.example/thumb" } },
    { ...base, id: 3, stage: "paused", previewUrl: "blob:paused" },
    { ...base, id: 4, stage: "failed", previewUrl: "blob:failed", retryable: true },
  ];
  render(<FloatingUploadPanel queue={queue} items={items} storageNotice={null} restoring={false} />);
  fireEvent.click(screen.getByRole("button", { name: /待完成 2 张/ }));
  expect(screen.getAllByRole("img").map((image) => image.getAttribute("src"))).toEqual(["blob:paused", "blob:failed", "https://offline.example/thumb"]);
  fireEvent.error(screen.getByAltText("PN-A：已归档.jpg"));
  expect(screen.getAllByRole("img").map((image) => image.getAttribute("src"))).toEqual(["blob:paused", "blob:failed"]);
  queue.dispose();
});

it.each(["registering", "waiting_cloud"] as const)("文件字节100%%但 %s 时不宣称归档完成，也不显示0速误导", (stage) => {
  const queue = new PnUploadQueue(vi.fn(), vi.fn());
  const item: PnUploadItem = { id: 1, pn: { id: "a", pn_display: "PN-A", pn_norm: "a", brand: null, category_major: null }, name: "照片.jpg", stage, uploaded: true, retryable: false, progress: 100, bytes: 100, totalBytes: 100, speed: 0, error: stage === "waiting_cloud" ? "图片服务暂时不可用，恢复后自动继续。" : undefined };
  render(<FloatingUploadPanel queue={queue} items={[item]} storageNotice={null} restoring={false} />);
  const bar = screen.getByRole("button", { name: /待完成 1 张/ });
  expect(bar.textContent).toContain("已归档 0/1");
  expect(bar.textContent).not.toMatch(/100%|0 B\/秒|归档完成/);
  expect(bar.textContent).toContain(stage === "registering" ? "文件已传完，登记中" : "等待服务恢复，任务已保留");
  fireEvent.click(bar);
  if (stage === "waiting_cloud") {
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText(item.error!).classList.contains("pn-upload-notice")).toBe(true);
  }
  queue.dispose();
});


it("手动暂停后面板和商品条不残留云恢复自动继续文案", () => {
  const queue = new PnUploadQueue(vi.fn(), vi.fn());
  const item: PnUploadItem = { id: 1, pn: { id: "a", pn_display: "PN-A", pn_norm: "a", brand: null, category_major: null }, name: "照片.jpg", stage: "paused", uploaded: true, retryable: false, progress: 100, error: "图片服务暂时不可用，恢复后自动继续。" };
  render(<><FloatingUploadPanel queue={queue} items={[item]} storageNotice={null} restoring={false} /><PnUploadStrip items={[item]} actions={{ retry: vi.fn(), cancel: vi.fn(), remove: vi.fn(), previewLoaded: vi.fn(), resume: vi.fn() }} /></>);
  fireEvent.click(screen.getByRole("button", { name: /待完成 1 张/ }));
  expect(screen.getAllByText("手动暂停，点击继续恢复。")).toHaveLength(2);
  expect(screen.queryByText(item.error!)).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  queue.dispose();
});
it("接收202未收妥时显示服务器接收中，ready后只宣称共享保存而非已归档", () => {
  const queue = new PnUploadQueue(vi.fn(), vi.fn());
  const item: PnUploadItem = { id: 1, pn: null, intake: { groupId: "batch", recognize: false }, inboxId: "shared", name: "待归类.jpg", stage: "receiving", progress: 100, bytes: 100, totalBytes: 100, uploaded: true, retryable: false };
  const view = render(<MemoryRouter><FloatingUploadPanel queue={queue} items={[item]} storageNotice={null} restoring={false} /></MemoryRouter>);
  const bar = screen.getByRole("button", { name: /待完成 1 张/ });
  expect(bar.textContent).toContain("服务器接收中，尚未确认保存");
  expect(bar.textContent).not.toContain("共享已保存");
  view.rerender(<MemoryRouter><FloatingUploadPanel queue={queue} items={[{ ...item, stage: "done" }]} storageNotice={null} restoring={false} /></MemoryRouter>);
  expect(screen.getByRole("button", { name: /上传已完成/ }).textContent).toContain("已归档 0 · 共享已保存 1 / 共 1");
  queue.dispose();
});
