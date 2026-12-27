import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { Grade } from "./types.ts";

export interface BundleLimits { max_images: number; max_bytes: number; part_max_images: number; part_max_bytes: number }
export interface BundleOptions { pn_id: string; grade: Grade; gallery_revision: number; image_count: number; total_bytes: number; watermark_available: boolean; limits: BundleLimits }
export interface ImageBundle {
  id: string; pn_id: string; grade: Grade; gallery_revision: number; watermark: boolean;
  status: "queued" | "running" | "done" | "failed"; image_count: number; total_bytes: number;
  archives: { part: number; filename: string; image_count: number; bytes: number; url: string; expires_at: string }[];
  error: string | null; expires_at: string | null;
}

export const getBundleOptions = endpoint(
  { method: "GET", path: "/api/pn/{id}/bundle", summary: "读取当前好坏件的图片导出数量、资源限制与水印可用性", pages: ["手机商品"], request: "query: grade=good|bad", response: "BundleOptions { pn_id, grade, gallery_revision, image_count, total_bytes, watermark_available, limits }", notes: "数量限制只针对一次任务，不限制图库总张数。好件不含瑕疵，坏件含瑕疵；不导出候选或已删除图片。" },
  (id: string, grade: Grade, signal?: AbortSignal) => request<BundleOptions>(`/api/pn/${encodeURIComponent(id)}/bundle?grade=${grade}`, { signal }),
);
export const createBundle = endpoint(
  { method: "POST", path: "/api/pn/{id}/bundle", summary: "创建图片 ZIP 导出任务", pages: ["手机商品"], request: "{ grade, expected_revision, watermark, image_ids?: UUID[] }", response: "202，ImageBundle", notes: "省略 image_ids 表示该视图全部图片；可选子集分批导出。409 需刷新图集后重新选择。水印仅作用于导出副本，默认关闭。" },
  (id: string, input: { grade: Grade; expected_revision: number; watermark: boolean; image_ids?: string[] }, signal?: AbortSignal) => request<ImageBundle>(`/api/pn/${encodeURIComponent(id)}/bundle`, { method: "POST", body: input, signal }),
);
export const getBundle = endpoint(
  { method: "GET", path: "/api/bundles/{id}", summary: "查询本人的图片导出进度和分包下载链接", pages: ["手机商品"], response: "ImageBundle { id, status, grade, gallery_revision, image_count, total_bytes, archives, error, expires_at }", notes: "完成后逐包直接打开临时 OSS 签名地址，不把 ZIP 读入前端内存；过期 410 后可重新生成。" },
  (id: string, signal?: AbortSignal) => request<ImageBundle>(`/api/bundles/${encodeURIComponent(id)}`, { signal }),
);
