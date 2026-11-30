import { request } from "./client.ts";
import { endpoint } from "./registry.ts";

// 两个宿主共用同一个 PoolView，类型在共享页面中定义。
function read<T>(signal?: AbortSignal): Promise<T> {
  return request<T>("/api/model-parts/catalog?v=2", { signal });
}

export const readModelParts = endpoint(
  {
    method: "GET", path: "/api/model-parts/catalog", summary: "读取主库机型备件清单及商城好坏库存",
    pages: ["机型备件池"], response: "{ catalog, canMaintain, maintenanceUrl, stockStatus, stockAsOf }",
    notes: "页面使用 v=2，每个机型和 PN 保留独立的适用明细。省略 v 读取旧版目录。未映射的库存为 null，主库目录不可用返回 503。",
  },
  read,
);
