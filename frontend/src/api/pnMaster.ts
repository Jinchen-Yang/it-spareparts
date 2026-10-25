import { request } from "./client.ts";
import { endpoint } from "./registry.ts";

export interface MasterAlias {
  alias_id: number;
  pn_raw: string;
  pn_std: string;
  part_id: number;
  source: string;
  status: string;
}

export interface MasterSpec {
  value: string | null;
  unit: string | null;
  numeric_value?: string | null;
  source?: string | null;
}

export interface MasterPart {
  part_id: number;
  pn_std: string;
  status: "active" | "merged";
  merged_into_id: number | null;
  version: string;
  fields: Record<string, string | null>;
  specs: Record<string, MasterSpec>;
  aliases?: MasterAlias[];
  master_source?: string;
  locked_fields?: string[];
}

export interface MasterRenameInput {
  new_pn_std: string;
  reason: string;
}

export const getPnMaster = endpoint(
  { method: "GET", path: "/api/pn/{id}/master", summary: "读取商品对应的 itsp 主数据", pages: ["PN 详情"], response: "MasterPart；未对接或开关关闭为 404", notes: "只读展示 itsp 主档、来源和别名；不改变 shop 实收 PN。" },
  (id: string, signal?: AbortSignal) => request<MasterPart>(`/api/pn/${encodeURIComponent(id)}/master`, { signal }),
);

export const renamePnMaster = endpoint(
  { method: "POST", path: "/api/pn/{id}/master/rename", summary: "修改 itsp 主档 PN", pages: ["PN 详情"], request: "{ new_pn_std, reason }", response: "MasterPart", notes: "成功后只更新 link 的 pn_std 与快照，shop 的 pn_display 不变。" },
  (id: string, input: MasterRenameInput) => request<MasterPart>(`/api/pn/${encodeURIComponent(id)}/master/rename`, { method: "POST", body: input }),
);

export const addPnMasterAlias = endpoint(
  { method: "POST", path: "/api/pn/{id}/master/aliases", summary: "登记 shop 来源的 itsp 别名", pages: ["PN 详情"], request: "{ pn_raw }", response: "MasterAlias", notes: "同一 part 已存在时返回已有别名；属于其他 part 时 409。" },
  (id: string, pnRaw: string) => request<MasterAlias & { already_exists?: boolean }>(`/api/pn/${encodeURIComponent(id)}/master/aliases`, { method: "POST", body: { pn_raw: pnRaw } }),
);

export const deletePnMasterAlias = endpoint(
  { method: "DELETE", path: "/api/pn/{id}/master/aliases/{alias_id}", summary: "停用 shop 来源的 itsp 别名", pages: ["PN 详情"], response: "{ deleted, alias_id }", notes: "只能停用当前 part 下的 shop 来源别名。" },
  (id: string, aliasId: number) => request<{ deleted: boolean; alias_id: number }>(`/api/pn/${encodeURIComponent(id)}/master/aliases/${aliasId}`, { method: "DELETE" }),
);
