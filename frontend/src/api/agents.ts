import { request } from "./client.ts";
import { endpoint } from "./registry.ts";

export interface ResearchJob {
  id: string; pn_id: string; status: "queued" | "running" | "done" | "failed"; attempts: number;
  error: string | null; created_at: string; started_at: string | null; finished_at: string | null;
}
export interface FieldProposal { field: string; value: string | Record<string, unknown>; confidence: number; source_urls: string[]; eligible: boolean }
export interface ImageProposal { url: string; source_url: string; confidence: number; eligible: boolean; has_foreign_watermark?: boolean }
export interface ImageResult { image_id?: string; source_url?: string; status: string; duplicate?: boolean; error?: string; preserved_original_image_id?: string }
export interface AgentRun {
  id: string; job_id: string; pn_id: string; attempt: number; status: "running" | "done" | "failed" | "expired";
  threshold: number; pn_revision: number; steps: { node: string; input?: unknown; output?: unknown; error?: string }[];
  result: { fields?: FieldProposal[]; images?: ImageProposal[]; applied_fields?: string[]; skipped_fields?: string[]; missing_image?: boolean; image_results?: ImageResult[] };
  models: Record<string, { provider?: string; model?: string }>; cost_tokens: number; error: string | null; created_at: string; finished_at: string | null;
}
export interface ResearchHistory { latest_job: ResearchJob | null; runs: AgentRun[]; threshold: number }
export const refillPn = endpoint(
  { method: "POST", path: "/api/pn/{id}/refill", summary: "请求补全 PN 资料并查找图片", pages: ["PN 详情", "手机商品"], response: "202，{ job: ResearchJob, created, message }", notes: "无请求体；同 PN 24 小时内复用已有任务，不支持强制绕过。新建 PN 会自动排队。" },
  (id: string, signal?: AbortSignal) => request<{ job: ResearchJob; created: boolean; message: string }>(`/api/pn/${encodeURIComponent(id)}/refill`, { method: "POST", signal }),
);
export const getResearchHistory = endpoint(
  { method: "GET", path: "/api/pn/{id}/runs", summary: "查看 PN 最近补全任务及运行记录", pages: ["PN 详情", "手机商品"], request: "query: limit=20（1–100）", response: "ResearchHistory { latest_job, runs, threshold }", notes: "记录阈值、来源、实际生效和跳过字段、候选图片、节点过程及 token 用量。图片只展示 OSS 图库中的结果，不自动加载来源站图片。" },
  (id: string, signal?: AbortSignal, limit = 20) => request<ResearchHistory>(`/api/pn/${encodeURIComponent(id)}/runs?limit=${limit}`, { signal }),
);
export const getAgentRun = endpoint(
  { method: "GET", path: "/api/agent-runs/{id}", summary: "读取单次补全运行详情", pages: ["PN 详情", "手机商品"], response: "AgentRun { status, steps, result, models, cost_tokens, threshold, error }" },
  (id: string, signal?: AbortSignal) => request<AgentRun>(`/api/agent-runs/${encodeURIComponent(id)}`, { signal }),
);
