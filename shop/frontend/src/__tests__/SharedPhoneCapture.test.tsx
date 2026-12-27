// @vitest-environment jsdom
import { beforeEach, afterEach, it, expect, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, act } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import PhoneCapturePage from "../pages/PhoneCapturePage";
import { uploadResumableFile, type ResumableFileOptions, type ResumableSession } from "../api/resumable";
import { setCsrfToken } from "../api/client";
vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "employee" } }) }));
vi.mock("../capture/compressPhonePhoto", () => ({ compressPhonePhoto: vi.fn(async (file: File) => file) }));
vi.mock("../api/resumable", async (original) => ({ ...await original<typeof import("../api/resumable")>(), uploadResumableFile: vi.fn(), cancelResumable: vi.fn() }));
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
beforeEach(() => { setCsrfToken("test"); vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:local"); static revokeObjectURL = vi.fn(); }); vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }))); });
afterEach(() => { cleanup(); setCsrfToken(null); vi.unstubAllGlobals(); vi.resetAllMocks(); });
it("新手机入口A→B两目标在服务端接收时保持固定，11张整批拒绝，未知PN可选识别", async () => {
  const transfers: { options: ResumableFileOptions; finish: () => void }[] = [];
  vi.mocked(uploadResumableFile).mockImplementation((_file, options) => new Promise((resolve) => transfers.push({ options, finish: () => resolve({ upload_id: `upload-${options.pnId || "unknown"}`, status: "completed" } as ResumableSession) })));
  const received: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), "http://local");
    if (path.pathname === "/api/pn/suggest") { const id = path.searchParams.get("q"); return json({ items: [{ id, pn_display: `PN-${id}`, pn_norm: `PN-${id}` }], query: id }); }
    if (path.pathname === "/api/inbox" && init?.method === "POST") { const body = JSON.parse(String(init.body)); received.push(body); return json({ ...body, id: body.upload_id, status: "receiving", revision: 0 }); }
    return json({ items: [], total: 0, page: 1, page_size: 12 });
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter><PhoneCapturePage /></MemoryRouter></ConfigProvider>);
  const input = screen.getByRole("combobox", { name: "选择上传目标 PN（可留空）" });
  fireEvent.change(input, { target: { value: "A" } }); fireEvent.click(await screen.findByRole("option", { name: /PN-A/ }));
  fireEvent.change(screen.getByLabelText("拍摄共享照片"), { target: { files: [new File(["A"], "A.jpg", { type: "image/jpeg" })] } });
  await waitFor(() => expect(transfers).toHaveLength(1));
  fireEvent.change(input, { target: { value: "B" } }); fireEvent.click(await screen.findByRole("option", { name: /PN-B/ }));
  const album = screen.getByLabelText("选择共享照片");
  fireEvent.change(album, { target: { files: Array.from({ length: 11 }, (_, i) => new File(["B"], `B${i}.jpg`, { type: "image/jpeg" })) } });
  expect(screen.getByText(/每次最多上传 10 张图片，本次未上传/)).toBeTruthy(); expect(transfers).toHaveLength(1);
  fireEvent.change(album, { target: { files: [new File(["B"], "B.jpg", { type: "image/jpeg" })] } });
  await waitFor(() => expect(transfers).toHaveLength(2));
  fireEvent.click(screen.getByRole("button", { name: "改为待归类" })); fireEvent.click(screen.getByRole("checkbox", { name: /上传后用视觉模型/ }));
  fireEvent.change(album, { target: { files: [new File(["unknown"], "无编号.jpg", { type: "image/jpeg" })] } });
  await waitFor(() => expect(transfers).toHaveLength(3));
  await act(async () => transfers.reverse().forEach((entry) => entry.finish()));
  await waitFor(() => expect(received).toHaveLength(3));
  expect(received.find((item) => item.upload_id === "upload-A")).toMatchObject({ target_pn_id: "A", recognize: false });
  expect(received.find((item) => item.upload_id === "upload-B")).toMatchObject({ target_pn_id: "B", recognize: false });
  expect(received.find((item) => item.upload_id === "upload-unknown")).toMatchObject({ recognize: true, client_order: 2 });
  expect(received.find((item) => item.upload_id === "upload-A")).toMatchObject({ client_order: 0 });
  expect(received.find((item) => item.upload_id === "upload-B")).toMatchObject({ client_order: 1 });
  expect(new Set(received.map((item) => item.group_id)).size).toBe(1);
  fireEvent.click(screen.getByRole("button", { name: "下一件" }));
  expect(screen.getByText("第 2 件 · 已加入 0 张")).toBeTruthy();
  fireEvent.change(album, { target: { files: [new File(["next"], "下一件.jpg", { type: "image/jpeg" })] } });
  await waitFor(() => expect(transfers).toHaveLength(4));
  await act(async () => transfers[3].finish());
  await waitFor(() => expect(received).toHaveLength(4));
  expect(received[3].group_id).not.toBe(received[0].group_id);
  expect(received[3].client_order).toBe(0);
  expect(received[3].target_pn_id).toBeUndefined();
}, 15_000);
