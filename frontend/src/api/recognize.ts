import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { MatchedPn } from "./uploads.ts";

export interface PnCandidate {
  raw_pn: string;
  pn_norm: string;
  confidence: number;
  pn: MatchedPn | null;
  match_type?: "exact" | "similar" | "new";
}

export const recognizePhoto = endpoint(
  { method: "POST", path: "/api/recognize", summary: "识别已临时上传的贴码照片中的 PN 候选", pages: ["手机拍照建档"], request: "{ upload_id }", response: "{ candidates: [{ raw_pn, pn_norm, confidence, pn: MatchedPn | null, match_type?: exact | similar | new }] }", notes: "已有 PN 按目标 pn.id 去重，最多 5 条（精确或近似）；可能的新 PN 保留最多 10 个原始 OCR 值，不因已有候选截断。raw_pn/pn_norm 始终是触发匹配的 OCR 值，pn 对象为目标商品，多个目标可共用同一 OCR 值。前端兼容缺少 match_type 的旧响应；仅 similar 明示近似并要求核对，不推断同款。不消费票据、不自动新建或登记，需人工点选确认。识别失败可手动输入 PN，过期需重新上传。含云端图片校验，前端最长等待 240 秒，离开页面中断。" },
  (uploadId: string, signal?: AbortSignal) => request<{ candidates: PnCandidate[] }>("/api/recognize", { method: "POST", body: { upload_id: uploadId }, signal, timeoutMs: 240_000 }),
);
