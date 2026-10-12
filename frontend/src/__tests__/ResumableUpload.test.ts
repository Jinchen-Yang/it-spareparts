import { webcrypto } from "node:crypto";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setCsrfToken } from "../api/client";
import {
  cancelResumable, RESUMABLE_PART_BYTES as MB, ResumableUploadError, uploadResumable, uploadResumableFile,
  uploadResumablePart, type ResumablePartTicket, type ResumableSession, type ResumableUploadState,
} from "../api/resumable";

const pnId = "00000000-0000-4000-8000-000000000001";
const uploadId = "00000000-0000-4000-8000-000000000002";
const clientRequestId = "00000000-0000-4000-8000-000000000003";
const registration = { image: { id: "saved-image" }, duplicate: false, restored: false, gallery_revision: 1 };
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const ticket = (part = 1): ResumablePartTicket => ({ url: `https://bucket.oss-cn-beijing.aliyuncs.com/uploads/test?partNumber=${part}&uploadId=test&signature=signed`, headers: { "Content-Type": "application/octet-stream" }, expires_at: "2099-01-01T00:00:00Z" });
function file(size = MB * 2 + 31, value = 1) { return new File([new Uint8Array(size).fill(value)], "photo.jpg", { type: "image/jpeg", lastModified: 123 }); }

