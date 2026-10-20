// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import { InboxBoard } from "../pages/InboxPage";
import { GlobalUploadProvider, useUploads } from "../uploads/GlobalUploadProvider";
import { uploadResumable } from "../api/resumable";

vi.mock("../api/resumable", async (original) => ({ ...await original<typeof import("../api/resumable")>(), uploadResumable: vi.fn() }));
function Controls() {
  const { queue, items } = useUploads();
  return <><output aria-label="合成上传状态">{items.map((item) => `${item.stage}:${item.error || ""}`).join("；")}</output><button onClick={() => queue?.add({ id: "p", pn_display: "SYNTH", pn_norm: "SYNTH", brand: null, category_major: null }, [{ file: new File(["synthetic"], "合成.jpg", { type: "image/jpeg" }), relativePath: "合成.jpg" }])}>开始合成上传</button><button onClick={() => queue?.pauseAll()}>暂停合成上传</button></>;
}
beforeEach(() => {
  vi.mocked(uploadResumable).mockClear();
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  vi.stubGlobal("URL", class extends URL { static createObjectURL = () => "blob:synthetic"; static revokeObjectURL = vi.fn(); });
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn() })));
  vi.mocked(uploadResumable).mockImplementation((_file, options) => {
    options.onStage?.("uploading");
    return new Promise((_resolve, reject) => options.signal?.addEventListener("abort", () => reject(new DOMException("暂停", "AbortError"))));
  });
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it.each([true, false])("共享待办 compact=%s 在上传时暂停背景读取，暂停上传后刷新且主动刷新始终可用", async (compact) => {
  let reads = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    expect(String(input)).toContain("/api/inbox?");
    reads++;
    return new Response(JSON.stringify({ items: [], total: 0 }));
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter><GlobalUploadProvider userId="synthetic" persistent={false} panel={false}><Controls /><InboxBoard compact={compact} /></GlobalUploadProvider></MemoryRouter></ConfigProvider>);
  await screen.findByText("暂无符合条件的共享照片");
  const interval = compact ? 30_000 : 5_000;
  await act(async () => { await vi.advanceTimersByTimeAsync(interval - 1); });
  expect(reads).toBe(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  await waitFor(() => expect(reads).toBe(2));
  fireEvent.click(screen.getByText("开始合成上传"));
  await waitFor(() => expect(screen.getByLabelText("合成上传状态").textContent).toContain("uploading:"));
  const duringUpload = reads;
  await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
  expect(reads).toBe(duringUpload);
  fireEvent.click(screen.getByText(/刷\s*新/, { selector: "button *" }).closest("button")!);
  await waitFor(() => expect(reads).toBe(duringUpload + 1));
  fireEvent.click(screen.getByText("暂停合成上传"));
  await waitFor(() => expect(reads).toBe(duringUpload + 2));
  await act(async () => { await vi.advanceTimersByTimeAsync(interval); });
  await waitFor(() => expect(reads).toBe(duringUpload + 3));
}, 15_000);
