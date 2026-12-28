import { request } from "./client.ts";
import { endpoint } from "./registry.ts";

export interface MatchedPn {
  id: string;
  pn_display: string;
  pn_norm: string;
  brand: string | null;
  category_major: string | null;
}

export interface FilenameMatch {
  filename: string;
  raw_pn: string;
  pn_norm: string;
  pn: MatchedPn | null;
}

export const matchUploadFilenames = endpoint(
  { method: "POST", path: "/api/uploads/match", summary: "批量按图片文件名精确匹配已有 PN", pages: ["批量上传"], request: "{ filenames: string[] }，1–200 个不含目录的文件名", response: "{ items: [{ filename, raw_pn, pn_norm, pn: { id, pn_display, pn_norm, brand, category_major } | null }] }", notes: "保留输入顺序与重复文件名；仅去最后一个图片扩展名，再按 PN 规则归一并整值匹配。不拆编号或固件后缀，不按目录归类，不自动新建 PN。" },
  (filenames: string[], signal?: AbortSignal) => request<{ items: FilenameMatch[] }>("/api/uploads/match", { method: "POST", body: { filenames }, signal }),
);
