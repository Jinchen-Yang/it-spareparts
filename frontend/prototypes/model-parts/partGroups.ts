import type { SearchResult } from "./types";

export function validGroupName(name: string) {
  return Array.from(name.trim()).length <= 64 && !/[\p{Cc}\p{Cs}\u2028\u2029\ufffe\uffff]/u.test(name)
    && /[^\p{C}\p{Z}\p{M}]/u.test(name);
}

export interface PartGroup {
  key: string;
  name: string;
  custom: boolean;
  rows: SearchResult[];
}

// 跨机型时同一个 PN 可能有多个组名，统一按主档大类展示，保留一行。
export function groupParts(results: SearchResult[], modelId: string, queried: boolean): PartGroup[] {
  const groups = new Map<string, PartGroup>();
  for (const row of results) {
    const assigned = modelId && row.members[0]?.groupName;
    const name = assigned || row.part.majorCategory?.trim() || row.part.category.trim() || "未分类";
    const key = (assigned ? "custom:" : "auto:") + name;
    const group = groups.get(key);
    if (group) group.rows.push(row);
    else groups.set(key, { key, name, custom: Boolean(assigned), rows: [row] });
  }
  const ordered = [...groups.values()];
  // 查询时以每组首次命中的顺序为准，让精确 PN 的分组排在前面。
  if (!queried) ordered.sort((a, b) => Number(b.custom) - Number(a.custom)
    || Number(a.name === "未分类") - Number(b.name === "未分类") || a.name.localeCompare(b.name, "zh-CN"));
  return ordered;
}

export function groupPage(groups: PartGroup[], offset: number, pageSize: number) {
  const page = [];
  let start = 0;
  for (const group of groups) {
    const end = start + group.rows.length;
    if (start >= offset + pageSize) break;
    if (end > offset) {
      const rows = group.rows.slice(Math.max(0, offset - start), offset + pageSize - start);
      page.push({ ...group, rows, total: group.rows.length, continued: offset > start });
    }
    start = end;
  }
  return page;
}
