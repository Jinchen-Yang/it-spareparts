import { request } from "./client.ts";
import { endpoint } from "./registry.ts";

// 两个宿主共用同一个 PoolView，类型在共享页面中定义。
function read<T>(signal?: AbortSignal): Promise<T> {
  return request<T>("/api/model-parts/master-catalog", { signal });
}

export const readModelParts = endpoint(
  {
    method: "GET", path: "/api/model-parts/master-catalog", summary: "读取机型、可选 PN 及逐条适用依据",
    pages: ["机型备件池"], response: "{ catalog, canMaintain, maintenanceUrl }",
    notes: "按主档大类或机型内的自定义组整理清单，保留部位、配置及来源。主库目录暂时不可用时返回 503。",
  },
  read,
);

export const readModelPartImages = endpoint({
  method: "POST", path: "/api/model-parts/images", summary: "批量读取备件主图", pages: ["机型备件池"],
  request: "{ partIds }", response: "{ items }",
}, (partIds: string[], signal: AbortSignal) => request<{ items: import("../../prototypes/model-parts/poolServices").PartImage[] }>("/api/model-parts/images", { method: "POST", body: { partIds }, signal }));

export const exportModelParts = endpoint({
  method: "POST", path: "/api/model-parts/export", summary: "导出整机备件池 Excel", pages: ["机型备件池"],
  request: "{ modelIds, partIds?, pendingIds?, memberKeys?, includeImages, expectedRevision, composition? }", response: "Excel 工作簿",
  notes: "分组目录的筛选和勾选导出在 memberKeys 中附归属版本、组名、大类和分类。目录或范围已变更时返回 409，需刷新重选。",
}, (input: import("../../prototypes/model-parts/poolServices").ExportInput, signal: AbortSignal) => request<Blob>("/api/model-parts/export", { method: "POST", body: input, signal, responseType: "blob", timeoutMs: 120000 }));
