import { ApiError, request } from "./client.ts";
import { shopUrl } from "../deployment.ts";
import { endpoint } from "./registry.ts";
import type { ImageRegistration, ImageUpdate, ImageUpdateResult, UploadTicket } from "./image-types.ts";

export type * from "./image-types.ts";

export const MAX_IMAGE_BYTES = 20 * 1024 * 1024;
export const IMAGE_MIME_TYPES = ["image/jpeg", "image/png", "image/webp"] as const;

export const signUpload = endpoint(
  { method: "POST", path: "/api/uploads/sign", summary: "获取单张图片的 OSS 直传签名", pages: ["商品列表", "PN 详情", "批量上传", "手机拍照建档"], request: "{ filename, bytes, content_type, pn_id? }", response: "UploadTicket { upload_id, method, url, fields, headers, expires_at, max_bytes }", notes: "已知归属时绑定 pn_id；手机首张可暂不绑定。JPEG / PNG / WebP，单张最多 20 MiB；浏览器直传，不向 OSS 附带系统 cookie 或 CSRF 令牌。" },
  (input: { filename: string; bytes: number; content_type: string; pn_id?: string }, signal?: AbortSignal) => request<UploadTicket>("/api/uploads/sign", { method: "POST", body: input, signal }),
);

export const registerImage = endpoint(
  { method: "POST", path: "/api/images", summary: "OSS 上传完成后登记到 PN 图集", pages: ["商品列表", "PN 详情", "批量上传", "手机拍照建档"], request: "{ upload_id, pn_id, source: phone|upload, is_defect? }", response: "ImageRegistration { image, duplicate, restored, gallery_revision }", notes: "新建 201；去重或恢复 200。同 PN 内按文件内容去重，上传成功后才能登记；登记失败可使用原 upload_id 重试。" },
  (input: { upload_id: string; pn_id: string; source: "phone" | "upload"; is_defect?: boolean }, signal?: AbortSignal) => request<ImageRegistration>("/api/images", { method: "POST", body: input, signal, timeoutMs: 200_000 }),
);

export const updateImage = endpoint(
  { method: "PATCH", path: "/api/images/{id}", summary: "排序、选择通用主图、标记瑕疵或移入图集", pages: ["PN 详情"], request: "{ expected_revision, sort_order?, is_defect?, status?: gallery }", response: "ImageUpdateResult { image, gallery_revision }", notes: "sort_order 是含瑕疵图的完整图库的零起始位置；非瑕疵图移到 0 即通用主图。候选图转入时只传 status。409 后重新读取 PN 详情，不自动重放修改。" },
  (id: string, input: ImageUpdate, signal?: AbortSignal) => request<ImageUpdateResult>(`/api/images/${encodeURIComponent(id)}`, { method: "PATCH", body: input, signal }),
);

export const deleteImage = endpoint(
  { method: "DELETE", path: "/api/images/{id}", summary: "软删除 PN 图片或候选图", pages: ["PN 详情"], request: 'header If-Match: "<gallery_revision>"', response: "204，无响应体；ETag 为新版本", notes: "缺失版本为 428，版本冲突为 409；前端成功或冲突后刷新 PN 详情。" },
  (id: string, revision: number, signal?: AbortSignal) => request<void>(`/api/images/${encodeURIComponent(id)}`, { method: "DELETE", headers: { "If-Match": `"${revision}"` }, signal }),
);

/** 与系统 API 客户端分开：OSS 只收到签名字段和文件，不收到会话凭据。 */
export async function uploadToOss(file: File, ticket: UploadTicket, signal?: AbortSignal, onProgress?: (percent: number) => void): Promise<void> {
  if (file.size > ticket.max_bytes) throw new ApiError(413, "图片超过本次上传允许的大小，请重新选择。");
  const form = new FormData();
  for (const [key, value] of Object.entries(ticket.fields)) form.append(key, value);
  form.append("file", file);
  // XHR 的 withCredentials=false 仅限制跨源凭据；同源地址仍会带会话 cookie。
  // 本地假存储等同源入口必须使用 fetch 的 credentials:omit，不能为进度泄露会话。
  const sameOrigin = typeof window !== "undefined" && new URL(ticket.url, window.location.href).origin === window.location.origin;
  if (onProgress && !sameOrigin) return uploadWithProgress(form, ticket, signal, onProgress);
  onProgress?.(0);
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) controller.abort();
  signal?.addEventListener("abort", abort, { once: true });
  let timedOut = false;
  const timeout = setTimeout(() => { timedOut = true; controller.abort(); }, 120_000);
  try {
    const response = await fetch(shopUrl(ticket.url), {
      method: ticket.method,
      body: form,
      headers: ticket.headers,
      credentials: "omit",
      mode: "cors",
      redirect: "error",
      referrerPolicy: "no-referrer",
      signal: controller.signal,
    });
    if (!response.ok) throw new ApiError(response.status, "图片直传失败，请重试。");
    onProgress?.(100);
  } catch (error) {
    if (signal?.aborted || error instanceof ApiError) throw error;
    throw new ApiError(0, timedOut ? "图片上传超时，请检查网络后重试。" : "图片直传连接失败，请检查网络后重试。");
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}

/** XHR 提供浏览器原生上传进度；凭据保持关闭，只使用服务端签发的 OSS 字段。 */
function uploadWithProgress(form: FormData, ticket: UploadTicket, signal: AbortSignal | undefined, onProgress: (percent: number) => void): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(new DOMException("已取消上传", "AbortError")); return; }
    const xhr = new XMLHttpRequest();
    let settled = false;
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true;
      signal?.removeEventListener("abort", abort);
      if (error) reject(error); else resolve();
    };
    const abort = () => { xhr.abort(); finish(new DOMException("已取消上传", "AbortError")); };
    xhr.open(ticket.method, ticket.url);
    xhr.withCredentials = false;
    xhr.timeout = 120_000;
    for (const [key, value] of Object.entries(ticket.headers)) xhr.setRequestHeader(key, value);
    xhr.upload.onprogress = (event) => { if (event.lengthComputable && event.total > 0) onProgress(Math.min(100, Math.round(event.loaded / event.total * 100))); };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) { onProgress(100); finish(); }
      else finish(new ApiError(xhr.status, "图片直传失败，请重试。"));
    };
    xhr.onerror = () => finish(new ApiError(0, "图片直传连接失败，请检查网络后重试。"));
    xhr.ontimeout = () => finish(new ApiError(0, "图片上传超时，请检查网络后重试。"));
    xhr.onabort = () => finish(new DOMException("已取消上传", "AbortError"));
    signal?.addEventListener("abort", abort, { once: true });
    xhr.send(form);
  });
}
