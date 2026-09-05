/**
 * 原型样例数据。
 *
 * 口径来自甲方 2026-09 提供的四张氚云真实导出（入库单 52,119 明细行 / 2,938 单头、
 * 发货单 13,520 行、销售订单 815 行、退货返库单 57 行）：
 *  - 型号、描述、品牌写法、产品大类 / 小类、单位、仓库 / 库位、单号格式、参考价量级均取自真实表；
 *  - SN 全部是按真实格式生成的假值，**不含任何真实客户名、销售 / 项目经理 / 测试人员姓名、
 *    电话、快递单号**（这些列在真实导入里一律脱敏不入库）。
 * 生成是确定性的（固定种子），刷新页面数据不变；页面上的动作只改内存。
 */
import { MASKED_COLUMNS_RKD, MASKED_COLUMNS_XSDD } from "../domain/masking.ts";
import type {
  Attachment,
  AuditLog,
  BusinessSettings,
  CandidateSignal,
  Claim,
  CopyVersion,
  Deal,
  Dossier,
  DossierStatus,
  ImportBatch,
  InboxItem,
  InspectionRecord,
  KitVersion,
  PartIdentity,
  PriceMatchQuality,
  PriceRefSnapshot,
  ProvenanceKind,
  User,
  CandidateRow,
  ConditionGrade,
} from "../domain/types.ts";
import { candidateSignalsOf, repairabilityFromLocation, repairabilityReason } from "../domain/types.ts";

// ---------- 确定性随机 ----------
let seed = 20260903;
export function rnd(): number {
  seed = (seed * 1103515245 + 12345) & 0x7fffffff;
  return seed / 0x7fffffff;
}
export function pick<T>(arr: T[]): T {
  return arr[Math.floor(rnd() * arr.length)];
}
function between(a: number, b: number): number {
  return Math.round(a + rnd() * (b - a));
}
function iso(daysAgo: number, hour = 10): string {
  const d = new Date(Date.UTC(2026, 8, 3, hour, 0, 0));
  d.setUTCDate(d.getUTCDate() - daysAgo);
  return d.toISOString();
}
function dateOnly(daysAgo: number): string {
  return iso(daysAgo).slice(0, 10);
}
let idCounter = 1000;
export function nextId(prefix: string): string {
  idCounter += 1;
  return `${prefix}_${idCounter.toString(36)}`;
}
/** 假 UUID，模拟氚云明细「数据ID(不可修改)」（真实填充率 100% 且唯一，是稳定行键）。 */
function fakeObjectId(): string {
  const hex = "0123456789abcdef";
  let s = "";
  for (let i = 0; i < 32; i += 1) {
    if (i === 8 || i === 12 || i === 16 || i === 20) s += "-";
    s += hex[Math.floor(rnd() * 16)];
  }
  return s;
}

