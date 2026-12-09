import type { Catalog } from "./types";

export function shortageRows(catalog: Catalog, plan: Record<string, number>) {
  const needs = new Map<string, number | null>();
  for (const row of catalog.members) {
    const machines = plan[row.modelId];
    if (!machines) continue;
    const current = needs.get(row.partId);
    if (current === null || row.quantity == null) { needs.set(row.partId, null); continue; }
    const sum = (current ?? 0) + row.quantity * machines;
    needs.set(row.partId, Number.isSafeInteger(sum) ? sum : null);
  }
  return catalog.parts.filter(p => needs.has(p.id)).map(part => {
    const demand = needs.get(part.id) ?? null;
    return { part, demand, shortage: demand === null || part.good === null ? null : Math.max(0, demand - part.good) };
  });
}
