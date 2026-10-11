// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { uploadToOss, type UploadTicket } from "../api/images";

const ticket: UploadTicket = { upload_id: "one", method: "POST", url: "https://offline.example/oss", fields: { key: "uploads/user/one", "x-oss-signature-version": "OSS4-HMAC-SHA256" }, headers: {}, max_bytes: 20971520, expires_at: "2099-01-01" };
const file = new File(["photo"], "图片.jpg", { type: "image/jpeg" });
class FakeXhr {
  static current: FakeXhr;
  constructor() { FakeXhr.current = this; }
  withCredentials = true;
  timeout = 0;
  status = 204;
  upload: { onprogress?: (event: { lengthComputable: boolean; loaded: number; total: number }) => void } = {};
  open = vi.fn();
  setRequestHeader = vi.fn();
  send = vi.fn();
  abort = vi.fn(() => this.onabort?.());
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;
  ontimeout?: () => void;
}
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("直传进度使用签名表单且不附带cookie/CSRF，100%仍等待OSS确认", async () => {
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  const progress = vi.fn();
  const done = vi.fn();
  const promise = uploadToOss(file, ticket, undefined, progress).then(done);
  const xhr = FakeXhr.current;
  expect(xhr.withCredentials).toBe(false);
  expect(xhr.setRequestHeader).not.toHaveBeenCalled();
  expect(xhr.open).toHaveBeenCalledWith("POST", ticket.url);
  expect((xhr.send.mock.calls[0][0] as FormData).get("x-oss-signature-version")).toBe("OSS4-HMAC-SHA256");
  xhr.upload.onprogress?.({ lengthComputable: true, loaded: 100, total: 100 });
  expect(progress).toHaveBeenLastCalledWith(100);
  expect(done).not.toHaveBeenCalled();
  xhr.onload?.(); await promise; expect(done).toHaveBeenCalledOnce();
});

it("取消真正中断传输，超时给出可重试提示", async () => {
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  const controller = new AbortController();
  const cancelled = uploadToOss(file, ticket, controller.signal, vi.fn());
  controller.abort();
  await expect(cancelled).rejects.toMatchObject({ name: "AbortError" });
  expect(FakeXhr.current.abort).toHaveBeenCalledOnce();
  const timedOut = uploadToOss(file, ticket, undefined, vi.fn());
  expect(FakeXhr.current.timeout).toBe(120_000);
  FakeXhr.current.ontimeout?.();
  await expect(timedOut).rejects.toThrow("图片上传超时");
});

it.each(["/api/fake-storage", `${window.location.origin}/api/fake-storage`])("同源存储 %s 即使请求进度也用无凭据fetch，不能通过XHR发送会话cookie", async (url) => {
  const xhr = vi.fn();
  vi.stubGlobal("XMLHttpRequest", xhr);
  let finish!: (response: Response) => void;
  const fetchMock = vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; }));
  vi.stubGlobal("fetch", fetchMock);
  const progress = vi.fn();
  const promise = uploadToOss(file, { ...ticket, url }, undefined, progress);
  expect(xhr).not.toHaveBeenCalled();
  expect(fetchMock).toHaveBeenCalledWith(url, expect.objectContaining({ credentials: "omit", redirect: "error", referrerPolicy: "no-referrer", headers: {} }));
  expect(progress).toHaveBeenLastCalledWith(0);
  finish(new Response(null, { status: 204 }));
  await promise;
  expect(progress).toHaveBeenLastCalledWith(100);
});
