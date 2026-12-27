import { describe, expect, it } from "vitest";
import { categoryLabel, parameterLabel, parameterValue, shortSpecs } from "../components/productValues";
import { parameterInputValue, parameterStorageKey } from "../pages/productDetailForm";

describe("商品参数中文展示", () => {
  it("核数、线程、尺寸、转速与单位可读，接口和标准型号保持完整", () => {
    expect(parameterLabel("core_count")).toBe("核数");
    expect(parameterValue("cores", 32)).toBe("32核");
    expect(parameterValue("cores", "32 cores")).toBe("32核");
    expect(parameterValue("threads", { value: 64, unit: "threads" })).toBe("64线程");
    expect(parameterValue("form_factor", "2.5 in")).toBe("2.5英寸");
    expect(parameterValue("rpm", 10000)).toBe("10000转/分");
    expect(parameterValue("tdp", { value: "200 W", unit: "W" })).toBe("200瓦");
    expect(parameterValue("capacity", { value: 32, unit: "GB" })).toBe("32 GB");
    expect(parameterValue("base_frequency", "2.9 GHz")).toBe("2.9 GHz");
    expect(parameterValue("interface", "PCIe 4.0 x16")).toBe("PCIe 4.0 x16");
    expect(parameterValue("model", "DDR4-2666P-R")).toBe("DDR4-2666P-R");
    expect(parameterValue("interface", "SAS 12 Gb/s")).toBe("SAS 12 Gb/s");
  });

  it("枚举和品类使用已知中文，未知词保留，结构化原值不变", () => {
    const specs = { platform: "server", registered: "unbuffered", interface: { value: "SAS", unit: "" }, external_code: "PN-32-A" };
    const original = structuredClone(specs);
    expect(parameterValue("platform", specs.platform)).toBe("服务器");
    expect(parameterValue("registered", specs.registered)).toBe("无缓冲");
    expect(categoryLabel("server processor")).toBe("服务器处理器");
    expect(categoryLabel("DDR4 memory")).toBe("DDR4 内存");
    expect(categoryLabel("SAS HDD")).toBe("SAS 机械硬盘");
    expect(categoryLabel("backplane")).toBe("背板");
    expect(categoryLabel("transceiver")).toBe("光模块");
    expect(parameterLabel("external_code")).toBe("external_code");
    expect(parameterValue("external_code", specs.external_code)).toBe("PN-32-A");
    expect(specs).toEqual(original);
  });

  it("卡片优先显示核数、明确接口与主频，而非被其他参数挤掉", () => {
    expect(shortSpecs({ platform: "server", tdp: "200 watts", cache: "256 MB", cores: 32, interface: "PCIe 4.0", base_frequency: "2.9 GHz" })).toBe("核数：32核 · 接口：PCIe 4.0 · 主频：2.9 GHz");
  });

  it("中文编辑标签映射回原键，数值编辑不混入展示单位", () => {
    expect(parameterStorageKey({ name: "核数", originalKey: "cores" })).toBe("cores");
    expect(parameterStorageKey({ name: "自定义核数", originalKey: "cores" })).toBe("自定义核数");
    expect(parameterInputValue("cores", 32)).toBe("32");
    expect(parameterInputValue("platform", "server")).toBe("服务器");
  });
});
