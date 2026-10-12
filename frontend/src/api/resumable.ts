import { ApiError, request } from "./client.ts";
import { isCloudServicePaused } from "./cloud-service.ts";
import { IMAGE_MIME_TYPES, MAX_IMAGE_BYTES, registerImage } from "./images.ts";
import type { ImageRegistration } from "./image-types.ts";
import { endpoint } from "./registry.ts";

export const RESUMABLE_PART_BYTES = 1024 * 1024;
export interface ResumablePart { part_number: number; etag: string; size_bytes: number }
export interface ResumableSession {
  upload_id: string;
  status: "uploading" | "completing" | "completed" | "cancelled" | "expired";
  part_size: number;
  parts: ResumablePart[];
  expires_at: string;
  bytes: number;
  filename: string;
  content_type: string;
  pn_id: string | null;
}
export interface ResumablePartTicket { url: string; headers: Record<string, string>; expires_at: string }
export interface ResumableFingerprint { name: string; size: number; type: string; lastModified: number; sha256: string }
/** Only file identity and app IDs are persisted; never persist signed URLs or trust cached ETags. */
export interface ResumableUploadState { clientRequestId: string; uploadId?: string; pnId?: string; fingerprint?: ResumableFingerprint }
export interface ResumableUploadOptions {
  pnId: string;
  source?: "phone" | "upload";
  isDefect?: boolean;
  state?: ResumableUploadState;
  signal?: AbortSignal;
  onState?: (state: ResumableUploadState) => void | Promise<void>;
  onProgress?: (progress: { loaded: number; total: number }) => void;
  onStage?: (stage: "signing" | "uploading" | "registering") => void;
}
export type ResumableFileOptions = Omit<ResumableUploadOptions, "pnId"> & { pnId?: string };
export class ResumableUploadError extends ApiError {
  code: "expired" | "cancelled" | "file_mismatch" | "invalid_session" | "unsafe_url";
  restartRequired: boolean;
  constructor(code: ResumableUploadError["code"], message: string, restartRequired = false) {
    super(code === "expired" ? 410 : 409, message);
    this.name = "ResumableUploadError";
    this.code = code;
    this.restartRequired = restartRequired;
  }
}

export const createResumableUpload = endpoint(
  { method: "POST", path: "/api/uploads/resumable", summary: "幂等创建图片分片上传会话", pages: ["全局上传队列"], request: "{ client_request_id, filename, bytes, content_type, pn_id? }", response: "ResumableSession { upload_id, status, part_size, parts, expires_at, bytes, filename, content_type, pn_id }", notes: "相同 client_request_id 和内容元数据返回同一会话；每片 1 MiB，图片最多 20 MiB。原图分片直传 OSS。" },
  (input: { client_request_id: string; filename: string; bytes: number; content_type: string; pn_id?: string }, signal?: AbortSignal) => request<ResumableSession>("/api/uploads/resumable", { method: "POST", body: input, signal }),
);
export const getResumableUpload = endpoint(
  { method: "GET", path: "/api/uploads/{id}/resumable", summary: "核对 OSS 已上传分片与会话状态", pages: ["全局上传队列"], response: "ResumableSession，parts 来自 OSS ListParts", notes: "暂停后恢复以服务端分片列表为准，仅续传缺片；失效会话需要明确重新上传。" },
  (id: string, signal?: AbortSignal) => request<ResumableSession>(`/api/uploads/${encodeURIComponent(id)}/resumable`, { signal }),
);
export const signResumablePart = endpoint(
  { method: "POST", path: "/api/uploads/{id}/parts/{number}/sign", summary: "签发单片 OSS PUT 地址", pages: ["全局上传队列"], response: "{ url, headers, expires_at }", notes: "签名绑定分片序号和大小；过期重签前先核对 OSS 已完成片，不携带应用 cookie 或 CSRF。" },
  (id: string, number: number, signal?: AbortSignal) => request<ResumablePartTicket>(`/api/uploads/${encodeURIComponent(id)}/parts/${number}/sign`, { method: "POST", signal }),
);
export const completeResumableUpload = endpoint(
  { method: "POST", path: "/api/uploads/{id}/complete", summary: "幂等合并 OSS 图片分片", pages: ["全局上传队列"], response: "ResumableSession", notes: "无请求体；服务端核对真实分片后合并。结果未知时查询会话并以原 upload_id 重试，不重传整图。" },
  (id: string, signal?: AbortSignal) => request<ResumableSession>(`/api/uploads/${encodeURIComponent(id)}/complete`, { method: "POST", signal, timeoutMs: 200_000 }),
);
export const deleteResumableUpload = endpoint(
  { method: "DELETE", path: "/api/uploads/{id}/resumable", summary: "取消分片会话并清理未完成分片", pages: ["全局上传队列"], response: "204，无响应体", notes: "仅明确取消时调用；暂停只 abort 当前请求，不删除已上传分片。" },
  (id: string, signal?: AbortSignal) => request<void>(`/api/uploads/${encodeURIComponent(id)}/resumable`, { method: "DELETE", signal }),
);

