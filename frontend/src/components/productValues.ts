/** 商品值展示保留参数单位；未知对象也可读，不进入搜索索引。 */
export function displayValue(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === null || value === undefined) return "";
  if (Array.isArray(value)) return value.map(displayValue).join("、");
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    if ("value" in record) return [displayValue(record.value), record.unit].filter(Boolean).join(" ");
    return Object.entries(record).map(([key, item]) => `${key}：${displayValue(item)}`).join("；");
  }
  if (typeof value === "boolean") return value ? "是" : "否";
  return String(value);
}
const normalizeKey = (key: string) => key.trim().toLowerCase().replace(/[\s_-]+/g, "");

const parameterNames: Record<string, string> = {
  cores: "核数", corecount: "核数", cpucores: "核数", numberofcores: "核数", 核心数: "核数",
  threads: "线程数", threadcount: "线程数", numberofthreads: "线程数",
  interface: "接口", interfacetype: "接口", businterface: "接口", protocol: "接口协议",
  capacity: "容量", memorycapacity: "容量", storagecapacity: "容量", memorysize: "容量",
  frequency: "频率", clock: "频率", clockspeed: "频率", speed: "速率", datarate: "传输速率", transferrate: "传输速率",
  basefrequency: "主频", baseclock: "主频", processorbasefrequency: "主频",
  turbofrequency: "睿频", boostclock: "睿频", maxfrequency: "睿频", maxturbofrequency: "睿频",
  cache: "缓存", cachesize: "缓存", l2cache: "二级缓存", l3cache: "三级缓存",
  socket: "插槽", sockettype: "插槽", cpusocket: "插槽", formfactor: "尺寸", size: "尺寸",
  rpm: "转速", rotationalspeed: "转速", spindlespeed: "转速", dimensions: "外形尺寸",
  memorytype: "内存类型", generation: "代际", rank: "秩（Rank）", ranks: "秩（Rank）",
  moduletype: "模组类型", ecc: "ECC 纠错", eccsupport: "ECC 纠错", registered: "寄存缓冲",
  tdp: "热设计功耗", power: "功率", wattage: "功率", voltage: "电压", process: "制程", lithography: "制程",
  architecture: "架构", platform: "适用平台", application: "适用范围", compatibility: "兼容型号",
  devicetype: "部件类型", producttype: "产品类型", type: "类型", model: "型号", series: "系列",
  brand: "品牌", manufacturer: "制造商", condition: "成色", connector: "连接器", connectors: "连接器",
  ports: "端口数", portcount: "端口数", lanes: "通道数", channels: "通道数", memorychannels: "内存通道数",
  width: "宽度", height: "高度", length: "长度", weight: "重量", pins: "针脚数", pincount: "针脚数",
};

/** 只转换已知词条；料号、型号、品牌和未知内容不猜译。 */
export function parameterLabel(key: string): string {
  return parameterNames[normalizeKey(key)] || key;
}

const categoryNames: Record<string, string> = {
  cpu: "处理器", processor: "处理器", processors: "处理器", serverprocessor: "服务器处理器",
  memory: "内存", ram: "内存", memorymodule: "内存", servermemory: "服务器内存",
  storage: "存储", disk: "硬盘", harddisk: "硬盘", harddrive: "硬盘", hdd: "机械硬盘", ssd: "固态硬盘",
  motherboard: "主板", mainboard: "主板", systemboard: "主板", network: "网络设备",
  networkcard: "网卡", networkadapter: "网卡", nic: "网卡", switch: "交换机", transceiver: "光模块", backplane: "背板", powersupply: "电源模块", psu: "电源模块",
  fan: "风扇", heatsink: "散热器", cooling: "散热设备", cable: "线缆", server: "服务器",
  gpu: "图形处理器", graphicscard: "显卡", controller: "控制器", raidcontroller: "RAID 控制卡",
};

export function categoryLabel(value: string | null | undefined): string {
  if (!value) return "";
  const known = categoryNames[normalizeKey(value)];
  if (known) return known;
  const memory = /^(DDR\d[A-Z]*|LPDDR\d[A-Z]*)\s+(?:memory|ram)$/i.exec(value.trim());
  if (memory) return `${memory[1].toUpperCase()} 内存`;
  const disk = /^(SAS|SATA|NVMe|PCIe)\s+(HDD|SSD|hard\s*(?:disk|drive))$/i.exec(value.trim());
  return disk ? `${disk[1]} ${categoryLabel(disk[2])}` : value;
}

