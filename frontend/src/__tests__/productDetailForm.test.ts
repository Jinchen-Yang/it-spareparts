import { describe, expect, it } from "vitest";
import { changedSkuDescriptions } from "../pages/productDetailForm";
import type { Sku } from "../api/types";

const skus: Sku[] = (["good", "bad"] as const).map((grade) => ({
  id: grade, pn_id: "pn", grade, title: "", description: "", qty_on_hand: 0, stock_revision: 0, desc_status: "pending", desc_confidence: null,
}));
const draft = { good_title: "", good_description: "", bad_title: "", bad_description: "" };

describe("只提交实际修改的好坏件描述", () => {
  it("只改品牌或参数时，不提交空的待填描述", () => {
    expect(changedSkuDescriptions(skus, { ...draft })).toEqual([]);
  });

  it("只改好件时不触碰坏件的补全状态", () => {
    expect(changedSkuDescriptions(skus, { ...draft, good_description: "功能正常" })).toEqual([{ grade: "good", title: "", description: "功能正常" }]);
  });
});