// ---------- 用户（全部化名，真实姓名绝不进原型） ----------
export const USERS: User[] = [
  { userId: "u_admin", name: "管理员", role: "admin", title: "业务负责人 / 系统管理员", active: true, dataCost: true, dataCustomer: true },
  { userId: "u_aqiang", name: "阿强", role: "operator", title: "数据管理员", active: true, dataCost: true, dataCustomer: true },
  { userId: "u_laozhou", name: "老周", role: "operator", title: "仓库 / 质检", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_xiaolin", name: "小林", role: "operator", title: "拍照建档员", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_xiaozhao", name: "小赵", role: "operator", title: "销售（渠道号 XY-01）", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_laowang", name: "老王", role: "operator", title: "销售（渠道号 XY-02）", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_xiaochen", name: "小陈", role: "operator", title: "销售（渠道号 TB-01）", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_boss", name: "老板", role: "viewer", title: "管理层", active: true, dataCost: true, dataCustomer: true },
];

// ---------- 型号目录 ----------
/**
 * 16 个型号全部取自真实导出：PN / 备件描述 / 产品品牌（带括号中文写法）/ 产品大类 / 产品小类 / 单位。
 * refPrice = 本公司销售订单价格库里该 PN 的成交单价中位数；**null = 该 PN 一笔成交都没有**。
 * 真实命中率 1,536 / 3,096 = 49.6%，所以这里 8 命中 / 8 未命中。
 */
interface CatalogPart extends PartIdentity {
  unit: string;
  refPrice: number | null;
  refSamples: number;
  /** 闲鱼 / 淘宝渠道恒「不含税 0%」，企业客户恒「含税 13%」 */
  refTaxRate: number;
  refChannel: string;
  matchQuality: PriceMatchQuality;
  /** 该 PN 在 3,096 件候选池里的实测件数 */
  poolCount: number;
  productName: string;
}
export const CATALOG: CatalogPart[] = [
  // —— 走量端：候选池里件数最多的几个 PN ——
  { partId: 40101, pnStd: "ST1800MM0129 V0230U4000000000", description: "Seagate HDD 1.8TB 10K 2.5 12G SAS", brand: "希捷（Seagate）", categoryMajor: "SAS-HDD-2.5", categoryMinor: "SAS-HDD-2.5-1.8TB", unit: "件", specs: { 容量: "1.8TB", 转速: "10K", 接口: "SAS 12Gb", 尺寸: "2.5″" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: 400, refSamples: 4, refTaxRate: 0, refChannel: "闲鱼", matchQuality: "exact", poolCount: 491, productName: "希捷 1.8T 10K SAS 服务器硬盘" },
  { partId: 40102, pnStd: "AL15SEB18EQ", description: "Sugon HDD 1.8TB 10K 2.5 12G SAS for I620-G30", brand: "中科曙光（Sugon）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "个", specs: { 容量: "1.8TB", 转速: "10K", 接口: "SAS 12Gb", 适用机型: "I620-G30" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: null, refSamples: 0, refTaxRate: 0, refChannel: "—", matchQuality: "exact", poolCount: 189, productName: "曙光 1.8T 10K SAS 服务器硬盘" },
  { partId: 40103, pnStd: "ST1200MM0009 V0230U2000000000 1XH200-003", description: "Seagate HDD 1.2TB 10K 2.5 12G SAS", brand: "希捷（Seagate）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "个", specs: { 容量: "1.2TB", 转速: "10K", 接口: "SAS 12Gb", 备注: "PN 串了固件版本段" }, resolveReason: "trgm", asOf: "2026-09-04", refPrice: 285, refSamples: 3, refTaxRate: 0, refChannel: "闲鱼", matchQuality: "normalized", poolCount: 181, productName: "希捷 1.2T 10K SAS 服务器硬盘" },
  { partId: 40104, pnStd: "02311SXE", description: "Huawei HDD 10TB 7.2K 3.5 6G SATA 256MB", brand: "华为（HUAWEI）2", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "PCS", specs: { 容量: "10TB", 转速: "7.2K", 接口: "SATA 6Gb", 缓存: "256MB" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: null, refSamples: 0, refTaxRate: 0, refChannel: "—", matchQuality: "exact", poolCount: 91, productName: "华为 10T 7.2K SATA 服务器硬盘" },
  { partId: 40105, pnStd: "AL15SEB12EQ", description: "Toshiba HDD 1.2T 10K 12G SAS", brand: "东芝（Toshiba）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "个", specs: { 容量: "1.2TB", 转速: "10K", 接口: "SAS 12Gb" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: null, refSamples: 0, refTaxRate: 0, refChannel: "—", matchQuality: "exact", poolCount: 69, productName: "东芝 1.2T 10K SAS 服务器硬盘" },
  { partId: 40106, pnStd: "02311JRE", description: "Huawei HDD 8TB 7.2K 6G 3.5 SATA", brand: "华为（HUAWEI）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "件", specs: { 容量: "8TB", 转速: "7.2K", 接口: "SATA 6Gb", 尺寸: "3.5″" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: 1500, refSamples: 1, refTaxRate: 0, refChannel: "闲鱼", matchQuality: "exact", poolCount: 63, productName: "华为 8T 7.2K SATA 服务器硬盘" },
  { partId: 40107, pnStd: "001M0D", description: "DELL HDD 1.2TB 10K 2.5 12G SAS", brand: "戴尔（DELL）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "件", specs: { 容量: "1.2TB", 转速: "10K", 接口: "SAS 12Gb" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: null, refSamples: 0, refTaxRate: 0, refChannel: "—", matchQuality: "exact", poolCount: 48, productName: "戴尔 1.2T 10K SAS 服务器硬盘" },
  { partId: 40108, pnStd: "02312RBV al15seb120n", description: "Huawei HDD 1.2TB 10K 2.5 12G SAS", brand: "华为（HUAWEI）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "个", specs: { 容量: "1.2TB", 转速: "10K", 接口: "SAS 12Gb", 备注: "PN 大小写混排、疑似两个件号连写" }, resolveReason: "manual", asOf: "2026-09-04", refPrice: null, refSamples: 0, refTaxRate: 0, refChannel: "—", matchQuality: "suspect", poolCount: 22, productName: "华为 1.2T 10K SAS 服务器硬盘" },
  // —— 高价端：GPU / RAID / SSD ——
  { partId: 40201, pnStd: "692-2G520-0200-000", description: "NVIDIA H100 SXM5 80GB", brand: "英伟达（NVIDIA）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "块", specs: { 显存: "80GB HBM3", 形态: "SXM5", 用途: "数据中心 GPU" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: null, refSamples: 0, refTaxRate: 0, refChannel: "—", matchQuality: "exact", poolCount: 21, productName: "英伟达 H100 SXM5 80GB 计算卡" },
  { partId: 40202, pnStd: "699-5G150-0500-302", description: "NVIDIA Quadro RTX 8000 48GB GDDR6 Graphics Card", brand: "英伟达（NVIDIA）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "块", specs: { 显存: "48GB GDDR6", 形态: "PCIe 双槽", 用途: "专业图形卡" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: 5800, refSamples: 1, refTaxRate: 0, refChannel: "闲鱼", matchQuality: "exact", poolCount: 5, productName: "英伟达 Quadro RTX 8000 48G 显卡" },
  { partId: 40203, pnStd: "695-2G520-0280-001", description: "NVIDIA H200 SXM5 141 GB", brand: "英伟达（NVIDIA）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "块", specs: { 显存: "141GB HBM3e", 形态: "SXM5", 用途: "数据中心 GPU" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: null, refSamples: 0, refTaxRate: 0, refChannel: "—", matchQuality: "exact", poolCount: 2, productName: "英伟达 H200 SXM5 141G 计算卡" },
  { partId: 40204, pnStd: "9560-8i", description: "LSI PCIe Gen 4.0 RAID Card SAS3908 12Gb/s SAS HBA", brand: "艾萨华（LSI）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "个", specs: { 芯片: "SAS3908", 接口: "PCIe Gen4", 端口: "8i", 速率: "12Gb/s" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: 4200, refSamples: 1, refTaxRate: 0, refChannel: "闲鱼", matchQuality: "exact", poolCount: 4, productName: "LSI 9560-8i 阵列卡" },
  { partId: 40205, pnStd: "SSDPE2KX040T8", description: "Intel SSD 4TB DC P4510 PCIe 3.1 x 4 MLC HHHL", brand: "英特尔（INTEL）", categoryMajor: "固态硬盘", categoryMinor: "固态硬盘-U.2 NVME固态硬盘", unit: "件", specs: { 容量: "4TB", 接口: "PCIe 3.1 x4 NVMe", 颗粒: "MLC" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: 2500, refSamples: 1, refTaxRate: 0, refChannel: "闲鱼", matchQuality: "exact", poolCount: 1, productName: "英特尔 P4510 4T NVMe 固态硬盘" },
  // —— 内存 / 电源 / 光模块 ——
  { partId: 40301, pnStd: "HMA84GR7CJR4N-VK", description: "SK Hynix Memory 32GB 2R*4 PC4-2666V", brand: "海力士（SK hynix）", categoryMajor: "四代内存-DDR4(PC4)", categoryMinor: "四代内存-DDR4(PC4)-2666Mhz(21300)", unit: "个", specs: { 容量: "32GB", 类型: "DDR4 RDIMM", 频率: "2666MHz", Rank: "2Rx4" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: 1280, refSamples: 15, refTaxRate: 0, refChannel: "闲鱼", matchQuality: "exact", poolCount: 0, productName: "海力士 32G DDR4 2666 服务器内存" },
  { partId: 40302, pnStd: "EPW750-12A", description: "华为 PW750-12A 750W AC 铂金电源模块（含中国制式墙插交流电源线）", brand: "华为（HUAWEI）", categoryMajor: "电源", categoryMinor: "电源-750W", unit: "个", specs: { 功率: "750W", 认证: "80Plus 铂金", 类型: "热插拔 AC" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: 40, refSamples: 5, refTaxRate: 0, refChannel: "闲鱼", matchQuality: "exact", poolCount: 0, productName: "华为 750W 铂金电源模块" },
  { partId: 40303, pnStd: "0231A890", description: "功能模块-H3C WA2200-EWPAM1SFP-SFP模块--40~85℃,1310nm,15km,LC-国内海外合", brand: "新华三（H3C）", categoryMajor: "原始系统", categoryMinor: "原始系统-原始", unit: "台", specs: { 波长: "1310nm", 距离: "15km", 接口: "LC", 温度: "-40~85℃" }, resolveReason: "exact", asOf: "2026-09-04", refPrice: null, refSamples: 0, refTaxRate: 0, refChannel: "—", matchQuality: "exact", poolCount: 0, productName: "华三 SFP 单模光模块 15km" },
];

/** 项目名称一律脱敏写法：真实导出里这一列是「客户名 + 合同期」，绝不入库。 */
const PROJECTS = ["某运营商集成维保项目", "某运营商云数据平台维保", "某电信运营商云计算备件维保", "某银行数据中心维保", "某政务云平台维保"];

/** 仓库 / 库位真实组合。前 8 个是候选池里实测出现过的组合（件数为实测值）。 */
export interface LocationPair {
  warehouse: string;
  location: string;
  /** 该组合在 3,096 件候选池里的实测件数（候选池口径 = 三信号并集 ∧ 数据状态已生效）；0 = 非候选区。
   *  前 14 项合计恰为 3,096。注意 C 信号全集（未过滤数据状态）另有口径：硬盘不可维修-1 为 2,773。 */
  poolCount: number;
}
export const LOCATIONS: LocationPair[] = [
  { warehouse: "北京成品仓", location: "硬盘不可维修-1", poolCount: 2772 },
  { warehouse: "门头沟废品仓", location: "1", poolCount: 136 },
  { warehouse: "门头沟仓", location: "坏件", poolCount: 64 },
  { warehouse: "北京成品仓", location: "SSD固态报废", poolCount: 48 },
  { warehouse: "北京成品仓", location: "卡不可维修", poolCount: 27 },
  { warehouse: "门头沟仓", location: "尸体卡", poolCount: 18 },
  { warehouse: "门头沟坏品仓", location: "1", poolCount: 12 },
  { warehouse: "门头沟废品仓", location: "尸体卡", poolCount: 8 },
  { warehouse: "门头沟废品仓", location: "坏件", poolCount: 3 },
  { warehouse: "（源表仓库为空）", location: "1", poolCount: 3 },
  { warehouse: "门头沟坏品仓", location: "坏件", poolCount: 2 },
  { warehouse: "门头沟废品仓", location: "Z-2", poolCount: 1 },
  { warehouse: "（源表仓库为空）", location: "Z-2", poolCount: 1 },
  { warehouse: "（源表仓库为空）", location: "F-4", poolCount: 1 },
  // 非候选区（对照用）
  { warehouse: "北京成品仓", location: "硬盘可维修-1", poolCount: 0 },
  { warehouse: "门头沟成品仓", location: "1", poolCount: 0 },
  { warehouse: "北京成品仓", location: "B2-3", poolCount: 0 },
  { warehouse: "天津仓", location: "货架3-1", poolCount: 0 },
];
/** 生成档案时只轮转「量级够大」的组合，避免演示数据里出现只有 1 件的长尾组合（含源表仓库为空的 5 件）。
 *  完整的 14 项候选池组合仍由 LOCATIONS 提供给系统设置页展示。 */
const POOL_LOCATIONS = LOCATIONS.filter((l) => l.poolCount >= 8);

/**
 * 故障现象：真实导出里 52,082/52,119 为空，候选池 3,096 件里只有 36 件非空（约 1.2%）。
 * 所以这里绝大多数件是空字符串（原型只有 30 条样例，命中率略调高到约 10%，
 * 否则一条有值的都看不到、演示不出「有故障现象」那条分支）。取值全部来自真实样例。
 */
const FAULTS = ["不识别", "BMC", "显存故障", "CPU针脚断", "主板点不亮", "核心坏", "infoROM,xid79", "SXM芯片过热", "物理识别命令不识别", "开机卡死"];
function maybeFault(): string {
  return rnd() < 0.1 ? pick(FAULTS) : "";
}

const SWATCHES = ["#2F5F9E", "#3A6E8F", "#4A5F8A", "#2B6F6B", "#5B5F9E", "#35507A", "#3D7A94", "#4C6D93"];

/**
 * SN 生成：按真实长度分布混合 —— 8 位字母数字（WFQ7XB2M 型）最多，
 * 其次 20 位、16 位、13 位纯数字。真实数据里自贴码 == SN（52,111/52,119）。
 */
function fakeSn(): string {
  const A = "ABCDEFGHJKLMNPQRSTUVWXYZ";
  const D = "0123456789";
  const r = rnd();
  const len = r < 0.45 ? 8 : r < 0.7 ? 20 : r < 0.88 ? 16 : 13;
  const digitsOnly = len === 13;
  let s = "";
  for (let i = 0; i < len; i += 1) {
    s += digitsOnly || rnd() < 0.5 ? D[Math.floor(rnd() * 10)] : A[Math.floor(rnd() * A.length)];
  }
  return s;
}
function headNoOf(prefix: "RKD" | "FKD" | "XSDD", daysAgo: number, n: number): string {
  return `${prefix}-${dateOnly(daysAgo).replace(/-/g, "")}-${String(n).padStart(4, "0")}`;
}

function makeAttachment(kind: Attachment["kind"], name: string, by: string, daysAgo: number): Attachment {
  return { fileId: nextId("f"), kind, fileName: name, swatch: pick(SWATCHES), sizeKb: between(180, 2400), uploadedBy: by, uploadedAt: iso(daysAgo, between(9, 17)) };
}

const PRICE_BOOK_BATCH = "b_pb01";

/**
 * 参考价快照：来源是**本公司销售订单价格库**（本地导入 销售订单.xlsx 抽出的 317 个有效 PN），
 * 不是外部系统接口。渠道以闲鱼 / 淘宝为主，税基「未税」；企业客户行才是含税 13%。
 */
function makePriceRef(p: CatalogPart, daysAgo: number): PriceRefSnapshot {
  const base = p.refPrice;
  const matched = base !== null;
  const salesLines = matched
    ? Array.from({ length: Math.max(1, Math.min(p.refSamples, 6)) }, (_, i) => {
        const ex = Math.round(base * (0.8 + rnd() * 0.45));
        return { orderDate: dateOnly(between(5, 170) + i * 3), qty: rnd() < 0.3 ? between(10, 60) : between(1, 6), priceInc: Math.round(ex * 1.13), priceEx: ex, sourceType: "销售订单", customerOrSupplier: pick(["闲鱼渠道号 XY-01", "闲鱼渠道号 XY-03", "淘宝渠道号 TB-01", "企业客户（含税 13%）"]) };
      }).sort((a, b) => (a.orderDate < b.orderDate ? 1 : -1))
    : [];
  const lot = salesLines.filter((l) => l.qty >= 10);
  const small = salesLines.filter((l) => l.qty < 10);
  const med = (xs: number[]): number | null => {
    if (!xs.length) return null;
    const s = [...xs].sort((a, b) => a - b);
    return s[Math.floor(s.length / 2)];
  };
  const miss = { value: null, basis: "ex_tax" as const, visibility: "no_price_ref" as const };
  return {
    refId: nextId("ref"),
    partId: p.partId,
    fetchedAt: iso(daysAgo, 2),
    priceBookBatchId: PRICE_BOOK_BATCH,
    matched,
    matchQuality: p.matchQuality,
    dataFreshnessSales: salesLines[0]?.orderDate ?? null,
    dataFreshnessPurchase: null,
    metrics: [
      {
        metric: "ref_sale_price",
        label: "参考成交价（同 PN 中位）",
        value: base,
        basis: "ex_tax",
        taxRate: matched ? p.refTaxRate : undefined,
        sampleCount: p.refSamples || undefined,
        scope: matched ? `${p.refChannel}·价格库` : "价格库无此 PN",
        visibility: matched ? "value" : "no_price_ref",
        endpoint: "GET /api/price-book",
      },
      {
        metric: "unit_price_small_lot",
        label: "小批成交价（数量<10 中位）",
        value: med(small.map((l) => l.priceEx)),
        basis: "ex_tax",
        taxRate: matched ? 0 : undefined,
        sampleCount: small.length || undefined,
        scope: "单件 2C 变卖应取这一档",
        visibility: matched ? (small.length ? "value" : "missing") : "no_price_ref",
        endpoint: "GET /api/price-book",
      },
      {
        metric: "lot_price",
        label: "批量成交价（数量≥10 中位）",
        value: med(lot.map((l) => l.priceEx)),
        basis: "ex_tax",
        taxRate: matched ? 0 : undefined,
        sampleCount: lot.length || undefined,
        scope: "打包甩货口径，仅作下限",
        visibility: matched ? (lot.length ? "value" : "missing") : "no_price_ref",
        endpoint: "GET /api/price-book",
      },
      {
        metric: "enterprise_price",
        label: "企业客户成交价",
        value: matched && rnd() < 0.3 ? Math.round(base * 1.2 * 1.13) : null,
        basis: "inc_tax",
        taxRate: 13,
        scope: "2B 口径，含税",
        visibility: matched ? (rnd() < 0.3 ? "value" : "missing") : "no_price_ref",
        endpoint: "GET /api/price-book",
      },
      {
        metric: "origin_sale_price",
        label: "该件当初售出价（返库单自带）",
        ...miss,
        scope: "仅销售退货 / 返库件有值",
        endpoint: "GET /api/dossiers/{id}",
        visibility: "missing" as const,
      },
      {
        metric: "sales_floor_ex_tax",
        label: "人工底价（未设）",
        value: null,
        basis: "ex_tax",
        visibility: "unset",
        endpoint: "POST /api/price-book/{pn}/manual",
      },
    ],
    salesLines,
    purchaseLines: [],
  };
}

function makeInspection(cat: string, grade: ConditionGrade, fault: string, by: string, daysAgo: number, reportId?: string): InspectionRecord {
  const defects = fault ? [{ code: "FUNC", desc: fault }] : [];
  if (rnd() < 0.4) defects.push({ code: "COSM", desc: pick(["外壳轻微划痕", "标签有磨损", "金手指轻微氧化", "螺丝孔位有使用痕迹"]) });
  return {
    conclusion: defects.length ? `${cat}功能${fault ? "异常：" + fault : "正常"}，作${grade}出售` : `${cat}实测通电正常，外观${grade}`,
    conditionGrade: grade,
    defects,
    reportFileIds: reportId ? [reportId] : [],
    recordedBy: by,
    recordedAt: iso(daysAgo, 14),
  };
}

function makeCopy(d: Dossier, p: CatalogPart, version: number, by: "llm" | "template" | "manual", daysAgo: number): CopyVersion {
  const grade = d.inspection?.conditionGrade ?? "功能件";
  const specText = Object.values(p.specs).join(" ");
  const rep = repairabilityFromLocation(d.h3Location);
  const title = `${grade} ${p.brand} ${p.pnStd} ${specText}`.slice(0, 30);
  // 故障现象在真实数据里 98.8% 为空，所以「已知异常」必须有一个「源系统未记录」的常态分支
  const faultLine = d.h3FaultDesc
    ? `【已知异常】${d.h3FaultDesc}（来自氚云故障现象）。`
    : `【已知异常】源系统未记录异常，以下按本次实测结论描述：${d.inspection?.conclusion ?? "尚未检测，暂不挂出"}。`;
  const description = [
    `【主体信息】${p.productName}，原厂 PN ${p.pnStd}，${p.description}。`,
    `【成色定义】${grade}，${d.inspection?.defects.length ? "有以下已知瑕疵：" + d.inspection.defects.map((x) => x.desc).join("、") : "无明显瑕疵"}。`,
    `【版本配置】${Object.entries(p.specs).map(([k, v]) => `${k}: ${v}`).join("，")}。`,
    `【来源渠道】公司自有退回件，来源单据编号 ${d.sourceRef.headNo}，入库日期 ${d.h3InboundDate}。`,
    `【配件清单】仅主体，不含托架 / 线缆。`,
    `【关键参数】${specText}。`,
    faultLine,
    `【交付方式】一件一链接，实物拍摄，${rep === "irreparable" ? "按故障件 / 配件级出售，不保证功能" : "发货前复测通电"}，顺丰 / 京东发货。`,
  ].join("\n");
  const sensitiveHits = by === "template" ? [] : rnd() < 0.2 ? ["微信"] : [];
  return {
    copyId: nextId("cp"),
    version,
    title,
    description: sensitiveHits.length ? description + "\n有问题可以加微信详聊。" : description,
    keywords: [p.brand, p.pnStd, p.categoryMinor, grade, "服务器配件", "企业级", "拆机"].slice(0, 7),
    categoryPath: `电脑硬件 > ${p.categoryMajor}`,
    generatedBy: by,
    llmModel: by === "llm" ? "deepseek-chat" : undefined,
    webSources: by === "llm" ? [
      { url: `https://www.goofish.com/search?q=${encodeURIComponent(p.pnStd)}`, usedFor: "wording", excerpt: "同款在售常用描述：企业级、拆机、通电正常" },
      { url: `https://search.jd.com/Search?keyword=${encodeURIComponent(p.pnStd)}`, usedFor: "spec", excerpt: `${p.description} 规格佐证` },
    ] : [],
    sensitiveHits,
    createdBy: by === "manual" ? "阿强" : "系统",
    createdAt: iso(daysAgo, 15),
  };
}

function makeKit(d: Dossier, version: number, status: KitVersion["status"], daysAgo: number, checkedAll: boolean): KitVersion {
  const copy = d.copies[d.copies.length - 1];
  const imgs = d.attachments.filter((a) => a.kind.startsWith("photo")).map((a) => a.fileId).slice(0, 9);
  const mark = { checkedBy: "阿强", at: iso(daysAgo, 16) };
  return {
    kitVersionId: nextId("kit"),
    version,
    copyId: copy.copyId,
    imageFileIds: imgs,
    posterFileId: d.attachments.find((a) => a.kind === "poster")?.fileId,
    reportBundleFileId: d.attachments.find((a) => a.kind === "report_bundle")?.fileId,
    status,
    checklist: {
      title: checkedAll ? mark : null,
      description: checkedAll ? mark : null,
      defects: checkedAll || rnd() < 0.5 ? mark : null,
      sensitive_words: checkedAll ? mark : null,
      images_match: checkedAll ? mark : null,
    },
    sensitiveHits: copy.sensitiveHits,
    sourceEvidencePublic: `公司自有退回件，来源单据编号 ${d.sourceRef.headNo}，入库日期 ${d.h3InboundDate}`,
    readyAt: status === "ready" ? iso(daysAgo, 16) : undefined,
    createdAt: iso(daysAgo, 15),
  };
}

// ---------- 构造档案 ----------
type Plan = { status: DossierStatus; identity: "sn" | "internal"; prov: ProvenanceKind; claimants?: string[]; sold?: boolean; kitExpired?: boolean };
/** 候选池实测构成：维保拆旧返件 2,811 (90.8%) / 其他入库 277 (8.9%) / 销售退货 8 (0.3%)。 */
const PLAN: Plan[] = [
  { status: "enrich", identity: "sn", prov: "warranty_teardown" },
  { status: "enrich", identity: "sn", prov: "warranty_teardown" },
  { status: "enrich", identity: "sn", prov: "other_inbound" },
  { status: "enrich", identity: "sn", prov: "warranty_teardown" },
  { status: "enrich", identity: "sn", prov: "sales_return" },
  { status: "enrich", identity: "sn", prov: "warranty_teardown", kitExpired: true },
  { status: "enrich", identity: "sn", prov: "warranty_teardown" },
  { status: "ready", identity: "sn", prov: "warranty_teardown" },
  { status: "ready", identity: "sn", prov: "warranty_teardown" },
  { status: "ready", identity: "sn", prov: "other_inbound" },
  { status: "ready", identity: "sn", prov: "warranty_teardown" },
  { status: "ready", identity: "sn", prov: "warranty_teardown" },
  { status: "ready", identity: "sn", prov: "sales_return" },
  { status: "ready", identity: "sn", prov: "warranty_teardown" },
  { status: "ready", identity: "sn", prov: "other_inbound" },
  { status: "claimed", identity: "sn", prov: "warranty_teardown", claimants: ["u_xiaozhao"] },
  { status: "claimed", identity: "sn", prov: "warranty_teardown", claimants: ["u_xiaozhao", "u_laowang"] },
  { status: "claimed", identity: "sn", prov: "warranty_teardown", claimants: ["u_laowang"] },
  { status: "claimed", identity: "sn", prov: "other_inbound", claimants: ["u_xiaochen"] },
  { status: "claimed", identity: "sn", prov: "warranty_teardown", claimants: ["u_xiaozhao", "u_xiaochen"] },
  { status: "claimed", identity: "sn", prov: "warranty_teardown", claimants: ["u_laowang"] },
  { status: "sold", identity: "sn", prov: "warranty_teardown", claimants: ["u_xiaozhao"], sold: true },
  { status: "sold", identity: "sn", prov: "warranty_teardown", claimants: ["u_laowang", "u_xiaozhao"], sold: true },
  { status: "sold", identity: "sn", prov: "sales_return", claimants: ["u_xiaochen"], sold: true },
  { status: "sold", identity: "sn", prov: "other_inbound", claimants: ["u_xiaozhao"], sold: true },
  { status: "sold", identity: "sn", prov: "warranty_teardown", claimants: [], sold: true },
  { status: "closed", identity: "sn", prov: "warranty_teardown" },
  { status: "void", identity: "sn", prov: "warranty_teardown" },
  { status: "enrich", identity: "sn", prov: "warranty_teardown" },
  { status: "ready", identity: "sn", prov: "warranty_teardown" },
];

const INBOUND_CATEGORY: Record<ProvenanceKind, string> = {
  warranty_teardown: "维保拆旧返件",
  other_inbound: "其他入库",
  sales_return: "销售退货",
};

/** 三路信号判定统一走 domain/types.ts 的纯函数（有单测覆盖）。 */
const signalsOf = candidateSignalsOf;
function reasonOf(signals: CandidateSignal[], testResult: string, warehouse: string, location: string): string {
  const parts: string[] = [];
  if (signals.includes("location")) parts.push(repairabilityReason(location));
  if (signals.includes("warehouse")) parts.push(`仓库「${warehouse}」是坏品 / 废品仓`);
  if (signals.includes("test")) parts.push(`测试结果「${testResult}」`);
  if (!parts.length) return "三路信号均未命中，不是候选";
  return parts.join("；") + (signals.length === 1 && signals[0] === "location" ? "（测试结果仍为成品，仅靠库位识别）" : "");
}

export function buildDossiers(): Dossier[] {
  const dossiers: Dossier[] = [];
  let seq = 0;
  let headSeq = 0;
  const userName = (id: string) => USERS.find((u) => u.userId === id)!.name;
  for (const plan of PLAN) {
    const p = CATALOG[seq % CATALOG.length];
    const createdDaysAgo = between(3, 40);
    seq += 1;
    headSeq += 1;
    const headNo = headNoOf("RKD", createdDaysAgo + 2, ((headSeq * 7) % 23) + 1);
    const sn = fakeSn();
    // 真实数据里自贴码 == SN（52,111/52,119，99.98%）
    const selfCode = sn;
    const internalNo = `U-202608-${String(seq).padStart(4, "0")}`;
    const fault = maybeFault();
    const dossierNo = `EC-2026${String(8 + (seq > 20 ? 1 : 0)).padStart(2, "0")}${String(between(1, 28)).padStart(2, "0")}-${String(seq).padStart(4, "0")}`;
    const lp = POOL_LOCATIONS[seq % POOL_LOCATIONS.length];
    // 94.6% 的候选件测试结果仍是「成品」，靠库位而不是测试结果识别
    const testResult = lp.warehouse === "门头沟废品仓" ? "废品" : lp.warehouse === "门头沟坏品仓" ? "坏品" : "成品";
    const d: Dossier = {
      dossierId: nextId("d"),
      dossierNo,
      identityKind: plan.identity,
      identityKey: plan.identity === "internal" ? internalNo : sn,
      snRaw: plan.identity === "internal" ? undefined : sn,
      selfCode: plan.identity === "internal" ? undefined : selfCode,
      internalNo,
      generation: 1,
      pnRaw: p.pnStd,
      pnStd: p.pnStd,
      part: rnd() < 0.9 || plan.status !== "enrich" ? { partId: p.partId, pnStd: p.pnStd, description: p.description, brand: p.brand, categoryMajor: p.categoryMajor, categoryMinor: p.categoryMinor, specs: p.specs, resolveReason: p.resolveReason, asOf: p.asOf } : undefined,
      provenanceKind: plan.prov,
      sourceRef: { docType: "rkd_inbound", headNo, lineSeq: between(1, 9), batchId: "b_0001" },
      projectNameSnapshot: pick(PROJECTS),
      wbddNo: `WBDD-2026${String(between(1, 8)).padStart(2, "0")}-${String(between(100, 999))}`,
      h3TestResult: testResult,
      h3FaultDesc: fault,
      h3Warehouse: lp.warehouse,
      h3Location: lp.location,
      h3InboundDate: dateOnly(createdDaysAgo + 2),
      // 氚云入库单的采购单价 104/52,119 非空且值全为 0、销售单价只覆盖销售退货 491 行 → 不作价格旁证
      h3PurchaseUnitPrice: undefined,
      h3SalesUnitPrice: plan.prov === "sales_return" && p.refPrice ? p.refPrice : undefined,
      status: plan.status,
      attachments: [],
      copies: [],
      kits: [],
      claims: [],
      timeline: [],
      createdAt: iso(createdDaysAgo, 11),
      updatedAt: iso(Math.max(0, createdDaysAgo - 2), 11),
    };
    d.timeline.push({ at: d.createdAt, actor: "阿强", kind: "created", text: `导入批次应用，建档（来源 ${headNo} 第 ${d.sourceRef.lineSeq} 行；${reasonOf(signalsOf(testResult, lp.warehouse, lp.location), testResult, lp.warehouse, lp.location)}）` });
    if (d.part) d.timeline.push({ at: iso(createdDaysAgo, 11), actor: "系统", kind: "part_resolved", text: `型号解析到 ${p.pnStd}（${p.resolveReason === "exact" ? "精确匹配" : p.resolveReason === "trgm" ? "归一化后匹配" : "人工指定"}）` });

    const hasInspection = plan.status !== "enrich" || rnd() < 0.5;
    const hasPhotos = plan.status !== "enrich" || rnd() < 0.5;
    if (hasInspection) {
      const rep = makeAttachment("report_pdf", `${d.identityKey}__report.pdf`, "老周", createdDaysAgo - 1);
      d.attachments.push(rep);
      const grade: ConditionGrade = testResult === "废品" ? "故障件" : repairabilityFromLocation(lp.location) === "irreparable" ? pick(["故障件", "故障件", "功能件"]) : pick(["95新", "9成新", "8成新", "功能件"]);
      d.inspection = makeInspection(p.categoryMajor, grade, fault, "老周", createdDaysAgo - 1, rep.fileId);
      d.timeline.push({ at: d.inspection.recordedAt, actor: "老周", kind: "inspection", text: `上传检测报告，成色 ${grade}（氚云导出无任何图片与检测报告，全部人工产生）` });
    }
    if (hasPhotos) {
      const kinds: Attachment["kind"][] = ["photo_main", "photo_label", "photo_detail", "photo_detail"];
      if (d.inspection?.defects.length) kinds.push("photo_defect");
      if (rnd() < 0.5) kinds.push("photo_test");
      kinds.forEach((k, i) => d.attachments.push(makeAttachment(k, `${d.identityKey}__${String(i + 1).padStart(2, "0")}.jpg`, "小林", createdDaysAgo - 2)));
      d.timeline.push({ at: iso(createdDaysAgo - 2, 15), actor: "小林", kind: "photos", text: `zip 批量上传匹配 ${kinds.length} 张图片` });
    }
    if (d.part && (plan.status !== "enrich" || rnd() < 0.7)) {
      d.priceRef = makePriceRef(p, 1);
    }
    if (plan.status !== "enrich" || plan.kitExpired) {
      d.copies.push(makeCopy(d, p, 1, "llm", createdDaysAgo - 3));
      if (rnd() < 0.4) d.copies.push(makeCopy(d, p, 2, "manual", createdDaysAgo - 3));
      d.attachments.push(makeAttachment("poster", `${d.identityKey}__poster.jpg`, "系统", createdDaysAgo - 3));
      d.attachments.push(makeAttachment("report_bundle", `${d.identityKey}__bundle.pdf`, "系统", createdDaysAgo - 3));
      d.timeline.push({ at: iso(createdDaysAgo - 3, 15), actor: "系统", kind: "dressing", text: "打扮完成：LLM 文案 v1、联网补全 2 条来源、海报、报告合并 PDF" });
      if (plan.kitExpired) {
        const kit = makeKit(d, 1, "expired", createdDaysAgo - 3, false);
        kit.expiredReason = "检测结论已修改";
        d.kits.push(kit);
        d.timeline.push({ at: iso(createdDaysAgo - 1, 9), actor: "老周", kind: "kit_expired", text: "检测结论修改，准备包 v1 过期，档案退回待补全" });
      } else {
        d.kits.push(makeKit(d, 1, "ready", createdDaysAgo - 3, plan.status === "sold" || rnd() < 0.5));
        d.timeline.push({ at: iso(createdDaysAgo - 3, 16), actor: "系统", kind: "ready", text: "补全项齐，准备包 v1 就绪，档案进入可领" });
      }
    }
    for (const [i, uid] of (plan.claimants ?? []).entries()) {
      const claim: Claim = {
        claimId: nextId("cl"),
        dossierId: d.dossierId,
        claimantUserId: uid,
        claimantName: userName(uid),
        status: "active",
        claimedVia: "self",
        note: i === 1 ? "我这边有个客户在找这个型号" : undefined,
        claimedAt: iso(createdDaysAgo - 4 + i, 10 + i),
      };
      d.claims.push(claim);
      d.timeline.push({ at: claim.claimedAt, actor: claim.claimantName, kind: "claimed", text: `点「我来卖」认领${claim.note ? "：" + claim.note : ""}` });
    }
    if (plan.sold) {
      const seller = plan.claimants?.[0] ?? "u_xiaochen";
      if (!plan.claimants?.length) {
        d.claims.push({ claimId: nextId("cl"), dossierId: d.dossierId, claimantUserId: seller, claimantName: userName(seller), status: "active", claimedVia: "admin_reassign", claimedAt: iso(createdDaysAgo - 8, 9), note: "成交回填自动补领单" });
      }
      const anchor = p.refPrice ?? 300;
      const price = Math.round((anchor * (d.inspection?.conditionGrade === "故障件" ? 0.25 : 0.55)) / 10) * 10 + 8;
      const channel: Deal["channel"] = seller === "u_xiaochen" ? "taobao" : "xianyu";
      const deal: Deal = {
        dealId: nextId("dl"),
        dealNo: `SS-2026${String(8 + 1).padStart(2, "0")}${String(between(1, 3)).padStart(2, "0")}-${String(seq).padStart(4, "0")}`,
        dossierId: d.dossierId,
        soldByUserId: seller,
        soldByName: userName(seller),
        soldPrice: price,
        soldAt: dateOnly(between(0, 6)),
        buyerNote: pick(["杭州买家，做机房备件", "深圳买家，自用", "同城自提", "北京买家，二次询价后成交"]),
        channel,
        channelAccountText: channel === "taobao" ? "TB-01" : pick(["XY-01", "XY-02", undefined]) as string | undefined,
        listPrice: price + between(20, 120),
        status: "sold",
        filledBy: userName(seller),
        filledAt: iso(between(0, 5), 20),
      };
      d.deal = deal;
      d.claims.forEach((c) => {
        if (c.claimantUserId === seller) c.status = "closed_by_sale";
        else { c.status = "closed_by_sale"; c.closedAt = deal.filledAt; c.closeReason = "已由 " + deal.soldByName + " 售出"; }
      });
      d.timeline.push({ at: deal.filledAt, actor: deal.soldByName, kind: "sold", text: `成交回填：¥${deal.soldPrice}，${deal.buyerNote}` });
    }
    if (plan.status === "closed") {
      d.terminalReason = "returned_to_source";
      d.timeline.push({ at: iso(createdDaysAgo - 5, 10), actor: "管理员", kind: "closed", text: "终止：客户要求退回（退回来源）" });
    }
    if (plan.status === "void") {
      d.timeline.push({ at: iso(createdDaysAgo - 1, 10), actor: "阿强", kind: "void", text: "作废：与同 SN 的另一条档案重复建档" });
    }
    d.timeline.sort((a, b) => (a.at < b.at ? -1 : 1));
    dossiers.push(d);
  }
  return dossiers;
}

// ---------- 导入批次 ----------
/** 空列：氚云导出即全空 / 恒定值，不是被系统丢掉的。 */
const BLANK_COLUMNS = [
  "备件明细.图片/附件（52,117/52,119 空，非空值是字符串 0）",
  "备件明细.测试报告（51,867/52,119 空，非空值全是 0）",
  "退返入库通知单(必填)（0/52,119）",
  "备件明细.采购单价(必填)（104/52,119 非空且值全为 0）",
  "备件明细.待入数量 / 已入数量（全空）",
  "填价完成 / 测试完成 / 是否需测试（恒为「否」）",
];

interface RowSpec {
  key: string;
  headNo: string;
  lineSeq: number;
  inboundDate: string;
  prov: ProvenanceKind;
  dataStatus?: string;
  pnIdx: number;
  locIdx: number;
  testOverride?: string;
  sn?: string;
  snSuspect?: boolean;
  selected?: boolean;
  reasonOverride?: string;
  pnOverride?: string;
  brandOverride?: string;
  priceOverride?: number | null;
}
function makeRow(sp: RowSpec): CandidateRow {
  const p = CATALOG[sp.pnIdx];
  const lp = LOCATIONS[sp.locIdx];
  const test = sp.testOverride ?? (lp.warehouse === "门头沟废品仓" ? "废品" : lp.warehouse === "门头沟坏品仓" ? "坏品" : "成品");
  const signals = signalsOf(test, lp.warehouse, lp.location);
  const sn = sp.sn ?? fakeSn();
  const dataStatus = sp.dataStatus ?? "已生效";
  const pn = sp.pnOverride ?? p.pnStd;
  const price = sp.priceOverride !== undefined ? sp.priceOverride : p.refPrice;
  const selectable = signals.length > 0 && dataStatus === "已生效";
  return {
    key: sp.key,
    headNo: sp.headNo,
    lineObjectId: fakeObjectId(),
    lineSeq: sp.lineSeq,
    inboundDate: sp.inboundDate,
    inboundCategory: INBOUND_CATEGORY[sp.prov],
    dataStatus,
    testResult: test,
    faultDesc: maybeFault(),
    pn,
    pnStd: pn.trim().toUpperCase().replace(/‑/g, "-").replace(/\s+/g, " "),
    brandName: sp.brandOverride ?? p.brand,
    selfCode: sn,
    sn,
    qty: 1,
    warehouse: lp.warehouse,
    locationRaw: lp.location,
    signals,
    repairability: repairabilityFromLocation(lp.location),
    priceRefMedian: price,
    provenanceKind: sp.prov,
    candidateReason:
      sp.reasonOverride ??
      (dataStatus !== "已生效" ? `数据状态「${dataStatus}」，只认已生效（坏件单被撤销重录是常态，非已生效占 12.6%）` : reasonOf(signals, test, lp.warehouse, lp.location)),
    pnResolved: !sp.pnOverride,
    snSuspect: sp.snSuspect,
    selected: sp.selected ?? selectable,
  };
}

export function buildBatches(dossiers: Dossier[]): ImportBatch[] {
  // ——— 已应用批次：与前 26 条档案对齐 ———
  const appliedRows: CandidateRow[] = dossiers.slice(0, 26).map((d, i) =>
    makeRow({
      key: `r${i}`,
      headNo: d.sourceRef.headNo,
      lineSeq: d.sourceRef.lineSeq,
      inboundDate: d.h3InboundDate,
      prov: d.provenanceKind,
      pnIdx: CATALOG.findIndex((c) => c.pnStd === d.pnStd),
      locIdx: LOCATIONS.findIndex((l) => l.warehouse === d.h3Warehouse && l.location === d.h3Location),
      sn: d.snRaw ?? d.internalNo,
    }),
  );
  // 非候选 / 异常行，让预检报告有内容
  appliedRows.push(
    makeRow({ key: "x1", headNo: "RKD-20260819-0011", lineSeq: 2, inboundDate: "2026-08-19", prov: "warranty_teardown", pnIdx: 0, locIdx: 8, reasonOverride: "库位「硬盘可维修-1」判为可维修，三路信号均未命中 → 不是候选", selected: false }),
    makeRow({ key: "x2", headNo: "RKD-20260820-0004", lineSeq: 1, inboundDate: "2026-08-20", prov: "warranty_teardown", pnIdx: 1, locIdx: 0, dataStatus: "已取消", selected: false }),
    makeRow({ key: "x3", headNo: "RKD-20260821-0007", lineSeq: 3, inboundDate: "2026-08-21", prov: "other_inbound", pnIdx: 8, locIdx: 1, sn: "12345", snSuspect: true, reasonOverride: "仓库「门头沟废品仓」+ 测试结果「废品」；⚠ SN「12345」疑似占位值，候选池里出现 3 次，默认不勾", selected: false }),
    makeRow({ key: "x4", headNo: "RKD-20260822-0002", lineSeq: 1, inboundDate: "2026-08-22", prov: "other_inbound", pnIdx: 9, locIdx: 5, pnOverride: "散热器", brandOverride: "其他", priceOverride: 1725, reasonOverride: "库位「尸体卡」含「尸体」；⚠ PN 是中文品名「散热器」，价格库虽命中 ¥1,725 但不可信（同 PN 混着整卡与散热片）", selected: false }),
  );

  const applied: ImportBatch = {
    batchId: "b_0001",
    docType: "rkd_inbound",
    fileName: "入库单.xlsx",
    fileHash: "9f2e6c1a7b0d4e5f3a8c2b1d0e9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c3d2e1f",
    sizeKb: 29696,
    uploadedBy: "阿强",
    createdAt: iso(5, 9),
    appliedAt: iso(5, 9),
    status: "applied",
    report: {
      rowsTotal: 52119,
      headsTotal: 2938,
      candidates: 3096,
      candidateHeads: 364,
      noSn: 7,
      // 口径统一为「候选行」：候选池 3,096 件里唯一 SN 3,079，故重复 SN 行 17；
      // 明显占位值（12345×3 / 11111×2 / 22222×1）6 行（另 5 行长度<8 但疑似合法短 SN，进人工清单）
      dupSnRows: 17,
      suspectSnRows: 6,
      noPriceRef: 1560,
      excludedByStatus: [
        { status: "进行中", heads: 18 },
        { status: "草稿", heads: 13 },
        { status: "已取消", heads: 9 },
      ],
      needPhotoCount: 3096,
      needInspectionCount: 3096,
      abnormalQtyRows: [],
      pnUnresolved: ["散热器", "NVIDIA GeForce RTX 3090显卡", "02312RBV al15seb120n", "699‑2G506‑0200‑300（U+2011 非断字连字符）"],
      unknownEnums: [],
      maskedColumns: MASKED_COLUMNS_RKD,
      blankColumns: BLANK_COLUMNS,
      diff: { added: 3096, missing: 0, changed: 0 },
      candidatesByMonth: [
        { month: "2026-03", count: 383 },
        { month: "2026-04", count: 645 },
        { month: "2026-05", count: 452 },
        { month: "2026-06", count: 967 },
        { month: "2026-07", count: 475 },
        { month: "2026-08", count: 167 },
        { month: "2026-09", count: 7 },
      ],
      rowCountDeclared: 52119,
    },
    candidateRows: appliedRows,
    createdDossierIds: dossiers.slice(0, 26).map((d) => d.dossierId),
  };

  // ——— 待应用批次：新一期入库单 ———
  const pendingRows: CandidateRow[] = [
    makeRow({ key: "p0", headNo: "RKD-20260901-0003", lineSeq: 1, inboundDate: "2026-09-01", prov: "warranty_teardown", pnIdx: 0, locIdx: 0 }),
    makeRow({ key: "p1", headNo: "RKD-20260901-0003", lineSeq: 2, inboundDate: "2026-09-01", prov: "warranty_teardown", pnIdx: 1, locIdx: 0 }),
    makeRow({ key: "p2", headNo: "RKD-20260901-0003", lineSeq: 3, inboundDate: "2026-09-01", prov: "warranty_teardown", pnIdx: 2, locIdx: 0 }),
    makeRow({ key: "p3", headNo: "RKD-20260902-0006", lineSeq: 1, inboundDate: "2026-09-02", prov: "other_inbound", pnIdx: 8, locIdx: 6, testOverride: "坏品" }),
    makeRow({ key: "p4", headNo: "RKD-20260902-0006", lineSeq: 2, inboundDate: "2026-09-02", prov: "other_inbound", pnIdx: 10, locIdx: 1 }),
    makeRow({ key: "p5", headNo: "RKD-20260902-0006", lineSeq: 3, inboundDate: "2026-09-02", prov: "other_inbound", pnIdx: 9, locIdx: 1 }),
    makeRow({ key: "p6", headNo: "RKD-20260903-0001", lineSeq: 1, inboundDate: "2026-09-03", prov: "warranty_teardown", pnIdx: 3, locIdx: 0 }),
    makeRow({ key: "p7", headNo: "RKD-20260903-0001", lineSeq: 2, inboundDate: "2026-09-03", prov: "warranty_teardown", pnIdx: 4, locIdx: 0 }),
    makeRow({ key: "p8", headNo: "RKD-20260903-0002", lineSeq: 1, inboundDate: "2026-09-03", prov: "warranty_teardown", pnIdx: 11, locIdx: 4 }),
    makeRow({ key: "p9", headNo: "RKD-20260903-0002", lineSeq: 2, inboundDate: "2026-09-03", prov: "warranty_teardown", pnIdx: 12, locIdx: 3 }),
    makeRow({ key: "p10", headNo: "RKD-20260904-0001", lineSeq: 1, inboundDate: "2026-09-04", prov: "sales_return", pnIdx: 5, locIdx: 2 }),
    makeRow({ key: "p11", headNo: "RKD-20260904-0002", lineSeq: 1, inboundDate: "2026-09-04", prov: "warranty_teardown", pnIdx: 7, locIdx: 8, reasonOverride: "库位「硬盘可维修-1」判为可维修，三路信号均未命中 → 不是候选", selected: false }),
    makeRow({ key: "p12", headNo: "RKD-20260904-0003", lineSeq: 1, inboundDate: "2026-09-04", prov: "warranty_teardown", pnIdx: 6, locIdx: 0, dataStatus: "进行中", selected: false }),
  ];
  const pending: ImportBatch = {
    batchId: "b_0002",
    docType: "rkd_inbound",
    fileName: "入库单-20260904.xlsx",
    fileHash: "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b",
    sizeKb: 1180,
    uploadedBy: "阿强",
    createdAt: iso(1, 9),
    status: "pending",
    report: {
      rowsTotal: 1057,
      headsTotal: 61,
      candidates: 11,
      candidateHeads: 6,
      noSn: 0,
      dupSnRows: 0,
      suspectSnRows: 0,
      noPriceRef: 6,
      excludedByStatus: [{ status: "进行中", heads: 1 }],
      needPhotoCount: 11,
      needInspectionCount: 11,
      abnormalQtyRows: [],
      pnUnresolved: [],
      unknownEnums: [],
      maskedColumns: MASKED_COLUMNS_RKD,
      blankColumns: BLANK_COLUMNS,
      diff: { added: 11, missing: 0, changed: 2 },
      candidatesByMonth: [{ month: "2026-09", count: 11 }],
      rowCountDeclared: 1057,
    },
    candidateRows: pendingRows,
    createdDossierIds: [],
  };

  // ——— 销售订单价格库批次：只抽价格，不建档 ———
  const priceBook: ImportBatch = {
    batchId: PRICE_BOOK_BATCH,
    docType: "sales_order_pricebook",
    fileName: "销售订单.xlsx",
    fileHash: "7c1d9b3e0a4f6d2c8b5e1a7f3d9c0b6e2a8f4d1c7b3e9a5f0d6c2b8e4a1f7d3c",
    sizeKb: 742,
    uploadedBy: "阿强",
    createdAt: iso(6, 9),
    appliedAt: iso(6, 9),
    status: "applied",
    report: {
      rowsTotal: 815,
      headsTotal: 522,
      candidates: 0,
      candidateHeads: 0,
      noSn: 0,
      dupSnRows: 0,
      suspectSnRows: 0,
      noPriceRef: 0,
      excludedByStatus: [],
      needPhotoCount: 0,
      needInspectionCount: 0,
      abnormalQtyRows: [],
      pnUnresolved: [],
      unknownEnums: [],
      maskedColumns: MASKED_COLUMNS_XSDD,
      blankColumns: ["订单明细.图片/附件（0/815）", "订单明细.换购/维修已返数（恒 0）", "订单明细.换购销售（恒「否」）"],
      diff: { added: 317, missing: 0, changed: 0 },
      // 口径：rowsWithPrice = 进入价格库的有效单价行（PN 非空 ∧ 单价>0）756 行，其中不含税 704 / 含税 52。
      // 全部 815 明细行的口径另计：不含税 761 / 含税 54。
      priceBook: { pnWithPrice: 317, rowsWithPrice: 756, exTaxRows: 704, incTaxRows: 52, coverage: { hit: 1536, miss: 1560 } },
      rowCountDeclared: 815,
    },
    candidateRows: [],
    createdDossierIds: [],
  };

  return [pending, applied, priceBook];
}

// ---------- 收件箱 ----------
export function buildInbox(dossiers: Dossier[]): InboxItem[] {
  const matched = dossiers.filter((d) => d.attachments.some((a) => a.kind.startsWith("photo"))).slice(0, 5);
  const items: InboxItem[] = [];
  matched.forEach((d) => {
    for (let i = 1; i <= 3; i += 1) items.push({ inboxId: nextId("ib"), fileName: `${d.identityKey}__${String(i).padStart(2, "0")}.jpg`, zipName: "0902拍照.zip", parsedSn: d.identityKey, parsedSeq: i, parsedKind: i === 1 ? "photo_main" : "photo_detail", matchMethod: "filename", confidence: 1, status: "matched", matchedDossierId: d.dossierId });
  });
  items.push(
    { inboxId: nextId("ib"), fileName: "IMG_4821.jpg", zipName: "0902拍照.zip", parsedSn: null, parsedSeq: null, parsedKind: "photo_detail", matchMethod: null, confidence: 0, status: "pending", reason: "文件名不含 SN / 自贴码" },
    { inboxId: nextId("ib"), fileName: "IMG_4822.jpg", zipName: "0902拍照.zip", parsedSn: null, parsedSeq: null, parsedKind: "photo_detail", matchMethod: null, confidence: 0, status: "pending", reason: "文件名不含 SN / 自贴码" },
    { inboxId: nextId("ib"), fileName: "WFQ7XB2M__01.jpg", zipName: "0902拍照.zip", parsedSn: "WFQ7XB2M", parsedSeq: 1, parsedKind: "photo_main", matchMethod: "filename", confidence: 0.6, status: "pending", reason: "未命中档案；疑似 O/0 混淆" },
    { inboxId: nextId("ib"), fileName: "12345__02.jpg", zipName: "0902拍照.zip", parsedSn: "12345", parsedSeq: 2, parsedKind: "photo_detail", matchMethod: "filename", confidence: 0.3, status: "pending", reason: "占位 SN「12345」在候选池里出现 3 次，一对多，需人工指派" },
    { inboxId: nextId("ib"), fileName: `${matched[0]?.identityKey ?? "SN"}__02.jpg`, zipName: "0901拍照.zip", parsedSn: matched[0]?.identityKey ?? null, parsedSeq: 2, parsedKind: "photo_detail", matchMethod: "filename", confidence: 1, status: "duplicate", matchedDossierId: matched[0]?.dossierId, reason: "同内容文件已存在，只新建关联" },
  );
  return items;
}

export const DEFAULT_SETTINGS: BusinessSettings = {
  candidateRules: {
    testResults: ["坏品", "废品"],
    warehouses: ["门头沟坏品仓", "门头沟废品仓"],
    locationKeywords: ["不可维修", "尸体", "坏件", "报废"],
    requireDataStatus: "已生效",
  },
  discountRates: { functional: 0.4, faulty: 0.25, partsOnly: 0.15 },
  resaleConfirmRequired: false,
  kitReviewRequired: false,
  complianceRequired: false,
  completenessItems: ["part", "mainImage", "inspection", "copy"],
  defaultShippingPolicy: "包邮",
  shipFrom: "北京",
  llmEnabled: true,
  webEnrichEnabled: true,
  visionEnabled: false,
  longUnsoldDays: 7,
};

export function buildAudit(dossiers: Dossier[]): AuditLog[] {
  const logs: AuditLog[] = [];
  dossiers.forEach((d) => d.timeline.forEach((t) => logs.push({ at: t.at, actor: t.actor, action: t.kind, entity: d.dossierNo, detail: t.text })));
  logs.push({ at: iso(6, 9), actor: "阿强", action: "price_book_import", entity: PRICE_BOOK_BATCH, detail: "导入 销售订单.xlsx，建立价格库 317 个 PN；候选池命中 1,536 / 未命中 1,560" });
  logs.push({ at: iso(2, 3), actor: "系统", action: "price_ref_recompute", entity: "参考价", detail: "按当前价格库版本重算 16 个型号的参考价快照，全部成功" });
  logs.push({ at: iso(1, 9), actor: "阿强", action: "import_preview", entity: "b_0002", detail: "上传 入库单-20260904.xlsx，预检完成" });
  return logs.sort((a, b) => (a.at < b.at ? 1 : -1));
}
