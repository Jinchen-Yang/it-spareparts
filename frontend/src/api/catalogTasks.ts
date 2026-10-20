import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { PageResult } from "./types";

export interface CatalogIssue { field: string; label: string; reason: string; source?: string | null }
export interface CatalogCompleteness { complete: boolean; rule: "cpu" | "memory" | "disk" | "general"; missing_fields: CatalogIssue[]; conflicts: CatalogIssue[] }
export interface CatalogAssignee { id: string; display_name: string }
export interface CatalogTask { pn_id: string; pn_display: string; summary: string; catalog_revision: number; completeness: CatalogCompleteness; assignee: CatalogAssignee | null; assignment_revision: number; updated_at: string }
export interface CatalogTaskQuery { q?: string; status?: "incomplete" | "complete" | "all"; assignee?: string; reason?: "missing" | "conflict"; scope?: "default" | "all"; page?: number; page_size?: number }
export interface CatalogAudit { id: string; field: string; before: unknown; after: unknown; actor: CatalogAssignee; catalog_revision: number; created_at: string }
export const listCatalogTasks = endpoint(
  { method: "GET", path: "/api/catalog-tasks", summary: "按PN查看资料缺项和负责人", pages: ["资料待办"], request: "q,status=incomplete|complete|all,assignee=me|unassigned|UUID,reason=missing|conflict,scope=default|all,page,page_size", response: "PageResult<CatalogTask>", notes: "默认人口排除导入的零库存 PN：好坏库存合计大于 0、上游 needs_review 或已指派任一命中即保留，scope=all 返回全部有效 PN；排序口径不变。数据库先筛选，再按好坏库存合计降序、销售记录数降序（NULL最后）、PN.id升序分页；搜索只筛选，精确匹配不越过裁定排序。计数和当前页共用REPEATABLE READ快照，多次翻页不固定为同一快照。销售记录数只消费主数据库v1 /snapshots可信聚合值，旧版缺字段保持NULL；仅用于排序，不返回计数或销售明细。完整度独立于AI任务与图片状态，不返回工作簿个人业务字段。" },
  (query: CatalogTaskQuery = {}, signal?: AbortSignal) => { const params = new URLSearchParams(); for (const [key, value] of Object.entries(query)) if (value !== undefined && value !== "") params.set(key, String(value)); return request<PageResult<CatalogTask>>(`/api/catalog-tasks?${params}`, { signal }); },
);
export const getCatalogAssignees = endpoint(
  { method: "GET", path: "/api/catalog-tasks/assignees", summary: "读取可分派资料的员工", pages: ["资料待办"], response: "{ items: CatalogAssignee[] }", notes: "所有员工可读，仅有效员工id和显示名。" },
  (signal?: AbortSignal) => request<{ items: CatalogAssignee[] }>("/api/catalog-tasks/assignees", { signal }),
);
export const assignCatalogTask = endpoint(
  { method: "POST", path: "/api/pn/{id}/catalog-assignment", summary: "认领、分派或释放PN资料待办", pages: ["资料待办"], request: "{ expected_revision, assignee_id: UUID|null }", response: "{ pn_id, assignee_id, revision }", notes: "负责人版本不一致返回409，审计操作者和前后负责人。" },
  (id: string, input: { expected_revision: number; assignee_id: string | null }, signal?: AbortSignal) => request<{ pn_id: string; assignee_id: string | null; revision: number }>(`/api/pn/${encodeURIComponent(id)}/catalog-assignment`, { method: "POST", body: input, signal }),
);
export const getCatalogAudit = endpoint(
  { method: "GET", path: "/api/pn/{id}/catalog-audit", summary: "查看逐字段人工修改记录", pages: ["PN 详情", "资料待办"], response: "PageResult<CatalogAudit>", notes: "包含操作者、前后值与资料版本，AI原始来源记录另行保留。" },
  (id: string, signal?: AbortSignal) => request<PageResult<CatalogAudit>>(`/api/pn/${encodeURIComponent(id)}/catalog-audit`, { signal }),
);
