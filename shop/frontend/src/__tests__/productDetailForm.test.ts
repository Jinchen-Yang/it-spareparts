import { describe, expect, it } from "vitest";
import { changedProductFields, changedSkuDescriptions } from "../pages/productDetailForm";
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
    expect(changedSkuDescriptions(skus, { ...draft, good_description: "功能正常" })).toEqual([{ grade: "good", description: "功能正常" }]);
  });
});

describe("逐字段保护人工修改", () => {
  it("仅改品牌时不提交简介、类别和未改参数；清空制造商仍提交", () => {
    const pn = { brand: "H3C", manufacturer: "Samsung", summary: "内存", category_major: "内存", category_minor: "DDR4", specs: { 容量: "32 GB" } };
    expect(changedProductFields(pn, { ...pn, brand: "New brand", manufacturer: "" })).toEqual({ brand: "New brand", manufacturer: "" });
  });
  it("只删除或改动单个参数时发送增量，不覆盖编辑期间更新的其他参数", () => {
    const pn = { brand: null, summary: null, category_major: null, category_minor: null, specs: { 容量: "32 GB", 频率: 2666 } };
    expect(changedProductFields(pn, { specs: { 频率: 2666 } })).toEqual({ specs_patch: { 容量: null } });
    expect(changedProductFields(pn, { specs: { 频率: 2666, 容量: "32 GB" } })).toEqual({});
  });
});

it("编辑期间 AI 补充其他参数或标题，提交只包含用户改动", () => {
  const baseline = { brand: "H3C", summary: "内存", category_major: "内存", category_minor: "", specs: { 容量: "32 GB", 频率: "2400 MHz" } };
  const draft = { ...baseline, specs: { 容量: "64 GB", 频率: "2400 MHz" } };
  const patch = changedProductFields(baseline, draft);
  expect(patch).toEqual({ specs_patch: { 容量: "64 GB" } });
  const newerSpecs = { 容量: "32 GB", 频率: "2666 MHz", Rank: "2R" };
  expect({ ...newerSpecs, ...patch.specs_patch }).toEqual({ 容量: "64 GB", 频率: "2666 MHz", Rank: "2R" });
  expect(changedSkuDescriptions(skus, { good_title: "", good_description: "人工描述", bad_title: "", bad_description: "" })).toEqual([{ grade: "good", description: "人工描述" }]);
});
