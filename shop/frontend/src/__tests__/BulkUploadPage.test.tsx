// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import BulkUploadPage from "../pages/BulkUploadPage";
import { setCsrfToken } from "../api/client";
import { uploadResumableFile, type ResumableSession } from "../api/resumable";
vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "employee" } }) }));
vi.mock("../api/resumable", async (original) => ({ ...await original<typeof import("../api/resumable")>(), uploadResumableFile: vi.fn(), cancelResumable: vi.fn() }));
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
const receipt = { id: "shared", upload_id: "uploaded", group_id: "batch", source: "upload", filename: "新PN-001.jpg", status: "receiving", revision: 0, processing_stage: "receive", task_status: "queued", uploaded_by: { id: "employee", username: "员工" }, bytes: 5, candidates: [], recognition_status: "pending" };
function renderPage() { return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter><BulkUploadPage /></MemoryRouter></ConfigProvider>); }
beforeEach(() => {
  setCsrfToken("test");
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:local"); static revokeObjectURL = vi.fn(); });
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  vi.mocked(uploadResumableFile).mockResolvedValue({ upload_id: "uploaded", status: "completed" } as ResumableSession);
});
afterEach(() => { cleanup(); setCsrfToken(null); vi.unstubAllGlobals(); vi.resetAllMocks(); });
it("未匹配文件也立即进入服务端接收；不先自动建PN/登记图，不误称受理等于共享保存", async () => {
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.startsWith("/api/inbox?")) return json({ items: [], total: 0, page: 1, page_size: 12 });
    if (path === "/api/inbox" && init?.method === "POST") return json(receipt);
    return json(receipt);
  }); vi.stubGlobal("fetch", fetcher);
  renderPage();
  fireEvent.change(screen.getByLabelText("选择共享照片"), { target: { files: [new File(["photo"], "新PN-001.jpg", { type: "image/jpeg" })] } });
  await waitFor(() => expect(fetcher.mock.calls.some(([path, init]) => path === "/api/inbox" && init?.method === "POST")).toBe(true));
  const body = JSON.parse(String(fetcher.mock.calls.find(([path, init]) => path === "/api/inbox" && init?.method === "POST")?.[1]?.body));
  expect(body).toMatchObject({ upload_id: "uploaded", source: "upload", recognize: false });
  expect(body.target_pn_id).toBeUndefined();
  expect(fetcher.mock.calls.some(([path]) => ["/api/uploads/match", "/api/images", "/api/pn"].includes(String(path)))).toBe(false);
  expect(screen.getByText(/已加入 1 张本机上传任务/)).toBeTruthy();
});
it("读取文件夹期间再次投放明确提示，离页后迟到文件不能继续入队", async () => {
  let finish!: (entries: FileSystemEntry[]) => void;
  const entry = { name: "批次", isDirectory: true, isFile: false, createReader: () => ({ readEntries: (success: typeof finish) => { finish = success; } }) };
  vi.stubGlobal("fetch", vi.fn(async () => json({ items: [], total: 0, page: 1, page_size: 12 })));
  const { unmount } = renderPage();
  const region = screen.getByLabelText("共享照片上传区");
  fireEvent.drop(region, { dataTransfer: { types: ["Files"], items: [{ kind: "file", webkitGetAsEntry: () => entry }], files: [] } });
  await screen.findByText(/正在读取文件/);
  fireEvent.drop(region, { dataTransfer: { types: ["Files"], files: [new File(["x"], "x.jpg", { type: "image/jpeg" })] } });
  expect(screen.getByText(/正在读取上一批/)).toBeTruthy();
  unmount(); await act(async () => finish([]));
  expect(uploadResumableFile).not.toHaveBeenCalled();
});
