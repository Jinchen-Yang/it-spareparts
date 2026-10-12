// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { ConfigProvider } from "antd";
import PhoneCapturePage from "../pages/PhoneCapturePage";
import { uploadResumable, type ResumableUploadOptions } from "../api/resumable";
import type { ImageRegistration } from "../api/images";
import type { PnSuggestion } from "../api";

vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "phone-direct-user" } }) }));
vi.mock("../capture/compressPhonePhoto", () => ({ compressPhonePhoto: vi.fn(async (file: File) => file) }));
vi.mock("../api/resumable", async (original) => ({ ...await original<typeof import("../api/resumable")>(), uploadResumable: vi.fn(), cancelResumable: vi.fn() }));
const pn = (id: string): PnSuggestion => ({ id, pn_display: `PN-${id}`, pn_norm: `PN-${id}`, brand: null, manufacturer: null, summary: `零件 ${id}`, category_major: null, specs: {}, ordered_pns: [], matched_ordered_pns: [], skus: [] });
const result = (id: string) => ({ image: { id: `image-${id}`, pn_id: id, thumbnail_status: "pending", thumb_url: null }, duplicate: false, restored: false, gallery_revision: 1 } as ImageRegistration);
beforeEach(() => {
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:direct"); static revokeObjectURL = vi.fn(); });
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() })));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetAllMocks(); });
it("顶部10候选点选后直接拍照，A上传中切换B和改字不会把旧照片改挂或自动识别", async () => {
  const calls: { file: File; options: ResumableUploadOptions; finish: () => void }[] = [];
  vi.mocked(uploadResumable).mockImplementation((file, options) => {
    options.onStage?.("uploading");
    return new Promise((resolve, reject) => {
      calls.push({ file, options, finish: () => resolve(result(options.pnId)) });
      options.signal?.addEventListener("abort", () => reject(new DOMException("暂停", "AbortError")));
    });
  });
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "http://offline.test");
    if (url.pathname === "/api/pn/suggest") {
      expect(url.searchParams.get("limit")).toBe("10");
      return new Response(JSON.stringify({ items: [pn(url.searchParams.get("q")!)], query: url.searchParams.get("q") }), { headers: { "Content-Type": "application/json" } });
    }
    throw new Error("非预期请求");
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter><PhoneCapturePage /></MemoryRouter></ConfigProvider>);
  const search = screen.getByRole("combobox", { name: "搜索拍摄 PN" });
  fireEvent.change(search, { target: { value: "A" } });
  fireEvent.click(await screen.findByRole("option", { name: /PN-A/ }));
  const regionA = screen.getByRole("region", { name: "直接拍摄 PN-A" });
  fireEvent.change(within(regionA).getByLabelText("拍摄下一面"), { target: { files: [new File(["A"], "A标签.jpg", { type: "image/jpeg" })] } });
  await waitFor(() => expect(calls).toHaveLength(1));
  fireEvent.change(search, { target: { value: "B" } });
  expect(screen.queryByRole("region", { name: "直接拍摄 PN-A" })).toBeNull();
  expect(calls[0].options.signal?.aborted).toBe(false);
  fireEvent.click(await screen.findByRole("option", { name: /PN-B/ }));
  const regionB = screen.getByRole("region", { name: "直接拍摄 PN-B" });
  const album = within(regionB).getByLabelText("选择上传图片") as HTMLInputElement;
  expect(album.multiple).toBe(true);
  fireEvent.change(album, { target: { files: Array.from({ length: 11 }, (_, i) => new File(["B"], `B${i}.jpg`, { type: "image/jpeg" })) } });
  expect(within(regionB).getByRole("alert").textContent).toContain("本次未上传");
  expect(calls).toHaveLength(1);
  fireEvent.change(album, { target: { files: [new File(["B1"], "B正面.jpg", { type: "image/jpeg" }), new File(["B2"], "B背面.jpg", { type: "image/jpeg" })] } });
  await waitFor(() => expect(calls).toHaveLength(3));
  expect(calls.map(({ file, options }) => [file.name, options.pnId, options.source])).toEqual([["A标签.jpg", "A", "phone"], ["B正面.jpg", "B", "phone"], ["B背面.jpg", "B", "phone"]]);
  await act(async () => calls[0].finish());
  expect(screen.getByRole("region", { name: "直接拍摄 PN-B" })).toBeTruthy();
  fireEvent.change(search, { target: { value: "" } });
  expect(screen.queryByLabelText("拍摄下一面")).toBeNull();
  expect(calls[1].options.signal?.aborted).toBe(false);
  await act(async () => { calls[1].finish(); calls[2].finish(); });
  expect(fetchMock.mock.calls.every(([path]) => String(path).startsWith("/api/pn/suggest?"))).toBe(true);
});
