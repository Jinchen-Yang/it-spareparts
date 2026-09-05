import { describe, expect, it } from "vitest";
import {
  candidateSignalsOf,
  normalizePn,
  repairabilityFromLocation,
} from "../types";
import { MASKED_COLUMNS_BY_DOC_TYPE, MASKED_COLUMNS_XSDD } from "../masking";

describe("repairabilityFromLocation —— 候选池四类真实库位", () => {
  it("候选池实测出现过的 5 个不可维修库位全部判为 irreparable", () => {
    // 候选池口径件数：2,772 / 69 / 48 / 27 / 26，合计 2,942（另 151 件在库位「1」但仓库是坏品/废品仓）
    for (const loc of ["硬盘不可维修-1", "坏件", "SSD固态报废", "卡不可维修", "尸体卡"]) {
      expect(repairabilityFromLocation(loc)).toBe("irreparable");
    }
  });
  it("「硬盘可维修-1」不能被「不可维修」误伤 —— 它是可维修区", () => {
    expect(repairabilityFromLocation("硬盘可维修-1")).toBe("repairable");
  });
  it("纯编号库位与空库位都是 unmarked，不进候选", () => {
    for (const loc of ["1", "B2-4", "货架3-1", "Z-2", "", "  ", null, undefined]) {
      expect(repairabilityFromLocation(loc)).toBe("unmarked");
    }
  });
});

describe("candidateSignalsOf —— 三路信号并集", () => {
  it("C 信号单独命中：测试结果仍写「成品」的才是候选池主体（2,929/3,096）", () => {
    expect(candidateSignalsOf("成品", "北京成品仓", "硬盘不可维修-1")).toEqual(["location"]);
  });
  it("A∩B∩C 三路同时命中", () => {
    expect(candidateSignalsOf("废品", "门头沟废品仓", "尸体卡")).toEqual(["test", "warehouse", "location"]);
  });
  it("A∩B 但不含 C：库位是纯编号「1」的废品仓件（候选池 149 件）", () => {
    expect(candidateSignalsOf("废品", "门头沟废品仓", "1")).toEqual(["test", "warehouse"]);
  });
  it("仅 A：坏品但既不在坏品仓也不在不可维修库位（候选池 5 件）", () => {
    expect(candidateSignalsOf("坏品", "北京成品仓", "MTG-1")).toEqual(["test"]);
  });
  it("三路都不命中 → 不是候选（可维修区的成品）", () => {
    expect(candidateSignalsOf("成品", "北京成品仓", "硬盘可维修-1")).toEqual([]);
  });
});

describe("normalizePn —— 真实 PN 脏值", () => {
  it("U+2011 非断字连字符归一为 ASCII 连字符", () => {
    // 真实值：候选池里的 NVIDIA A100 SXM4 40GB，2 件
    expect(normalizePn("699‑2G506‑0200‑300")).toBe("699-2G506-0200-300");
    expect(normalizePn("699‑2G506‑0200‑300")).toBe(normalizePn("699-2G506-0200-300"));
  });
  it("大小写混排归一（02312RBV al15seb120n，候选池 22 件）", () => {
    expect(normalizePn("02312RBV al15seb120n")).toBe("02312RBV AL15SEB120N");
  });
  it("首尾与内部多余空白折叠，NBSP 视作空格", () => {
    expect(normalizePn("  ST1200MM0009  V0230U2000000000 ")).toBe("ST1200MM0009 V0230U2000000000");
  });
  it("空值安全", () => {
    expect(normalizePn(null)).toBe("");
    expect(normalizePn(undefined)).toBe("");
  });
});

describe("脱敏清单是承诺，不能缩水", () => {
  it("销售订单批次必须包含真实装着员工姓名的三列（客户名称 / 客户名 / 选择客户）", () => {
    for (const key of ["客户名称", "客户名", "选择客户"]) {
      expect(MASKED_COLUMNS_XSDD.some((c) => c.startsWith(key))).toBe(true);
    }
  });
  it("每种 docType 都有自己的脱敏清单，且入库单清单不含只存在于发货单/销售订单的列", () => {
    const rkd = MASKED_COLUMNS_BY_DOC_TYPE.rkd_inbound;
    expect(rkd.length).toBeGreaterThan(0);
    for (const alien of ["测试主管", "手机后四位", "收货地址", "物流代码", "客户城市", "贡献占比", "微信/邮箱"]) {
      expect(rkd.some((c) => c.startsWith(alien))).toBe(false);
    }
  });
});