function assertActive(signal?: AbortSignal) {
  if (signal?.aborted) throw new DOMException("上传已暂停", "AbortError");
}
function retryable(error: unknown) {
  if (isCloudServicePaused(error)) return false;
  return error instanceof ApiError && !(error instanceof ResumableUploadError) && (error.status === 0 || [408, 425, 429].includes(error.status) || error.status >= 500);
}
function waitRetry(attempt: number, signal?: AbortSignal) {
  assertActive(signal);
  return new Promise<void>((resolve, reject) => {
    const finish = () => { signal?.removeEventListener("abort", abort); resolve(); };
    const timer = setTimeout(finish, Math.min(250 * 2 ** attempt, 2000));
    const abort = () => { clearTimeout(timer); signal?.removeEventListener("abort", abort); reject(new DOMException("上传已暂停", "AbortError")); };
    signal?.addEventListener("abort", abort, { once: true });
  });
}
async function retry<T>(operation: () => Promise<T>, signal?: AbortSignal): Promise<T> {
  for (let attempt = 0; ; attempt += 1) {
    assertActive(signal);
    try { return await operation(); }
    catch (error) { assertActive(signal); if (attempt >= 2 || !retryable(error)) throw error; await waitRetry(attempt, signal); }
  }
}
async function sessionRequest<T>(operation: () => Promise<T>): Promise<T> {
  try { return await operation(); }
  catch (error) {
    if (error instanceof ApiError && [404, 410].includes(error.status) && !(error instanceof ResumableUploadError)) throw new ResumableUploadError("expired", "原上传会话已失效，请明确重新上传。", true);
    throw error;
  }
}
function stateError(session: ResumableSession) {
  if (session.status === "expired") throw new ResumableUploadError("expired", "上传会话已过期，请明确重新上传这张图片。", true);
  if (session.status === "cancelled") throw new ResumableUploadError("cancelled", "上传会话已取消，请重新选择上传。", true);
}
function validateSession(session: ResumableSession, file: ResumableFingerprint, pnId: string | undefined, uploadId?: string): ResumableSession {
  if (!session || !session.upload_id || (uploadId && session.upload_id !== uploadId) || session.bytes !== file.size || session.filename !== file.name.trim() || session.content_type !== file.type || session.pn_id !== (pnId ?? null) || session.part_size !== RESUMABLE_PART_BYTES || !Array.isArray(session.parts) || !["uploading", "completing", "completed", "cancelled", "expired"].includes(session.status)) {
    throw new ResumableUploadError("invalid_session", "上传会话与当前图片不一致，已停止续传。", true);
  }
  stateError(session);
  const seen = new Set<number>();
  for (const part of session.parts) {
    if (!part || typeof part !== "object") throw new ResumableUploadError("invalid_session", "服务端分片记录无效，已停止续传。");
    const expected = Math.min(RESUMABLE_PART_BYTES, file.size - (part.part_number - 1) * RESUMABLE_PART_BYTES);
    if (!Number.isInteger(part.part_number) || part.part_number < 1 || expected <= 0 || seen.has(part.part_number) || part.size_bytes !== expected || typeof part.etag !== "string" || !part.etag.length) {
      throw new ResumableUploadError("invalid_session", "服务端分片记录不完整，已停止续传，请稍后核对。");
    }
    seen.add(part.part_number);
  }
  return { ...session, parts: [...session.parts].sort((a, b) => a.part_number - b.part_number) };
}
function committedBytes(session: ResumableSession) {
  return session.status === "completed" ? session.bytes : session.parts.reduce((total, part) => total + part.size_bytes, 0);
}
async function fingerprint(file: File, signal?: AbortSignal): Promise<ResumableFingerprint> {
  assertActive(signal);
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  assertActive(signal);
  return { name: file.name, size: file.size, type: file.type, lastModified: file.lastModified, sha256: Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("") };
}
function validateTicket(ticket: ResumablePartTicket, partNumber: number): URL {
  let url: URL;
  try { url = new URL(ticket.url); } catch { throw new ResumableUploadError("unsafe_url", "上传签名地址无效。", false); }
  if (url.protocol !== "https:" || url.username || url.password || url.hash || (typeof location !== "undefined" && url.origin === location.origin) || url.searchParams.get("partNumber") !== String(partNumber)) {
    throw new ResumableUploadError("unsafe_url", "分片上传必须使用跨源 HTTPS OSS 签名地址。", false);
  }
  for (const [name, value] of Object.entries(ticket.headers || {})) {
    if (!/^(?:content-type|content-md5|x-oss-[a-z0-9-]+)$/i.test(name) || typeof value !== "string" || /[\r\n]/.test(value)) throw new ResumableUploadError("unsafe_url", "上传签名包含不允许的请求头。", false);
  }
  const expires = Date.parse(ticket.expires_at);
  if (!Number.isFinite(expires)) throw new ResumableUploadError("unsafe_url", "上传签名有效期无效。", false);
  if (expires <= Date.now()) throw new ApiError(403, "分片签名已过期，需要重新签名。");
  return url;
}

