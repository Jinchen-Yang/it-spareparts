import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { PnCandidate } from "./recognize";

export type InboxStatus = "receiving" | "ready" | "assigning" | "assigned" | "failed" | "deleted";
export interface InboxActor { id: string; username: string }
export interface InboxItem {
  id: string; upload_id: string; group_id: string | null; client_order?: number; source: "phone" | "upload"; filename: string;
  status: InboxStatus; revision: number; processing_stage: "receive" | "thumbnail" | "recognize" | "archive" | null;
  task_status: "queued" | "running" | "waiting_cloud" | "failed" | "done" | null;
  error_code?: string | null; error_message?: string | null; created_at: string; updated_at: string;
  uploaded_by: InboxActor; claimed_by?: InboxActor | null; claim_expires_at?: string | null;
  classified_by?: InboxActor | null; pn_id?: string | null; image_id?: string | null;
  url?: string | null; thumb_url?: string | null; width?: number | null; height?: number | null; bytes: number;
  candidates: PnCandidate[]; recognition_requested?: boolean; recognition_status: "pending" | "done" | "failed"; recognition_error?: string | null;
  /** 识别物品的规范大类与置信度；旧数据或模型未给出时为 null。 */
  recognition_item_category?: string | null; recognition_category_confidence?: number | null;
}
export interface InboxPageResult { items: InboxItem[]; total: number; page: number; page_size: number }
export interface InboxQuery { status?: "unassigned" | "all" | InboxStatus; mine?: boolean; page?: number; page_size?: number; group_id?: string }
export interface InboxReceive { upload_id: string; group_id?: string; client_order?: number; source: "phone" | "upload"; target_pn_id?: string; recognize?: boolean; is_defect?: boolean }
const pages = ["共享图片收件箱", "手机拍照建档", "批量上传"];
export const receiveInbox = endpoint({ method: "POST", path: "/api/inbox", pages, summary: "把本人完整上传交给共享收件箱后台接收", request: "{ upload_id, group_id?, client_order?, source, target_pn_id?, recognize?, is_defect? }", response: "InboxItem，202", notes: "原 upload_id 幂等。receiving 不等于图片已持久保存；ready 后全员可接手。明确 target_pn_id 才自动后台归档，文件名与识别不自动决定归属。" },
  (input: InboxReceive, signal?: AbortSignal) => request<InboxItem>("/api/inbox", { method: "POST", body: input, signal }));
export const listInbox = endpoint({ method: "GET", path: "/api/inbox", pages, summary: "分页读取员工共享图片待办", request: "query: status, mine, group_id, page, page_size", response: "{items: InboxItem[],total,page,page_size}", notes: "浏览器本地未传完文件不在共享待办中；mine 按上传人筛选；指定 group_id 后按不可变 client_order、创建时间和 ID 升序。" },
  (query: InboxQuery = {}, signal?: AbortSignal) => { const params = new URLSearchParams(); for (const [key,value] of Object.entries(query)) if (value !== undefined) params.set(key,String(value)); return request<InboxPageResult>(`/api/inbox?${params}`, { signal }); });
export const getInbox = endpoint({ method: "GET", path: "/api/inbox/{id}", pages, summary: "读取共享图片状态、候选与领取信息", response: "InboxItem" },
  (id: string, signal?: AbortSignal, timeoutMs?: number) => request<InboxItem>(`/api/inbox/${encodeURIComponent(id)}`, { signal, timeoutMs }));
export const recognizeInbox = endpoint({ method: "POST", path: "/api/inbox/{id}/recognize", pages, summary: "明确请求后台识别 PN", request: "{expected_revision}", response: "InboxItem", notes: "服务端保存结果，离页继续；必须人工确认归属。" },
  (id: string, revision: number, signal?: AbortSignal) => request<InboxItem>(`/api/inbox/${encodeURIComponent(id)}/recognize`, { method: "POST", body: { expected_revision: revision }, signal }));
export const claimInbox = endpoint({ method: "POST", path: "/api/inbox/{id}/claim", pages, summary: "领取或明确接管图片归类", request: "{expected_revision,take_over?}", response: "InboxItem" },
  (id: string, revision: number, takeOver = false, signal?: AbortSignal) => request<InboxItem>(`/api/inbox/${encodeURIComponent(id)}/claim`, { method: "POST", body: { expected_revision: revision, take_over: takeOver }, signal }));
export const releaseInbox = endpoint({ method: "DELETE", path: "/api/inbox/{id}/claim", pages, summary: "释放图片待办领取", request: "query: expected_revision", response: "InboxItem" },
  (id: string, revision: number, signal?: AbortSignal) => request<InboxItem>(`/api/inbox/${encodeURIComponent(id)}/claim?expected_revision=${revision}`, { method: "DELETE", signal }));
export interface InboxConfirm { expected_revision: number; idempotency_key: string; pn_id?: string; new_pn?: string; is_defect?: boolean }
export const confirmInbox = endpoint({ method: "POST", path: "/api/inbox/{id}/confirm", pages, summary: "人工确认共享照片归入已有或新建 PN", request: "{expected_revision,idempotency_key,pn_id? | new_pn?,is_defect?}", response: "InboxItem，202", notes: "目标二选一；未知结果重试相同键与目标。接收后后台登记，不能把 assigning 当成已归档。新 PN 冲突需人工选择已有商品。" },
  (id: string, input: InboxConfirm, signal?: AbortSignal) => request<InboxItem>(`/api/inbox/${encodeURIComponent(id)}/confirm`, { method: "POST", body: input, signal }));
export const retryInbox = endpoint({ method: "POST", path: "/api/inbox/{id}/retry", pages, summary: "重试共享图片后台失败步骤", request: "{expected_revision}", response: "InboxItem" },
  (id: string, revision: number, signal?: AbortSignal) => request<InboxItem>(`/api/inbox/${encodeURIComponent(id)}/retry`, { method: "POST", body: { expected_revision: revision }, signal }));
export const deleteInbox = endpoint({ method: "DELETE", path: "/api/inbox/{id}", pages, summary: "有审计地移除尚未归类的共享图片", request: "query: expected_revision", response: "InboxItem" },
  (id: string, revision: number, signal?: AbortSignal) => request<InboxItem>(`/api/inbox/${encodeURIComponent(id)}?expected_revision=${revision}`, { method: "DELETE", signal }));
