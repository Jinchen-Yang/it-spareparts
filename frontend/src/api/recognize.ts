import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { MatchedPn } from "./uploads.ts";

export interface PnCandidate {
  raw_pn: string;
  pn_norm: string;
  confidence: number;
  pn: MatchedPn | null;
  match_type?: "exact" | "similar" | "new";
  /** 品类一致性由服务端比对识别品类与库内归并大类得出；旧响应与无判定时缺失。 */
  category_consistency?: "consistent" | "mismatch" | "unknown" | null;
}

export interface RecognizeResult {
  candidates: PnCandidate[];
  /** 识别物品的规范大类；模型未给出或旧响应时为 null。 */
  item_category?: string | null;
  category_confidence?: number | null;
}

export const recognizePhoto = endpoint(
  { method: "POST", path: "/api/recognize", summary: "识别已临时上传的贴码照片中的 PN 候选与物品品类", pages: ["手机拍照建档"], request: "{ upload_id }", response: "{ item_category?, category_confidence?, candidates: [{ raw_pn, pn_norm, confidence, pn: MatchedPn | null, match_type?: exact | similar | new, category_consistency?: consistent | mismatch | unknown }] }", notes: "已有 PN 按目标 pn.id 去重，最多 5 条（精确或近似）；可能的新 PN 保留最多 10 个原始 OCR 值，不因已有候选截断。raw_pn/pn_norm 始终是触发匹配的 OCR 值，pn 对象为目标商品，多个目标可共用同一 OCR 值。item_category 是模型在同一次调用里判定的规范品类（列表外或不确定为 null），图片文字本身不可信。识别品类可信时，品类不符的近似匹配不再与正确候选平级出现（原 OCR 值保留为新 PN）；完全相同编号即便品类不符也保留并标 category_consistency=mismatch，可能是库里品类错了；库内品类无法归并标 unknown。前端兼容缺少这些字段的旧响应；仅 similar 明示近似并要求核对，不推断同款。不消费票据、不自动新建或登记，需人工点选确认。识别失败可手动输入 PN，过期需重新上传。含云端图片校验，前端最长等待 240 秒，离开页面中断。" },
  (uploadId: string, signal?: AbortSignal) => request<RecognizeResult>("/api/recognize", { method: "POST", body: { upload_id: uploadId }, signal, timeoutMs: 240_000 }),
);