/** One actual OSS PUT. Late events after abort/settlement cannot update progress or resolve a new attempt. */
export function uploadResumablePart(blob: Blob, ticket: ResumablePartTicket, partNumber: number, signal?: AbortSignal, onProgress?: (loaded: number) => void): Promise<void> {
  const signedUrl = validateTicket(ticket, partNumber);
  return new Promise((resolve, reject) => {
    assertActive(signal);
    const xhr = new XMLHttpRequest();
    let settled = false;
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true;
      signal?.removeEventListener("abort", abort);
      if (error) reject(error); else resolve();
    };
    const abort = () => { finish(new DOMException("上传已暂停", "AbortError")); xhr.abort(); };
    xhr.open("PUT", signedUrl.href);
    xhr.withCredentials = false;
    xhr.timeout = 120_000;
    for (const [name, value] of Object.entries(ticket.headers || {})) xhr.setRequestHeader(name, value);
    xhr.upload.onprogress = (event) => { if (!settled && !signal?.aborted) onProgress?.(Math.max(0, Math.min(blob.size, event.loaded))); };
    xhr.onload = () => {
      if (settled || signal?.aborted) return;
      try {
        if (xhr.responseURL && new URL(xhr.responseURL).origin !== signedUrl.origin) { finish(new ResumableUploadError("unsafe_url", "上传目标发生异常跳转，已停止续传。")); return; }
      } catch { finish(new ResumableUploadError("unsafe_url", "上传响应地址无效，已停止续传。")); return; }
      if (xhr.status >= 200 && xhr.status < 300) { onProgress?.(blob.size); finish(); }
      else finish(new ApiError(xhr.status, "分片上传尚未确认，将核对已保存分片。"));
    };
    xhr.onerror = () => finish(new ApiError(0, "分片上传连接中断，已完成片会保留。"));
    xhr.ontimeout = () => finish(new ApiError(0, "分片上传超时，已完成片会保留。"));
    xhr.onabort = () => finish(new DOMException("上传已暂停", "AbortError"));
    signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted) { abort(); return; }
    try { xhr.send(blob); }
    catch { finish(new ApiError(0, "分片上传连接失败，已完成片会保留。")); }
  });
}

