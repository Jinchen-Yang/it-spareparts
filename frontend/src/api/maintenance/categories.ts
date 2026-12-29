import { api } from "../../api";

export interface MaintenanceCategoryFilterInput {
  category_major?: string;
  category_minor?: string;
  category_state?: "unclassified" | "unlinked";
}

export interface MaintenancePartCategory {
  major: string;
  minors: string[];
}

/** 只读当前主数据库品类；不使用需要主数据编辑权的分类管理端点。 */
export const listMaintenancePartCategories = () =>
  api.get<{ categories: MaintenancePartCategory[] }>("/parts/categories");

export function categoryFilterParams(input: MaintenanceCategoryFilterInput): MaintenanceCategoryFilterInput {
  return {
    ...(input.category_major?.trim() ? { category_major: input.category_major } : {}),
    ...(input.category_minor?.trim() ? { category_minor: input.category_minor } : {}),
    ...(input.category_state ? { category_state: input.category_state } : {}),
  };
}
