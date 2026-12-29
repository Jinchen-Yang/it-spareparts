import { describe, expect, it } from "vitest";
import { parseBatchText, validateLineConstraints } from "../receipts/batchEntry";

describe("parseBatchText", () => {
  it("解析 SN 行：数量自动等于 SN 数", () => {
    const lines = parseBatchText("PN-1,SN-A,SN-B");
    expect(lines).toHaveLength(1);
    expect(lines[0].pn).toBe("PN-1");
    expect(lines[0].serials).toEqual(["SN-A", "SN-B"]);
    expect(lines[0].qty).toBeNull();
    expect(lines[0].error).toBeNull();
  });

  it("纯数字与前导零一律按 SN 保留字符串，绝不猜数量", () => {
    const lines = parseBatchText("PN-1,007,1001,00");
    expect(lines[0].serials).toEqual(["007", "1001", "00"]);
    expect(lines[0].qty).toBeNull();
    expect(lines[0].error).toBeNull();
  });

  it("显式数量行：PN,qty:3（tab 分隔、大小写、空格均可）", () => {
    for (const [text, expected] of [
      ["PN-1,qty:3", 3],
      ["PN-1\tQTY:3", 3],
      ["PN-1, qty: 12", 12],
    ] as const) {
      const lines = parseBatchText(text);
      expect(lines[0].qty).toBe(expected);
      expect(lines[0].serials).toEqual([]);
      expect(lines[0].error).toBeNull();
    }
  });

  it("qty: 后非正整数报错；qty: 行再带 SN 报错", () => {
    expect(parseBatchText("PN-1,qty:abc")[0].error).toContain("正整数");
    expect(parseBatchText("PN-1,qty:0")[0].error).toContain("正整数");
    expect(parseBatchText("PN-1,qty:3,SN-A")[0].error).toContain("不能再带 SN");
  });

  it("SN 中间空列报错，不得提交空字符串", () => {
    const lines = parseBatchText("PN-A,SN1, ,SN2");
    expect(lines[0].serials).toEqual(["SN1", "", "SN2"]);
    expect(lines[0].error).toContain("SN 不能为空白");
  });

  it("首列空（PN 空）报错，不得把 SN 移位当 PN", () => {
    const lines = parseBatchText(" ,SN1");
    expect(lines).toHaveLength(1);
    expect(lines[0].pn).toBe("");
    expect(lines[0].error).toContain("PN 不能为空");
  });

  it("前导 tab 首列空 PN（Excel 粘贴真实形态）：整行 trim 后再拆分会把 SN 移位当 PN，必须报错", () => {
    const lines = parseBatchText("\tSN1\tSN2");
    expect(lines).toHaveLength(1);
    expect(lines[0].pn).toBe("");
    expect(lines[0].serials).toEqual([]);
    expect(lines[0].error).toContain("PN 不能为空");
  });

  it("连续逗号的空中间列报错（不得折叠吞掉）", () => {
    const lines = parseBatchText("PN-A,,SN-B");
    expect(lines[0].serials).toEqual(["", "SN-B"]);
    expect(lines[0].error).toContain("SN 不能为空白");
  });

  it("连续 tab 的空中间列报错（不得折叠吞掉）", () => {
    const lines = parseBatchText("PN-A\t\tSN-B");
    expect(lines[0].serials).toEqual(["", "SN-B"]);
    expect(lines[0].error).toContain("SN 不能为空白");
  });

  it("尾随空列容忍（Excel 复制常见），不报错", () => {
    const lines = parseBatchText("PN-1,SN-A,");
    expect(lines[0].serials).toEqual(["SN-A"]);
    expect(lines[0].error).toBeNull();
  });

  it("正常 Excel 行为保留：tab 分隔 SN 行与尾随空列均不受单分隔符拆分影响", () => {
    const lines = parseBatchText("PN-1\tSN-A\tSN-B\t");
    expect(lines[0].pn).toBe("PN-1");
    expect(lines[0].serials).toEqual(["SN-A", "SN-B"]);
    expect(lines[0].error).toBeNull();
  });

  it("空行与注释行忽略", () => {
    const lines = parseBatchText("# 注释\n\nPN-1,SN-A\nPN-2,qty:2");
    expect(lines).toHaveLength(2);
  });

  it("行内 SN 重复报错；跨行 SN 重复报错并指明首次出现行", () => {
    expect(parseBatchText("PN-1,SN-A, SN-A")[0].error).toContain("重复");
    const cross = parseBatchText("PN-1,SN-A\nPN-2,SN-A");
    expect(cross[0].error).toBeNull();
    expect(cross[1].error).toContain("第 1 行");
  });

  it("只有 PN 报缺少数量并提示 qty: 语法", () => {
    expect(parseBatchText("PN-1")[0].error).toContain("qty:");
  });

  it("多行 Excel 粘贴（\\r\\n 与 tab 混合）逐行解析", () => {
    const pasted = "PN-1\tSN-A\tSN-B\r\nPN-2\tqty:5\r\nPN-3\tSN-C";
    const lines = parseBatchText(pasted);
    expect(lines).toHaveLength(3);
    expect(lines[0].serials).toEqual(["SN-A", "SN-B"]);
    expect(lines[1].qty).toBe(5);
    expect(lines[2].serials).toEqual(["SN-C"]);
  });
});

describe("validateLineConstraints", () => {
  const line = (over: Partial<Parameters<typeof validateLineConstraints>[0]>) => ({
    key: "k", pn: "PN", serials: [], qty: 1, error: null, ...over,
  });

  it("PN 127/128 字符通过，129 报错", () => {
    expect(validateLineConstraints(line({ pn: "P".repeat(127) }))).toBeNull();
    expect(validateLineConstraints(line({ pn: "P".repeat(128) }))).toBeNull();
    expect(validateLineConstraints(line({ pn: "P".repeat(129) }))).toContain("128");
  });

  it("SN 128 字符通过，129 报错", () => {
    expect(validateLineConstraints(line({ serials: ["S".repeat(128)], qty: null }))).toBeNull();
    expect(validateLineConstraints(line({ serials: ["S".repeat(129)], qty: null }))).toContain("128");
  });

  it("单行 1000 个 SN 通过，1001 报错并提示拆行", () => {
    const ok = Array.from({ length: 1000 }, (_, i) => `SN-${i}`);
    expect(validateLineConstraints(line({ serials: ok, qty: null }))).toBeNull();
    const bad = [...ok, "SN-X"];
    expect(validateLineConstraints(line({ serials: bad, qty: null }))).toContain("1000");
  });

  it("qty: 数量超上限报错；正常行通过", () => {
    expect(validateLineConstraints(line({ qty: 10 ** 11 }))).toContain("上限");
    expect(validateLineConstraints(line({ serials: ["SN-A"], qty: null }))).toBeNull();
    expect(validateLineConstraints(line({ qty: 3 }))).toBeNull();
  });
});
