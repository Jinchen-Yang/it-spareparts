import type { Catalog, Machine } from "./types.ts";
import { key } from "./search.ts";

export { searchCatalog } from "./search.ts";
export { applyImport, previewImport, resolvePending } from "./import.ts";

function nameKey(text: string): string { return key(text).replace(/\s+/g, ""); }
function brandKey(brand: string): string {
  const normalized = nameKey(brand);
  return ["华三", "新华三", "h3c"].includes(normalized) ? "h3c" : normalized;
}

export function createModel(state: Catalog, input: Pick<Machine, "brand" | "name" | "aliases">) {
  const name = input.name.trim(), brand = input.brand.trim();
  if (!name || !brand) throw new Error("请填写品牌和机型名称");
  const names = new Set([nameKey(name)]);
  const aliases = input.aliases.map((alias) => alias.trim()).filter((alias) => {
    if (!alias || names.has(nameKey(alias))) return false;
    names.add(nameKey(alias));
    return true;
  });
  const conflict = state.models.find((model) =>
    brandKey(model.brand) === brandKey(brand) && [model.name, ...model.aliases].some((value) => names.has(nameKey(value))));
  if (conflict) throw new Error("该品牌下已有同名机型或别名：" + conflict.name);
  let number = state.revision + 1;
  while (state.models.some((model) => model.id === "model-" + number)) number++;
  const model: Machine = { id: "model-" + number, brand, name, aliases };
  return { modelId: model.id, state: { ...state, revision: state.revision + 1, models: [...state.models, model] } };
}

export function removeMember(state: Catalog, modelId: string, partId: string): Catalog {
  const members = state.members.filter((member) => member.modelId !== modelId || member.partId !== partId);
  return members.length === state.members.length ? state : { ...state, revision: state.revision + 1, members };
}
