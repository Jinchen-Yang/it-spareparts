import type { Pn, PnUpdate, Sku } from "../api/types";
import { parameterLabel, parameterValue } from "../components/productValues";

/** 中文标签只影响编辑界面，未改名的参数继续使用原键保存。 */
export function parameterStorageKey(row: { name: string; originalKey?: string }): string {
  const name = row.name.trim();
  return row.originalKey !== undefined && name === parameterLabel(row.originalKey) ? row.originalKey : name;
}

export function parameterInputValue(key: string, value: unknown): string {
  return typeof value === "number" ? String(value) : parameterValue(key, value);
}

interface DescriptionDraft {
  good_title: string;
  good_description: string;
  bad_title: string;
  bad_description: string;
}

/** 未修改的描述保留原补全状态，避免改品牌时把空描述误标为已确认。 */
export function changedSkuDescriptions(skus: Sku[], draft: DescriptionDraft): NonNullable<PnUpdate["skus"]> {
  return (["good", "bad"] as const).flatMap((grade) => {
    const previous = skus.find((sku) => sku.grade === grade);
    const title = draft[`${grade}_title`] || "";
    const description = draft[`${grade}_description`] || "";
    const changes = {
      ...(title !== (previous?.title || "") ? { title } : {}),
      ...(description !== (previous?.description || "") ? { description } : {}),
    };
    return Object.keys(changes).length ? [{ grade, ...changes }] : [];
  });
}

/** 未改字段不提交，避免保存其他内容时误锁上游或 AI 可补全字段。 */
export function changedProductFields(pn: Pick<Pn, "brand" | "manufacturer" | "category_major" | "category_minor" | "summary" | "specs">, draft: Pick<PnUpdate, "brand" | "manufacturer" | "category_major" | "category_minor" | "summary" | "specs">): PnUpdate {
  const changes: PnUpdate = {};
  for (const key of ["brand", "manufacturer", "category_major", "category_minor", "summary"] as const) {
    if (!(key in draft)) continue;
    const next = key === "summary" ? draft[key] || "" : draft[key]?.trim() || "";
    if (next !== (pn[key] || "")) changes[key] = next;
  }
  if (draft.specs) {
    const patch: Record<string, unknown | null> = {};
    for (const key of new Set([...Object.keys(pn.specs), ...Object.keys(draft.specs)])) {
      if (!(key in draft.specs)) patch[key] = null;
      else if (JSON.stringify(draft.specs[key]) !== JSON.stringify(pn.specs[key])) patch[key] = draft.specs[key];
    }
    if (Object.keys(patch).length) changes.specs_patch = patch;
  }
  return changes;
}
