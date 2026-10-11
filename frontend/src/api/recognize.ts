import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { MatchedPn } from "./uploads.ts";

export interface PnCandidate {
  raw_pn: string;
  pn_norm: string;
  confidence: number;
  pn: MatchedPn | null;
}

export const recognizePhoto = endpoint(
  { method: "POST", path: "/api/recognize", summary: "识别已临时上传的贴码照片中的 PN 候选", pages: ["手机拍照建档"], request: "{ upload_id }", response: "{ candidates: [{ raw_pn, pn_norm, confidence, pn: MatchedPn | null }] }", notes: "最多 10 条，归一去重、已有 PN 优先；不消费票据、不自动新建或登记。识别失败可手动输入 PN，过期需重新上传。含云端图片校验，前端最长等待 240 秒，离开页面中断。" },
  (uploadId: string, signal?: AbortSignal) => request<{ candidates: PnCandidate[] }>("/api/recognize", { method: "POST", body: { upload_id: uploadId }, signal, timeoutMs: 240_000 }),
);