const enumNames: Record<string, string> = {
  yes: "是", no: "否", true: "是", false: "否", enabled: "已启用", disabled: "未启用",
  supported: "支持", unsupported: "不支持", unknown: "未知", none: "无", "n/a": "不适用",
  server: "服务器", desktop: "台式机", laptop: "笔记本", workstation: "工作站",
  registered: "寄存缓冲", unbuffered: "无缓冲", buffered: "带缓冲", loadreduced: "低负载",
  dualrank: "双秩", singlerank: "单秩", quadrank: "四秩", ecc: "ECC 纠错", nonecc: "无 ECC 纠错",
  good: "好件", bad: "坏件", used: "二手", new: "全新", refurbished: "翻新",
  internal: "内置", external: "外置", hotplug: "热插拔", hotswap: "热插拔", readonly: "只读",
};
const unitNames: Record<string, string> = {
  core: "核", cores: "核", thread: "线程", threads: "线程", inch: "英寸", inches: "英寸", in: "英寸", '"': "英寸",
  rpm: "转/分", "r/min": "转/分", watt: "瓦", watts: "瓦", w: "瓦", volt: "伏", volts: "伏", v: "伏",
  nm: "纳米", mm: "毫米", cm: "厘米", kg: "千克", pin: "针", pins: "针", port: "端口", ports: "端口",
};
export const unitLabel = (unit: string) => unitNames[unit.trim().toLowerCase()] || unit;

function scalarParameter(key: string, value: unknown, unit?: string): string {
  let text = displayValue(value);
  const label = parameterLabel(key);
  if (unit) {
    const translatedUnit = unitLabel(unit);
    if (text.toLowerCase().endsWith(unit.toLowerCase()) && translatedUnit !== unit) {
      text = `${text.slice(0, -unit.length).trimEnd()}${/[\u4e00-\u9fff]/.test(translatedUnit) ? "" : " "}${translatedUnit}`;
    } else if (text && !text.toLowerCase().endsWith(unit.toLowerCase()) && !text.endsWith(translatedUnit)) {
      text += `${/[\u4e00-\u9fff]/.test(translatedUnit) ? "" : " "}${translatedUnit}`;
    }
  }
  text = enumNames[normalizeKey(text)] || categoryLabel(text);
  // 匹配完整的数值+单位，不触碰 DDR4-2666P-R、SAS、PCIe 等标准型号。
  text = text.replace(/(\d+(?:\.\d+)?)\s*(cores?|threads?|inches?|rpm|watts?|volts?)\b/gi, (_, n: string, u: string) => `${n}${unitLabel(u)}`);
  if (label === "核数") text = text.replace(/^(\d+)\s*(?:核|核心)?$/, "$1核");
  if (label === "线程数") text = text.replace(/^(\d+)\s*(?:线程)?$/, "$1线程");
  if (label === "转速") text = text.replace(/^(\d+(?:\.\d+)?)$/, "$1转/分");
  if (label === "尺寸") text = text.replace(/(\d+(?:\.\d+)?)\s*(?:["″]|in\b)/gi, "$1英寸");
  return text;
}

/** 仅用于展示。编辑和 PATCH 继续保留原始键、值和单位，避免产生人工锁。 */
export function parameterValue(key: string, value: unknown): string {
  if (Array.isArray(value)) return value.map((item) => parameterValue(key, item)).join("、");
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    if ("value" in record) return scalarParameter(key, record.value, typeof record.unit === "string" ? record.unit : undefined);
    return Object.entries(record).map(([name, item]) => `${parameterLabel(name)}：${parameterValue(name, item)}`).join("；");
  }
  return scalarParameter(key, value);
}

const specOrder: Record<string, number> = { 核数: 1, 容量: 1, 接口: 2, 接口协议: 2, 插槽: 2, 内存类型: 3, 代际: 3, 主频: 3, 频率: 4, 睿频: 4, 速率: 4, 传输速率: 4, 转速: 5, 尺寸: 6 };
export function shortSpecs(specs: Record<string, unknown> | undefined): string {
  return Object.entries(specs || {}).filter(([, value]) => value !== null && value !== undefined && value !== "")
    .sort(([a], [b]) => (specOrder[parameterLabel(a)] || 10) - (specOrder[parameterLabel(b)] || 10))
    .slice(0, 3).map(([key, value]) => `${parameterLabel(key)}：${parameterValue(key, value)}`).join(" · ");
}