class FakeXhr {
  static all: FakeXhr[] = [];
  static onSend: (xhr: FakeXhr) => void;
  url = "";
  method = "";
  body!: Blob;
  responseURL = "";
  withCredentials = true;
  timeout = 0;
  status = 200;
  headers: Record<string, string> = {};
  upload: { onprogress?: (event: { loaded: number; total: number; lengthComputable: boolean }) => void } = {};
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;
  ontimeout?: () => void;
  constructor() { FakeXhr.all.push(this); }
  open(method: string, url: string) { this.method = method; this.url = url; }
  setRequestHeader(name: string, value: string) { this.headers[name] = value; }
  send(body: Blob) { this.body = body; queueMicrotask(() => FakeXhr.onSend(this)); }
  abort = vi.fn(() => this.onabort?.());
  progress(loaded: number) { this.upload.onprogress?.({ loaded, total: this.body.size, lengthComputable: true }); }
  get part() { return Number(new URL(this.url).searchParams.get("partNumber")); }
}
function server(input: File) {
  const events: string[] = [];
  const session: ResumableSession = { upload_id: uploadId, status: "uploading", part_size: MB, parts: [], expires_at: "2099-01-01T00:00:00Z", bytes: input.size, filename: input.name.trim(), content_type: input.type, pn_id: pnId };
  const hooks: { fetch?: (path: string, options: RequestInit) => Promise<Response | undefined> | Response | undefined; put?: (xhr: FakeXhr) => void } = {};
  const store = (xhr: FakeXhr) => {
    session.parts = session.parts.filter((part) => part.part_number !== xhr.part);
    session.parts.push({ part_number: xhr.part, etag: `etag-${xhr.part}`, size_bytes: xhr.body.size });
  };
  FakeXhr.onSend = (xhr) => {
    events.push(`PUT ${xhr.part}`);
    if (hooks.put) hooks.put(xhr);
    else { store(xhr); xhr.progress(xhr.body.size); xhr.onload?.(); }
  };
  const fetchMock = vi.fn(async (raw: string | URL | Request, options: RequestInit = {}) => {
    const path = String(raw); events.push(`${options.method || "GET"} ${path}`);
    const custom = await hooks.fetch?.(path, options);
    if (custom) return custom;
    if (path === "/api/uploads/resumable") return json(session);
    if (path.endsWith("/resumable")) {
      if (options.method === "DELETE") { session.status = "cancelled"; return new Response(null, { status: 204 }); }
      return json(session);
    }
    const sign = path.match(/\/parts\/(\d+)\/sign$/);
    if (sign) return json(ticket(Number(sign[1])));
    if (path.endsWith("/complete")) { session.status = "completed"; return json(session); }
    if (path === "/api/images") return json(registration, 201);
    throw new Error(`Unexpected route ${path}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { session, events, hooks, store, fetchMock };
}
async function savedState(input: File): Promise<ResumableUploadState> {
  const sha256 = Array.from(new Uint8Array(await webcrypto.subtle.digest("SHA-256", await input.arrayBuffer())), (b) => b.toString(16).padStart(2, "0")).join("");
  return { clientRequestId, uploadId, pnId, fingerprint: { name: input.name, size: input.size, type: input.type, lastModified: input.lastModified, sha256 } };
}
beforeEach(() => {
  FakeXhr.all = [];
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  vi.stubGlobal("crypto", webcrypto);
  vi.stubGlobal("location", { origin: "https://shop.example" });
  setCsrfToken("app-csrf");
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); setCsrfToken(null); });

describe("真正的 OSS 分片续传", () => {
  it("串行发送 1 MiB 分片，进度为真实字节，应用凭据不进入 OSS", async () => {
    const input = file(); const api = server(input); const progress = vi.fn(); const states: ResumableUploadState[] = [];
    const result = await uploadResumable(input, { pnId, onState: async (state) => { states.push(state); }, onProgress: progress });
    expect(result).toEqual(registration);
    expect(FakeXhr.all.map((xhr) => xhr.body.size)).toEqual([MB, MB, 31]);
    expect(FakeXhr.all.map((xhr) => xhr.part)).toEqual([1, 2, 3]);
    for (const xhr of FakeXhr.all) { expect(xhr.method).toBe("PUT"); expect(xhr.withCredentials).toBe(false); expect(xhr.headers).toEqual({ "Content-Type": "application/octet-stream" }); }
    expect(progress).toHaveBeenLastCalledWith({ loaded: input.size, total: input.size });
    expect(states[0].uploadId).toBeUndefined();
    expect(states[0].fingerprint?.sha256).toHaveLength(64);
    expect(states[1].uploadId).toBe(uploadId);
    expect(JSON.stringify(states)).not.toContain("signature");
    const putIndex = api.events.indexOf("PUT 1");
    expect(api.events[putIndex + 1]).toBe(`GET /api/uploads/${uploadId}/resumable`);
    const calls = api.fetchMock.mock.calls;
    expect(calls.every(([, options]) => options?.credentials === "same-origin")).toBe(true);
    expect(new Headers(calls[0][1]?.headers).get("X-CSRF-Token")).toBe("app-csrf");
  });

  it("接口文件名去除首尾空格，原始文件指纹仍保留，恢复不会误判不同会话", async () => {
    const input = new File([new Uint8Array(50)], "  photo.jpg  ", { type: "image/jpeg", lastModified: 123 });
    const api = server(input); let state: ResumableUploadState = { clientRequestId };
    await uploadResumable(input, { pnId, state, onState: (value) => { state = value; } });
    const body = JSON.parse(String(api.fetchMock.mock.calls[0][1]?.body));
    expect(body.filename).toBe("photo.jpg");
    expect(state.fingerprint?.name).toBe("  photo.jpg  ");
    await uploadResumable(input, { pnId, state });
    expect(FakeXhr.all).toHaveLength(1);
    expect(api.events.filter((event) => event === "POST /api/uploads/resumable")).toHaveLength(1);
  });

  it("丢失初始化响应后取消时，也复用原先规范化的文件名", async () => {
    const input = new File([new Uint8Array(50)], "  photo.jpg  ", { type: "image/jpeg", lastModified: 123 });
    const api = server(input); const state = await savedState(input); delete state.uploadId;
    await cancelResumable(state);
    expect(JSON.parse(String(api.fetchMock.mock.calls[0][1]?.body)).filename).toBe("photo.jpg");
    expect(state.fingerprint?.name).toBe("  photo.jpg  ");
  });

  it("暂停中断在途片且忽略迟到事件，恢复先查询服务端而只续传缺片", async () => {
    const input = file(); const api = server(input); const controller = new AbortController();
    let state: ResumableUploadState = { clientRequestId }; let pending: FakeXhr | undefined;
    const progress = vi.fn();
    api.hooks.put = (xhr) => { if (xhr.part === 1) { api.store(xhr); xhr.onload?.(); } else { pending = xhr; xhr.progress(123); } };
    const stopped = uploadResumable(input, { pnId, state, signal: controller.signal, onState: (value) => { state = value; }, onProgress: progress });
    const stoppedCheck = expect(stopped).rejects.toMatchObject({ name: "AbortError" });
    await vi.waitFor(() => expect(pending).toBeDefined());
    expect(progress).toHaveBeenLastCalledWith({ loaded: MB + 123, total: input.size });
    controller.abort(); await stoppedCheck;
    const eventCount = progress.mock.calls.length;
    pending!.progress(MB); pending!.onload?.();
    expect(progress).toHaveBeenCalledTimes(eventCount);
    expect(pending!.abort).toHaveBeenCalledOnce();
    expect(api.events.some((event) => event.startsWith("DELETE"))).toBe(false);
    const priorEvents = api.events.length;
    api.hooks.put = undefined;
    await uploadResumable(input, { pnId, state, onProgress: progress });
    expect(api.events[priorEvents]).toBe(`GET /api/uploads/${uploadId}/resumable`);
    expect(FakeXhr.all.map((xhr) => xhr.part)).toEqual([1, 2, 2, 3]);
    expect(progress.mock.calls.some(([value]) => value.loaded === MB)).toBe(true);
    expect(api.events.filter((event) => event === "POST /api/uploads/resumable")).toHaveLength(1);
  });

  it("服务端乱序分片是依据，忽略本地猜测，仅上传缺失的中间片", async () => {
    const input = file(3 * MB); const api = server(input);
    api.session.parts = [{ part_number: 3, etag: "third", size_bytes: MB }, { part_number: 1, etag: "first", size_bytes: MB }];
    await uploadResumable(input, { pnId, state: await savedState(input) });
    expect(FakeXhr.all.map((xhr) => xhr.part)).toEqual([2]);
    expect(api.events[0]).toBe(`GET /api/uploads/${uploadId}/resumable`);
  });

  it.each(["onerror", "ontimeout"] as const)("%s 结果未知时核对已保存分片，不重复上传成功片", async (event) => {
    const input = file(MB + 7); const api = server(input);
    api.hooks.put = (xhr) => { api.store(xhr); if (xhr.part === 1) xhr[event]?.(); else xhr.onload?.(); };
    await uploadResumable(input, { pnId });
    expect(FakeXhr.all.map((xhr) => xhr.part)).toEqual([1, 2]);
  });

  it("真实掉网且服务端没有该片时重新签名，仅重传该片", async () => {
    const input = file(50); const api = server(input); let attempts = 0;
    api.hooks.put = (xhr) => { if (++attempts === 1) xhr.onerror?.(); else { api.store(xhr); xhr.onload?.(); } };
    await uploadResumable(input, { pnId });
    expect(FakeXhr.all.map((xhr) => xhr.part)).toEqual([1, 1]);
    expect(api.events.filter((event) => event.endsWith("/parts/1/sign"))).toHaveLength(2);
  });

  it.each(["expired", "denied"])("%s 签名核对后重签，不重新创建整图会话", async (kind) => {
    const input = file(50); const api = server(input); let signs = 0;
    api.hooks.fetch = (path) => path.endsWith("/sign") && ++signs === 1 && kind === "expired" ? json({ ...ticket(), expires_at: "2000-01-01T00:00:00Z" }) : undefined;
    let puts = 0;
    api.hooks.put = (xhr) => { if (++puts === 1 && kind === "denied") { xhr.status = 403; xhr.onload?.(); } else { api.store(xhr); xhr.onload?.(); } };
    await uploadResumable(input, { pnId });
    expect(signs).toBe(2);
    expect(api.events.filter((event) => event === "POST /api/uploads/resumable")).toHaveLength(1);
  });

  it("初始化丢响应、合并丢响应及登记丢响应仍复用原请求标识和 upload_id", async () => {
    const input = file(50); const api = server(input); let init = 0; let complete = 0; let register = 0;
    api.hooks.fetch = (path) => {
      if (path === "/api/uploads/resumable" && ++init === 1) throw new TypeError("connection reset after init");
      if (path.endsWith("/complete") && ++complete === 1) { api.session.status = "completed"; throw new TypeError("connection reset after complete"); }
      if (path === "/api/images" && ++register === 1) throw new TypeError("connection reset after register");
      return undefined;
    };
    await uploadResumable(input, { pnId, state: { clientRequestId } });
    const bodies = (path: string) => api.fetchMock.mock.calls.filter(([url]) => url === path).map(([, options]) => JSON.parse(String(options?.body)));
    expect(bodies("/api/uploads/resumable").map((body) => body.client_request_id)).toEqual([clientRequestId, clientRequestId]);
    expect(bodies("/api/images").map((body) => body.upload_id)).toEqual([uploadId, uploadId]);
    expect(complete).toBe(1);
    expect(FakeXhr.all).toHaveLength(1);
  });

  it("并发合并返回 409 时回查 completed 后登记，不重复上传", async () => {
    const input = file(50); const api = server(input);
    api.hooks.fetch = (path) => { if (path.endsWith("/complete")) { api.session.status = "completed"; return json({ detail: "completing" }, 409); } };
    await uploadResumable(input, { pnId });
    expect(FakeXhr.all).toHaveLength(1);
    expect(api.events.at(-1)).toBe("POST /api/images");
  });

  it.each(["expired", "cancelled"] as const)("%s 会话保留原状态并要求明确重新上传，不自动整图重传", async (status) => {
    const input = file(50); const api = server(input); api.session.status = status;
    await expect(uploadResumable(input, { pnId, state: await savedState(input) })).rejects.toMatchObject({ code: status, restartRequired: true });
    expect(FakeXhr.all).toHaveLength(0);
    expect(api.events).toEqual([`GET /api/uploads/${uploadId}/resumable`]);
  });

  it.each(["/parts/1/sign", "/complete", "/api/images"])("中途 %s 会话过期明确要求重新上传，不循环重试", async (suffix) => {
    const input = file(50); const api = server(input);
    api.hooks.fetch = (path) => path.endsWith(suffix) ? json({ detail: "expired" }, 410) : undefined;
    await expect(uploadResumable(input, { pnId })).rejects.toMatchObject({ code: "expired", restartRequired: true });
    expect(api.events.filter((event) => event.endsWith(suffix))).toHaveLength(1);
    expect(api.events.filter((event) => event === "POST /api/uploads/resumable")).toHaveLength(1);
  });

  it("持续掉网达到上限时保留 upload_id，稍后可继续同一个会话", async () => {
    const input = file(50); const api = server(input); let state: ResumableUploadState = { clientRequestId };
    api.hooks.put = (xhr) => xhr.onerror?.();
    await expect(uploadResumable(input, { pnId, onState: (value) => { state = value; } })).rejects.toMatchObject({ status: 0 });
    expect(FakeXhr.all).toHaveLength(3);
    expect(state.uploadId).toBe(uploadId);
    expect(state.fingerprint?.sha256).toHaveLength(64);
    api.hooks.put = undefined;
    await uploadResumable(input, { pnId, state });
    expect(api.events.filter((event) => event === "POST /api/uploads/resumable")).toHaveLength(1);
  });

  it("相同文件名与大小但内容改变时拒绝混用分片", async () => {
    const original = file(50, 1); const changed = file(50, 2); const api = server(changed);
    await expect(uploadResumable(changed, { pnId, state: await savedState(original) })).rejects.toMatchObject({ code: "file_mismatch", restartRequired: true });
    expect(api.fetchMock).not.toHaveBeenCalled();
  });

  it("已登记的 completed 会话即使时间已过也可恢复未知登记结果", async () => {
    const input = file(50); const api = server(input); api.session.status = "completed"; api.session.expires_at = "2000-01-01T00:00:00Z";
    await uploadResumable(input, { pnId, state: await savedState(input) });
    expect(FakeXhr.all).toHaveLength(0);
    expect(api.events).toEqual([`GET /api/uploads/${uploadId}/resumable`, "POST /api/images"]);
  });

  it("服务端重复片或错长度拒绝继续，避免损坏合并", async () => {
    const input = file(MB + 50); const api = server(input);
    api.session.parts = [{ part_number: 1, etag: "one", size_bytes: MB }, { part_number: 1, etag: "duplicate", size_bytes: MB }];
    await expect(uploadResumable(input, { pnId, state: await savedState(input) })).rejects.toMatchObject({ code: "invalid_session" });
    expect(FakeXhr.all).toHaveLength(0);
  });

  it("明确取消在初始化结果未知时也用同一 client_request_id 找回并取消", async () => {
    const input = file(50); const api = server(input); const state = await savedState(input); delete state.uploadId;
    await cancelResumable(state);
    expect(api.events).toEqual(["POST /api/uploads/resumable", `DELETE /api/uploads/${uploadId}/resumable`]);
    expect(JSON.parse(String(api.fetchMock.mock.calls[0][1]?.body)).client_request_id).toBe(clientRequestId);
  });
});

describe("OSS 地址与迟到事件边界", () => {
  it.each(["http://bucket.example/key?partNumber=1", "https://shop.example/key?partNumber=1", "https://user:pass@bucket.example/key?partNumber=1", "https://bucket.example/key?partNumber=2"])("拒绝不安全或分片错误的地址 %s", (url) => {
    expect(() => uploadResumablePart(new Blob(["x"]), { ...ticket(), url }, 1)).toThrow(ResumableUploadError);
    expect(FakeXhr.all).toHaveLength(0);
  });
  it.each(["Authorization", "Cookie", "X-CSRF-Token", "Content-Length"])("拒绝签名夹带 %s 头", (name) => {
    expect(() => uploadResumablePart(new Blob(["x"]), { ...ticket(), headers: { [name]: "no" } }, 1)).toThrow(ResumableUploadError);
  });
  it("网络失败的旧 XHR 后续进度和成功事件不能污染新尝试", async () => {
    FakeXhr.onSend = () => {};
    const progress = vi.fn(); const pending = uploadResumablePart(new Blob(["test"]), ticket(), 1, undefined, progress);
    const check = expect(pending).rejects.toMatchObject({ status: 0 });
    const xhr = FakeXhr.all[0]; xhr.onerror?.(); await check;
    xhr.progress(4); xhr.onload?.();
    expect(progress).not.toHaveBeenCalled();
  });
});

 it("无PN图片仅完成真实分片流程，不自动调用图库登记", async () => {
  const input = file(50); const api = server(input); api.session.pn_id = null;
  const session = await uploadResumableFile(input, {});
  expect(session.status).toBe("completed");
  expect(api.events.some((event) => event === "POST /api/images")).toBe(false);
  expect(JSON.parse(String(api.fetchMock.mock.calls[0][1]?.body)).pn_id).toBeUndefined();
});
