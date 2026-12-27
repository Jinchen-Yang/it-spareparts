import { expect, it } from "vitest";
import type { PriceReference, ReferencePrice } from "../api/inventory";
import { suggestedYuan } from "../pages/xgjListingPrices";

const purchase: ReferencePrice = {
  kind: "purchase", tax_basis: "ex_tax", amount: "87.50", currency: "CNY",
  occurred_at: "2026-12-21T00:00:00Z", source: "itsp采购均价", sample_count: 2,
};
const ref: PriceReference = {
  pn: "X-12 A", reference_only: true, purchase_restricted: false, prices: [purchase],
};

it.each([
  ["87.4999", 52], ["87.5000", 53], ["0.83", null], ["0.84", 1],
  ["1666667.49", 1000000], ["1666667.50", null], ["0", null],
  ["-25", null], ["2.49999", null], ["1e4", null], ["NaN", null],
] as const)("未税均价 %s 只在最终整元处取整并遵守平台限价", (amount, expected) => {
  expect(suggestedYuan("  x－12  a ", { ...ref, prices: [{ ...purchase, amount }] })).toBe(expected);
});

it("拒绝受限、串号、税基不明、重复、非人民币和无样本数据", () => {
  expect(suggestedYuan(ref.pn, { ...ref, purchase_restricted: true })).toBeNull();
  expect(suggestedYuan("X-12 B", ref)).toBeNull();
  expect(suggestedYuan(ref.pn, { ...ref, prices: [purchase, purchase] })).toBeNull();
  for (const change of [{ kind: "sale" }, { tax_basis: "inc_tax" }, { tax_basis: null },
    { currency: "USD" }, { sample_count: 0 }] as const) {
    expect(suggestedYuan(ref.pn, { ...ref, prices: [{ ...purchase, ...change }] })).toBeNull();
  }
});