export async function uploadResumableFile(file: File, options: ResumableFileOptions): Promise<ResumableSession> {
  const { signal } = options;
  assertActive(signal);
  if (!IMAGE_MIME_TYPES.some((type) => type === file.type) || file.size < 1 || file.size > MAX_IMAGE_BYTES || !file.name.trim() || file.name.trim().length > 255 || /[/\\\0]/.test(file.name)) throw new ApiError(422, "请上传有效的 JPEG、PNG 或 WebP 图片，单张不超过 20 MiB。");
  let state: ResumableUploadState = { ...options.state, clientRequestId: options.state?.clientRequestId || crypto.randomUUID() };
  if (state.uploadId && !state.fingerprint) throw new ResumableUploadError("file_mismatch", "缺少原图片校验信息，不能把新文件混入已上传分片。", true);
  if (state.pnId && state.pnId !== options.pnId) throw new ResumableUploadError("file_mismatch", "上传队列所属商品已改变，不能继续原分片会话。", true);
  options.onStage?.("signing");
  const fileId = await fingerprint(file, signal);
  if (state.fingerprint && ["name", "size", "type", "sha256"].some((key) => state.fingerprint![key as keyof ResumableFingerprint] !== fileId[key as keyof ResumableFingerprint])) throw new ResumableUploadError("file_mismatch", "当前文件内容与原图片不同，已停止续传。", true);
  const save = async (patch: Partial<ResumableUploadState>) => {
    state = { ...state, ...patch };
    await options.onState?.({ ...state, fingerprint: state.fingerprint && { ...state.fingerprint } });
    assertActive(signal);
  };
  await save({ fingerprint: fileId, pnId: options.pnId });
  const report = (session: ResumableSession, extra = 0) => { if (!signal?.aborted) options.onProgress?.({ loaded: Math.min(file.size, committedBytes(session) + extra), total: file.size }); };
  const check = (session: ResumableSession) => validateSession(session, fileId, options.pnId, state.uploadId);
  const reconcile = async () => {
    try {
      const session = check(await retry(() => getResumableUpload(state.uploadId!, signal), signal));
      report(session);
      return session;
    } catch (error) {
      if (error instanceof ApiError && [404, 410].includes(error.status) && !(error instanceof ResumableUploadError)) throw new ResumableUploadError("expired", "原上传会话已失效，请明确重新上传。", true);
      throw error;
    }
  };
  let session: ResumableSession;
  if (state.uploadId) session = await reconcile();
  else {
    session = check(await retry(() => createResumableUpload({ client_request_id: state.clientRequestId, filename: file.name.trim(), bytes: file.size, content_type: file.type, pn_id: options.pnId }, signal), signal));
    await save({ uploadId: session.upload_id });
    report(session);
  }
  options.onStage?.("uploading");
  while (session.status === "uploading" && committedBytes(session) < file.size) {
    const present = new Set(session.parts.map((part) => part.part_number));
    const number = Array.from({ length: Math.ceil(file.size / RESUMABLE_PART_BYTES) }, (_, index) => index + 1).find((part) => !present.has(part))!;
    for (let attempt = 0; ; attempt += 1) {
      assertActive(signal);
      let failure: unknown;
      try {
        const ticket = await sessionRequest(() => retry(() => signResumablePart(state.uploadId!, number, signal), signal));
        assertActive(signal);
        const start = (number - 1) * RESUMABLE_PART_BYTES;
        await uploadResumablePart(file.slice(start, Math.min(start + RESUMABLE_PART_BYTES, file.size)), ticket, number, signal, (loaded) => report(session, loaded));
      } catch (error) {
        assertActive(signal);
        if (!(retryable(error) || error instanceof ApiError && error.status === 403 && !(error instanceof ResumableUploadError))) throw error;
        failure = error;
      }
      session = await reconcile();
      if (session.status !== "uploading" || session.parts.some((part) => part.part_number === number)) break;
      if (attempt >= 2) throw failure || new ApiError(0, "分片尚未在服务端确认，请稍后继续上传。");
      await waitRetry(attempt, signal);
    }
  }
  options.onStage?.("registering");
  for (let attempt = 0; session.status !== "completed"; attempt += 1) {
    assertActive(signal);
    try { session = check(await sessionRequest(() => completeResumableUpload(state.uploadId!, signal))); }
    catch (error) { assertActive(signal); if (!(retryable(error) || error instanceof ApiError && error.status === 409 && !(error instanceof ResumableUploadError))) throw error; }
    if (session.status === "completed") break;
    session = await reconcile();
    if (session.status === "completed") break;
    if (attempt >= 2) throw new ApiError(0, "图片分片已保存，合并结果尚未确认，请稍后继续。");
    await waitRetry(attempt, signal);
  }
  report(session);
  assertActive(signal);
  return session;
}

/** Existing PN uploads retain their registration contract; intake can stop after durable multipart completion. */
export async function uploadResumable(file: File, options: ResumableUploadOptions & { pnId: string }): Promise<ImageRegistration> {
  const session = await uploadResumableFile(file, options);
  return sessionRequest(() => retry(() => registerImage({ upload_id: session.upload_id, pn_id: options.pnId, source: options.source || "upload", is_defect: options.isDefect }, options.signal), options.signal));
}

/** Explicit cancellation, unlike pause, removes the server multipart session. */
export async function cancelResumable(state: ResumableUploadState, signal?: AbortSignal): Promise<void> {
  assertActive(signal);
  let id = state.uploadId;
  if (!id && state.fingerprint) {
    const file = state.fingerprint;
    const session = await retry(() => createResumableUpload({ client_request_id: state.clientRequestId, filename: file.name.trim(), bytes: file.size, content_type: file.type, pn_id: state.pnId }, signal), signal);
    id = session.upload_id;
  }
  if (!id) return;
  try { await retry(() => deleteResumableUpload(id!, signal), signal); }
  catch (error) { if (!(error instanceof ApiError && [404, 410].includes(error.status))) throw error; }
}
