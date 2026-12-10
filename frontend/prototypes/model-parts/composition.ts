import type { Catalog, Part } from "./types";

export interface Candidate {
  key: string;
  part: Part;
  position: string;
  condition: string;
  sources: string[];
  quantity: number | null;
}

export function componentPositions(catalog: Catalog, modelId: string) {
  const byPart = new Map(catalog.parts.map(part => [part.id, part]));
  const positions = new Map<string, Map<string, Candidate>>();
  for (const member of catalog.members) {
    if (member.modelId !== modelId) continue;
    const part = byPart.get(member.partId);
    if (!part) continue;
    const confirmed = member.evidence.filter(e => e.status === "confirmed" && e.position.trim());
    // 整机标准用量只在能明确归到一个部位时带入。
    const positionCount = new Set(confirmed.map(e => e.position)).size;
    const quantity = positionCount === 1 ? member.quantity ?? null : null;
    for (const { position, condition, source } of confirmed) {
      const options = positions.get(position) ?? new Map<string, Candidate>();
      positions.set(position, options);
      const key = JSON.stringify([part.id, condition]);
      const candidate = options.get(key) ?? { key, part, position, condition, quantity, sources: [] };
      if (source && !candidate.sources.includes(source)) candidate.sources.push(source);
      options.set(key, candidate);
    }
  }
  return Array.from(positions, ([position, options]) => ({ position, options: Array.from(options.values()) }));
}

export function unitPriceCents(input: string): number | null {
  if (!/^\d{1,8}(\.\d{1,2})?$/.test(input)) return null;
  const [yuan, cents = ""] = input.split(".");
  return Number(yuan) * 100 + Number(cents.padEnd(2, "0"));
}

export function money(cents: bigint): string {
  return `¥${(cents / 100n).toLocaleString("zh-CN")}.${(cents % 100n).toString().padStart(2, "0")}`;
}
