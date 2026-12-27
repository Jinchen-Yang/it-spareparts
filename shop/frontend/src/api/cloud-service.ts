import { ApiError, request } from "./client.ts";
import { endpoint } from "./registry.ts";

export interface CloudServiceStatus {
  state: "ready" | "paused";
  reason_code: "debt" | "unavailable" | "authentication" | null;
  message: string;
  paused_at: string | null;
  next_probe_at: string | null;
  last_probe_at: string | null;
  recovered_at: string | null;
}
export const getCloudServiceStatus = endpoint(
  { method: "GET", path: "/api/system/cloud-images", summary: "读取图片服务暂停与恢复状态", pages: ["全局上传队列", "PN 详情", "PN 别名合并"], response: "CloudServiceStatus { state, reason_code, message, paused_at, next_probe_at, last_probe_at, recovered_at }", notes: "认证只读；展示安全中文原因和下次检查时间，不返回云地址、凭据或原始错误。低频恢复探测由后台执行。" },
  (signal?: AbortSignal) => request<CloudServiceStatus>("/api/system/cloud-images", { signal }),
);
export const CLOUD_SERVICE_PAUSED_EVENT = "shop:cloud-service-paused";
export function isCloudServicePaused(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 503 && !!error.detail && typeof error.detail === "object"
    && "code" in error.detail && error.detail.code === "cloud_paused";
}
export function announceCloudServicePause(message: string) {
  if (typeof window !== "undefined") window.dispatchEvent(new CustomEvent(CLOUD_SERVICE_PAUSED_EVENT, { detail: { message } }));
}
