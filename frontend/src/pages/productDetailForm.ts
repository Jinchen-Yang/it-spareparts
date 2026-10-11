import type { PnUpdate, Sku } from "../api/types";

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
    return title === (previous?.title || "") && description === (previous?.description || "") ? [] : [{ grade, title, description }];
  });
}
