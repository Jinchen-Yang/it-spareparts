import { request } from "./client.ts";
import { endpoint } from "./registry.ts";

// 两个宿主共用同一个 PoolView，类型在共享页面中定义。
function read<T>(signal?: AbortSignal): Promise<T> {
  return request<T>("/api/model-parts/catalog", { signal });
}

export const readModelParts = endpoint(
  {
    method: "GET", path: "/api/model-parts/catalog", summary: "读取主库机型备件清单及商城好坏库存",
    pages: ["机型备件池"], response: "{ catalog, canMaintain, maintenanceUrl, stockStatus, stockAsOf }",
    notes: "登录员工可查。未映射的库存为 null。主库目录不可用返回 503。",
  },
  read,
);
