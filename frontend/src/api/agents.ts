import { request } from "./client.ts";
import { endpoint } from "./registry.ts";

export interface ResearchJob {
  id: string; pn_id: string; status: "queued" | "running" | "done" | "failed" | "paused" | "cancelled"; attempts: number;
  manual_request_id: string | null;
  capabilities?: ResearchCapability[];
  error: string | null; created_at: string; started_at: string | null; finished_at: string | null;
}
export type ResearchCapability = "text" | "images";
export interface ManualResearchInput { request_id: string; capabilities: [ResearchCapability]; max_searches: number }
export interface FieldProposal { field: string; value: string | Record<string, unknown>; confidence: number; source_urls: string[]; eligible: boolean }
export interface ImageProposal { url: string; source_url: string; confidence: number; eligible: boolean; has_foreign_watermark?: boolean }
export interface ImageResult { image_id?: string; source_url?: string; status: string; duplicate?: boolean; error?: string; preserved_original_image_id?: string }
export interface AgentRun {
  id: string; job_id: string; pn_id: string; attempt: number; status: "running" | "done" | "failed" | "expired" | "waiting_cloud";
  threshold: number; pn_revision: number; steps: { node: string; input?: unknown; output?: unknown; error?: string }[];
  result: { fields?: FieldProposal[]; images?: ImageProposal[]; applied_fields?: string[]; skipped_fields?: string[]; missing_image?: boolean; image_results?: ImageResult[] };
  models: Record<string, { provider?: string; model?: string }>; cost_tokens: number; error: string | null; created_at: string; finished_at: string | null;
}
export interface AiImageRecovery {
  image_id: string; status: "pending" | "running" | "done" | "failed" | "skipped";
  attempts: number; error_code: string | null; message: string; updated_at: string;
}
export interface ResearchHistory { latest_job: ResearchJob | null; active_jobs?: ResearchJob[]; runs: AgentRun[]; threshold: number; image_recoveries?: AiImageRecovery[] }
export const refillPn = endpoint(
  { method: "POST", path: "/api/pn/{id}/refill", summary: "人工请求补全 PN 文字或查找图片", pages: ["PN 详情", "手机商品"], request: "{ request_id: UUID, capabilities: [text] | [images], max_searches: 2 }", response: "202，{ job: ResearchJob, created, message }", notes: "只在人工点击后发起；token预算取服务端RESEARCH_BUDGET_TOKENS配置，默认24000，客户端不能提高；兼容可选整数budget_tokens（或null）接受后忽略，不影响幂等。已有请求沿创建时预算快照，配置变化只影响新请求。估算逐张计入视觉输入。同 request_id、同内容重放返回原请求，不同内容返回409。文字和图片分别授权，每种能力各允许一个活动请求；无人工来源的旧待执行任务暂停保留，不因建档、上传或页面读取重新入队。" },
  (id: string, input: ManualResearchInput, signal?: AbortSignal) => request<{ job: ResearchJob; created: boolean; message: string }>(`/api/pn/${encodeURIComponent(id)}/refill`, { method: "POST", body: input, signal }),
);
export const getResearchHistory = endpoint(
  { method: "GET", path: "/api/pn/{id}/runs", summary: "查看 PN 最近补全任务及运行记录", pages: ["PN 详情", "手机商品"], request: "query: limit=20（1–100）", response: "ResearchHistory { latest_job, active_jobs, runs, threshold, image_recoveries }", notes: "active_jobs返回当前PN全部排队或运行任务，按job.capabilities区分文字和图片，latest_job继续保留最新历史。记录阈值、来源、实际生效和跳过字段、候选图片、节点过程及 token 用量。job.status=paused表示旧自动任务暂停等待人工触发；manual_request_id记录人工请求来源。waiting_cloud 表示保留当前尝试等待云服务恢复，不等同仍在执行。image_recoveries 最多100条安全恢复状态与中文原因，不返回内部对象位置；图片只展示 OSS 图库中的结果，不自动加载来源站图片。" },
  (id: string, signal?: AbortSignal, limit = 20) => request<ResearchHistory>(`/api/pn/${encodeURIComponent(id)}/runs?limit=${limit}`, { signal }),
);
export const getAgentRun = endpoint(
  { method: "GET", path: "/api/agent-runs/{id}", summary: "读取单次补全运行详情", pages: ["PN 详情", "手机商品"], response: "AgentRun { status, steps, result, models, cost_tokens, threshold, error }" },
  (id: string, signal?: AbortSignal) => request<AgentRun>(`/api/agent-runs/${encodeURIComponent(id)}`, { signal }),
);

export const retryResearch = endpoint(
  { method: "POST", path: "/api/pn/{id}/retry-research", summary: "明确重试已失败的资料任务", pages: ["PN 详情"], request: "{ job_id: UUID, request_id: UUID, capabilities: [text] | [images], max_searches: 2 }", response: "202，{ job, created, message }", notes: "token预算取服务端RESEARCH_BUDGET_TOKENS配置，默认24000；兼容可选整数budget_tokens（或null）接受后忽略，不影响幂等。新重试保存当时服务端预算，重放沿原快照。估算逐张计入视觉输入。人工选择本次重试能力，原记录保留；断线重试沿用原request_id与内容，不同内容返回409；重试不自动授权其他能力。" },
  (id: string, input: ManualResearchInput & { job_id: string }, signal?: AbortSignal) => request<{ job: ResearchJob; created: boolean; message: string }>(`/api/pn/${encodeURIComponent(id)}/retry-research`, { method: "POST", body: input, signal }),
);
