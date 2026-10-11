// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import BulkUploadPage from "../pages/BulkUploadPage";
import { setCsrfToken } from "../api/client";
import { uploadResumable } from "../api/resumable";
vi.mock("../api/resumable", async (original) => ({ ...await original<typeof import("../api/resumable")>(), uploadResumable: vi.fn(), cancelResumable: vi.fn() }));

const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const pn = { id: "pn-selected", pn_display: "KNOWN-PN", pn_norm: "KNOWN-PN", brand: "品牌甲", category_major: null, summary: "内存", specs: {}, skus: [] };
function renderPage() { return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter><BulkUploadPage /></MemoryRouter></ConfigProvider>); }

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(uploadResumable).mockResolvedValue({ image: { id: "image-1", pn_id: pn.id } as never, duplicate: false, restored: false, gallery_revision: 1 });
  setCsrfToken("offline-csrf");
  let previewId = 0;
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => `blob:offline-image-${++previewId}`); static revokeObjectURL = vi.fn(); });
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
});
afterEach(() => { cleanup(); setCsrfToken(null); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("待归类照片支持搜索 PN 并勾选归档，不自动创建 PN", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const path = String(input);
    if (path === "/api/uploads/match") return json({ items: [{ filename: "背面.jpg", raw_pn: "背面", pn_norm: "背面", pn: null }] });
    if (path.startsWith("/api/pn/suggest?")) return json({ items: [pn], total: 1, page: 1, page_size: 20 });
    throw new Error(`未登记的请求 ${path} ${init?.method}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  const { unmount } = renderPage();
  fireEvent.change(screen.getByLabelText("选择批量图片"), { target: { files: [new File(["image"], "背面.jpg", { type: "image/jpeg" })] } });
  const pending = await screen.findByRole("list", { name: "待归类图片" });
  expect(within(pending).getByAltText("待归类：背面.jpg").getAttribute("src")).toBe("blob:offline-image-1");
  expect(URL.revokeObjectURL).not.toHaveBeenCalled();
  expect(fetchMock).toHaveBeenCalledTimes(1);
  fireEvent.click(within(pending).getByRole("checkbox", { name: "选择 背面.jpg" }));
  fireEvent.change(screen.getByRole("combobox", { name: "搜索归档 PN" }), { target: { value: "KNOWN" } });
  fireEvent.keyDown(screen.getByRole("combobox", { name: "搜索归档 PN" }), { key: "Enter", code: "Enter", keyCode: 13, charCode: 13 });
  const results = await screen.findByRole("list", { name: "PN 搜索结果" });
  expect(screen.queryByRole("button", { name: "归档已选 1 张" })).toBeNull();
  expect(uploadResumable).not.toHaveBeenCalled();
  expect(fetchMock.mock.calls.find(([url]) => String(url).startsWith("/api/pn/suggest?"))?.[0]).toBe("/api/pn/suggest?q=KNOWN&limit=10");
  fireEvent.click(screen.getByRole("option", { name: /KNOWN-PN/ }));
  expect(screen.getByRole("button", { name: "归档已选 1 张" })).toBeTruthy();
  // 编辑搜索词后不能继续把图片误归到上次选中的 PN。
  fireEvent.change(screen.getByRole("combobox", { name: "搜索归档 PN" }), { target: { value: "新关键词" } });
  expect(screen.queryByRole("button", { name: "归档已选 1 张" })).toBeNull();
  expect(results.isConnected).toBe(false);
  await screen.findByRole("option", { name: /KNOWN-PN/ });
  fireEvent.click(screen.getByRole("option", { name: /KNOWN-PN/ }));
  fireEvent.click(screen.getByRole("button", { name: "归档已选 1 张" }));
  await screen.findByText("上传完成");
  expect(screen.queryByRole("list", { name: "待归类图片" })).toBeNull();
  expect(vi.mocked(uploadResumable).mock.calls[0][1]).toMatchObject({ pnId: pn.id, source: "upload" });
  expect(fetchMock.mock.calls.some(([path, init]) => path === "/api/pn" && init?.method === "POST")).toBe(false);
  // 待归类预览在转交队列时释放；队列的新预览在登记完成时释放。
  expect(vi.mocked(URL.revokeObjectURL).mock.calls).toEqual([["blob:offline-image-1"], ["blob:offline-image-2"]]);
  unmount();
  expect(URL.revokeObjectURL).toHaveBeenCalledTimes(2);
}, 15_000);

it("读取文件夹期间再次拖入会明确提示重试，离开后迟到的文件不会触发匹配", async () => {
  let finishReading!: (entries: FileSystemEntry[]) => void;
  const entry = { name: "第一批", isDirectory: true, isFile: false, createReader: () => ({ readEntries: (success: (entries: FileSystemEntry[]) => void) => { finishReading = success; } }) };
  const firstTransfer = { types: ["Files"], items: [{ kind: "file", webkitGetAsEntry: () => entry, getAsFile: () => null }], files: [] };
  const secondTransfer = { types: ["Files"], items: [], files: [new File(["image"], "第二批.jpg", { type: "image/jpeg" })] };
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  const { unmount } = renderPage();
  fireEvent.drop(screen.getByLabelText("拖入照片或文件夹"), { dataTransfer: firstTransfer });
  await screen.findByText("正在读取文件夹和图片…");
  fireEvent.drop(screen.getByLabelText("拖入照片或文件夹"), { dataTransfer: secondTransfer });
  await screen.findByText("正在读取上一批文件，请稍后重新拖入这一批。");
  unmount();
  await act(async () => { finishReading([]); });
  await waitFor(() => expect(fetchMock).not.toHaveBeenCalled());
}, 15_000);
