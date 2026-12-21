import type { SiteIssueDemandCandidate } from "../../api/maintenanceOperations";

export function siteIssueDemandText(number?: string | null, id?: string | null) {
  return number?.trim() || (id ? `未编号 · ${id}` : "");
}

/** 同号、同日的需求单也必须有不同的选项值；文本输入仍为原单号。 */
export function siteIssueDemandOptions(rows: SiteIssueDemandCandidate[]) {
  const numbers = new Set<string>();
  const duplicate = new Set<string>();
  for (const row of rows) {
    if (!row.order_no?.trim()) continue;
    if (numbers.has(row.order_no)) duplicate.add(row.order_no);
    numbers.add(row.order_no);
  }
  return rows.map((row) => ({
    value: row.source_order_id,
    label: siteIssueDemandText(row.order_no, row.source_order_id) + (row.order_date ? `（${row.order_date}）` : "")
      + (duplicate.has(row.order_no) ? ` · ${row.source_order_id}` : ""),
    candidate: row,
  }));
}
