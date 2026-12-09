import { request } from "./client.ts";
import { endpoint } from "./registry.ts";

// 两个宿主共用同一个 PoolView，类型在共享页面中定义。
function read<T>(signal?: AbortSignal): Promise<T> {
  return request<T>("/api/model-parts/catalog?v=3", { signal });
}

export const readModelParts = endpoint(
  {
    method: "GET", path: "/api/model-parts/catalog", summary: "读取主库机型备件清单及商城好坏库存",
    pages: ["机型备件池"], response: "{ catalog, canMaintain, maintenanceUrl, stockStatus, stockAsOf }",
    notes: "页面使用 v=3，每个机型和 PN 保留独立的适用明细。省略 v 读取旧版目录。未映射的库存为 null，主库目录不可用返回 503。",
  },
  read,
);

export const readModelPartImages = endpoint({
  method: "POST", path: "/api/model-parts/images", summary: "批量读取备件主图", pages: ["机型备件池"],
  request: "{ partIds }", response: "{ items }",
}, (partIds: string[], signal: AbortSignal) => request<{ items: import("../../prototypes/model-parts/poolServices").PartImage[] }>("/api/model-parts/images", { method: "POST", body: { partIds }, signal }));

export const exportModelParts = endpoint({
  method: "POST", path: "/api/model-parts/export", summary: "导出整机备件池 Excel", pages: ["机型备件池"],
  request: "{ modelIds, partIds?, pendingIds?, memberKeys?, includeImages, expectedRevision, plan? }", response: "Excel 工作簿",
}, (input: import("../../prototypes/model-parts/poolServices").ExportInput, signal: AbortSignal) => request<Blob>("/api/model-parts/export", { method: "POST", body: input, signal, responseType: "blob", timeoutMs: 120000 }));
