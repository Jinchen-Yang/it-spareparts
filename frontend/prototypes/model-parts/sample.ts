import type { Catalog, Member, Part } from "./types.ts";

function part(
  pn: string,
  name: string,
  category: string,
  specs: string[],
  good: number | null,
  bad: number | null,
  aliases: string[] = [],
): Part {
  return { id: pn, pn, name, category, specs, good, bad, aliases };
}

function member(
  modelId: string, partId: string, position: string, condition: string,
  source = "演示备件表 V1",
): Member {
  return { modelId, partId, evidence: [{ rawPns: [partId], position, condition, source, status: "confirmed" }] };
}

/** 全部料号、归属和数量均为原型样例，仅使用真实的机型名称说明查找方式。 */
export function seedCatalog(): Catalog {
  const g3 = "r6900-g3";
  const g5 = "r6900-g5";
  const r49 = "r4900-g3";
  return {
    version: 2,
    revision: 0,
    models: [
      { id: g3, brand: "新华三", name: "H3C UniServer R6900 G3", aliases: ["华三6900G3", "R6900G3", "6900G3"] },
      { id: g5, brand: "新华三", name: "H3C UniServer R6900 G5", aliases: ["华三6900G5", "R6900G5", "6900G5"] },
      { id: r49, brand: "新华三", name: "H3C UniServer R4900 G3", aliases: ["华三4900G3", "R4900G3", "4900G3"] },
    ],
    parts: [
      part("DEMO-P1600-A", "1600W 热插拔电源", "电源", ["1600W", "交流", "铂金级"], 4, 1, ["PSU-LAB-16"]),
      part("DEMO-P1200-B", "1200W 冗余电源", "电源", ["1200W", "交流", "冗余"], 2, 0),
      part("DEMO-FAN-A", "双转子风扇模块", "风扇", ["热插拔", "双转子"], 0, 0),
      part("DEMO-MAIN-G3", "系统主板", "主板", ["双路计算节点", "DDR4"], 1, 0),
      part("DEMO-BP24-A", "24 盘位硬盘背板", "背板", ["24SFF", "2.5 英寸", "SAS"], 3, 0),
      part("DEMO-NIC10-A", "双口万兆光口网卡", "网卡", ["10GbE", "SFP+", "双口"], 0, 1),
      part("DEMO-RAID8-A", "八口阵列控制卡", "阵列卡", ["12Gb/s", "SAS", "RAID"], 1, 0),
      part("DEMO-MGMT-A", "系统管理模块", "管理板", ["管理板", "管理网络"], null, null),
      part("DEMO-RISER-A", "PCIe 转接板", "转接板", ["PCIe", "全高"], 0, 0),
      part("DEMO-FAN-B", "高风量风扇模块", "风扇", ["热插拔", "高风量"], 2, 0, ["DEMO-DUAL"]),
      part("DEMO-FAN-C", "低功耗风扇模块", "风扇", ["低功耗"], 1, 0, ["DEMO-DUAL"]),
      part("DEMO-P800-C", "800W 交流电源", "电源", ["800W", "交流"], 2, 0),
      part("DEMO-SAS-12G", "SAS 外置扩展卡", "扩展卡", ["12Gb/s", "SAS"], 2, 0),
      part("DEMO-CABLE-01", "存储背板信号线", "线缆", ["SAS", "内接"], 0, 0),
    ],
    members: [
      member(g3, "DEMO-P1600-A", "后置电源仓", "冗余供电配置"),
      member(g3, "DEMO-P1200-B", "后置电源仓", "双电源配置"),
      member(g3, "DEMO-FAN-A", "中部风扇墙", "标准散热配置", "演示拆机记录 V1"),
      member(g3, "DEMO-MAIN-G3", "计算节点", "双路节点"),
      member(g3, "DEMO-BP24-A", "前置盘笼", "24 盘位配置"),
      member(g3, "DEMO-NIC10-A", "网络扩展槽", "双口光纤配置"),
      member(g3, "DEMO-RAID8-A", "存储控制槽", "SAS 盘笼"),
      member(g3, "DEMO-MGMT-A", "机箱后部", "管理网络"),
      member(g3, "DEMO-RISER-A", "扩展笼 A", "全高扩展卡", "演示拆机记录 V2"),
      member(g5, "DEMO-P1600-A", "后置电源模块", "高密配置", "演示检修单 V2"),
      member(g5, "DEMO-FAN-B", "散热模组", "高风量配置"),
      member(g5, "DEMO-SAS-12G", "后置扩展槽", "外接磁盘柜"),
      member(r49, "DEMO-P800-C", "电源仓", "标准配置"),
      member(r49, "DEMO-FAN-C", "中部风扇墙", "低功耗配置"),
    ],
    pending: [
      { id: "pending-field-07", modelId: g3, rawPn: "DEMO-FIELD-07", position: "前置盘笼", condition: "", source: "演示现场抄录", reason: "unknown", candidateIds: [] },
    ],
  };
}
