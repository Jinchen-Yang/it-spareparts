/**
 * 原型样例数据：30 件左右服务器备件，SN 全部为假。
 * 生成是确定性的（固定种子），刷新页面数据不变；页面上的动作只改内存。
 */
import type {
  Attachment,
  AuditLog,
  BusinessSettings,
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
  PriceRefSnapshot,
  ProvenanceKind,
  User,
  CandidateRow,
  ConditionGrade,
} from "../domain/types.ts";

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

// ---------- 用户 ----------
export const USERS: User[] = [
  { userId: "u_admin", name: "管理员", role: "admin", title: "业务负责人 / 系统管理员", active: true, dataCost: true, dataCustomer: true },
  { userId: "u_aqiang", name: "阿强", role: "operator", title: "数据管理员", active: true, dataCost: true, dataCustomer: true },
  { userId: "u_laozhou", name: "老周", role: "operator", title: "仓库 / 质检", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_xiaolin", name: "小林", role: "operator", title: "拍照建档员", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_xiaozhao", name: "小赵", role: "operator", title: "销售", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_laowang", name: "老王", role: "operator", title: "销售", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_xiaochen", name: "小陈", role: "operator", title: "销售", active: true, dataCost: false, dataCustomer: false },
  { userId: "u_boss", name: "老板", role: "viewer", title: "管理层", active: true, dataCost: true, dataCustomer: true },
];

// ---------- 型号目录（模拟 it-spareparts dim_part） ----------
interface CatalogPart extends PartIdentity {
  refSale: number; // 2B 参考含税售价
  refCost: number; // 未税移动加权成本
  productName: string;
}
export const CATALOG: CatalogPart[] = [
  { partId: 10231, pnStd: "00WG690", description: "1.2TB 10K 12Gbps SAS 2.5\" HDD", brand: "Lenovo", categoryMajor: "硬盘", categoryMinor: "SAS 机械盘", specs: { capacity: "1.2TB", interface: "SAS 12Gb", rpm: "10K", form_factor: "2.5\"" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 1180, refCost: 640, productName: "联想 1.2T SAS 服务器硬盘" },
  { partId: 10402, pnStd: "P00922-B21", description: "HPE 32GB 2Rx4 PC4-2933Y-R Smart Memory", brand: "HPE", categoryMajor: "内存", categoryMinor: "DDR4 RDIMM", specs: { capacity: "32GB", type: "DDR4", speed: "2933MT/s", rank: "2Rx4" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 1450, refCost: 820, productName: "HPE 32G DDR4 2933 服务器内存" },
  { partId: 10515, pnStd: "SFP-10G-SR", description: "10GBASE-SR SFP+ 光模块 850nm 300m", brand: "Cisco", categoryMajor: "光模块", categoryMinor: "SFP+", specs: { rate: "10G", wavelength: "850nm", reach: "300m" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 260, refCost: 95, productName: "思科 万兆多模光模块" },
  { partId: 10620, pnStd: "05-50077-01", description: "MegaRAID 9460-16i 4GB RAID 卡", brand: "Broadcom", categoryMajor: "板卡", categoryMinor: "RAID 卡", specs: { ports: "16i", cache: "4GB", pcie: "PCIe 3.1 x8" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 3200, refCost: 1900, productName: "博通 9460-16i 阵列卡" },
  { partId: 10711, pnStd: "0F31GH", description: "Dell 750W 铂金 热插拔电源", brand: "Dell", categoryMajor: "电源", categoryMinor: "服务器电源", specs: { power: "750W", efficiency: "80Plus 铂金" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 680, refCost: 360, productName: "戴尔 R740 750W 电源" },
  { partId: 10802, pnStd: "MCX516A-CCAT", description: "ConnectX-5 100GbE 双口 QSFP28 网卡", brand: "NVIDIA/Mellanox", categoryMajor: "板卡", categoryMinor: "网卡", specs: { rate: "100GbE", ports: "2", pcie: "PCIe 3.0 x16" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 4800, refCost: 2900, productName: "迈络思 CX5 100G 双口网卡" },
  { partId: 10933, pnStd: "MTFDDAK960TDT", description: "Micron 5300 PRO 960GB SATA SSD", brand: "Micron", categoryMajor: "硬盘", categoryMinor: "SATA SSD", specs: { capacity: "960GB", interface: "SATA 6Gb", form_factor: "2.5\"" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 890, refCost: 520, productName: "美光 5300 PRO 960G 企业级 SSD" },
  { partId: 11044, pnStd: "CD8-R3.84", description: "KIOXIA CD6-R 3.84TB NVMe U.2 SSD", brand: "KIOXIA", categoryMajor: "硬盘", categoryMinor: "NVMe SSD", specs: { capacity: "3.84TB", interface: "PCIe 4.0 NVMe", form_factor: "U.2" }, resolveReason: "trgm", asOf: "2026-09-02", refSale: 3600, refCost: 2300, productName: "铠侠 CD6 3.84T U.2 NVMe" },
  { partId: 11150, pnStd: "SR3AX", description: "Intel Xeon Gold 6248R 24C 3.0GHz", brand: "Intel", categoryMajor: "CPU", categoryMinor: "至强可扩展", specs: { cores: "24", base: "3.0GHz", tdp: "205W" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 5200, refCost: 3100, productName: "英特尔 6248R 处理器" },
  { partId: 11266, pnStd: "02311XAG", description: "Huawei 2288H V5 风扇模组", brand: "Huawei", categoryMajor: "整机配件", categoryMinor: "风扇", specs: { model: "2288H V5" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 320, refCost: 150, productName: "华为 2288H V5 风扇" },
  { partId: 11377, pnStd: "HMA84GR7CJR4N-WM", description: "SK hynix 32GB DDR4-2933 RDIMM", brand: "SK hynix", categoryMajor: "内存", categoryMinor: "DDR4 RDIMM", specs: { capacity: "32GB", type: "DDR4", speed: "2933MT/s" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 1100, refCost: 700, productName: "海力士 32G DDR4 2933" },
  { partId: 11488, pnStd: "QSFP-40G-SR4", description: "40GBASE-SR4 QSFP+ 光模块", brand: "H3C", categoryMajor: "光模块", categoryMinor: "QSFP+", specs: { rate: "40G", wavelength: "850nm" }, resolveReason: "exact", asOf: "2026-09-02", refSale: 520, refCost: 210, productName: "华三 40G 光模块" },
];

const PROJECTS = ["某银行北京数据中心维保", "某保险华东灾备中心维保", "某运营商省公司 IDC 维保", "某券商机房整体维保", "某政务云平台维保"];
const LOCATIONS = ["坏品区 A-01", "坏品区 A-03", "坏品区 B-02", "坏品区 B-05", "退换货暂存 C-01"];
const FAULTS: Record<string, string[]> = {
  硬盘: ["通电不识别", "SMART 报警，重映射扇区增多", "偶发掉线", "外观正常，客户换新退回", ""],
  内存: ["ECC 纠错计数偏高", "单条压测报错", "客户升级换下，功能正常", ""],
  光模块: ["收光功率偏低", "DDM 读数异常", "更换后退回，功能正常", ""],
  板卡: ["缓存电池报警", "PCIe 训练失败", "客户升级换下，功能正常", ""],
  电源: ["风扇异响", "PSU 状态灯黄", "换新退回，功能正常"],
  CPU: ["客户升级换下，功能正常", "针脚轻微弯曲已复位"],
  整机配件: ["转速报警", "换新退回，功能正常"],
};
const SWATCHES = ["#5B7DB1", "#7C8C6E", "#A67B5B", "#6E7C8C", "#8C6E7C", "#4F6D8F", "#6B8E7A", "#9A7B6B"];

function fakeSn(brand: string): string {
  const alpha = "ABCDEFGHJKLMNPQRSTUVWXYZ";
  const digits = "0123456789";
  const prefix: Record<string, string> = { Lenovo: "S4", HPE: "CN", Cisco: "FNS", Broadcom: "SP", Dell: "CN0", "NVIDIA/Mellanox": "MT", Micron: "MSA", KIOXIA: "X1", Intel: "U3", Huawei: "0212", "SK hynix": "HY", H3C: "210231" };
  let s = prefix[brand] ?? "SN";
  for (let i = 0; i < 9; i += 1) s += rnd() < 0.5 ? alpha[Math.floor(rnd() * alpha.length)] : digits[Math.floor(rnd() * 10)];
  return s;
}

function makeAttachment(kind: Attachment["kind"], name: string, by: string, daysAgo: number): Attachment {
  return { fileId: nextId("f"), kind, fileName: name, swatch: pick(SWATCHES), sizeKb: between(180, 2400), uploadedBy: by, uploadedAt: iso(daysAgo, between(9, 17)) };
}

function makePriceRef(p: CatalogPart, daysAgo: number): PriceRefSnapshot {
  const salesLines = Array.from({ length: between(3, 8) }, (_, i) => {
    const inc = Math.round(p.refSale * (0.85 + rnd() * 0.3));
    return { orderDate: dateOnly(between(5, 170) + i * 3), qty: between(1, 6), priceInc: inc, priceEx: Math.round(inc / 1.13), customerOrSupplier: "客户 " + pick(["A", "B", "C", "D"]) };
  }).sort((a, b) => (a.orderDate < b.orderDate ? 1 : -1));
  const purchaseLines = Array.from({ length: between(2, 6) }, (_, i) => {
    const ex = Math.round(p.refCost * (0.9 + rnd() * 0.25));
    return { orderDate: dateOnly(between(10, 200) + i * 5), qty: between(2, 20), priceInc: Math.round(ex * 1.13), priceEx: ex, sourceType: pick(["销售订单", "维保需求", "指定采购"]), customerOrSupplier: "供应商 " + pick(["甲", "乙", "丙"]) };
  }).sort((a, b) => (a.orderDate < b.orderDate ? 1 : -1));
  const restricted = false;
  const inPool = rnd() > 0.3;
  return {
    refId: nextId("ref"),
    partId: p.partId,
    fetchedAt: iso(daysAgo, 2),
    dataFreshnessSales: salesLines[0]?.orderDate ?? null,
    dataFreshnessPurchase: purchaseLines[0]?.orderDate ?? null,
    metrics: [
      { metric: "ref_sale_price", label: "参考售价（30 天名次加权）", value: Math.round(p.refSale * (0.95 + rnd() * 0.1)), basis: "inc_tax", windowDays: 30, sampleCount: between(1, 5), scope: "仅营收单", visibility: "value", endpoint: "GET /api/parts/overview" },
      { metric: "avg_sale_price", label: "全期均售价", value: Math.round(p.refSale * (0.9 + rnd() * 0.2)), basis: "inc_tax", sampleCount: between(8, 60), scope: "含非营收单", visibility: "value", endpoint: "GET /api/parts/overview" },
      { metric: "avg_cost_moving", label: "移动加权成本", value: restricted ? null : p.refCost, basis: "ex_tax", scope: "recompute 时间不可知", visibility: restricted ? "restricted" : "value", endpoint: "GET /api/parts/overview" },
      { metric: "derived_last_purchase_price", label: "最近一笔采购价", value: purchaseLines[0]?.priceInc ?? null, basis: "inc_tax", scope: "COST_PURCHASE_TYPES", visibility: purchaseLines.length ? "value" : "missing", endpoint: "GET /api/parts/purchases" },
      { metric: "pool_sales_weighted_avg", label: "池窗口加权售价（90d）", value: inPool ? Math.round(p.refSale * 0.88 / 1.13) : null, basis: "ex_tax", windowDays: 90, visibility: inPool ? "value" : "not_in_pool", endpoint: "POST /api/parts/pool-references" },
      { metric: "sales_floor_ex_tax", label: "池内销售底价（人工约束）", value: null, basis: "ex_tax", visibility: "unset", endpoint: "POST /api/parts/pool-references" },
    ],
    salesLines,
    purchaseLines,
  };
}

function makeInspection(cat: string, grade: ConditionGrade, fault: string, by: string, daysAgo: number, reportId?: string): InspectionRecord {
  const defects = fault && !fault.includes("功能正常") && !fault.includes("换新退回") ? [{ code: "FUNC", desc: fault }] : [];
  if (rnd() < 0.4) defects.push({ code: "COSM", desc: pick(["外壳轻微划痕", "标签有磨损", "金手指轻微氧化", "螺丝孔位有使用痕迹"]) });
  return {
    conclusion: defects.length ? `${cat}功能${fault ? "异常：" + fault : "正常"}，作${grade}出售` : `${cat}功能正常，外观${grade}`,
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
  const fault = d.h3FaultDesc || "无";
  const title = `${grade} ${p.brand} ${p.pnStd} ${specText}`.slice(0, 30);
  const description = [
    `【主体信息】${p.productName}，原厂 PN ${p.pnStd}，${p.description}。`,
    `【成色定义】${grade}，${d.inspection?.defects.length ? "有以下已知瑕疵：" + d.inspection.defects.map((x) => x.desc).join("、") : "无明显瑕疵"}。`,
    `【版本配置】${Object.entries(p.specs).map(([k, v]) => `${k}: ${v}`).join("，")}。`,
    `【来源渠道】公司自有退回件，来源单据编号 ${d.sourceRef.headNo}，入库日期 ${d.h3InboundDate}。`,
    `【配件清单】仅主体，不含托架 / 线缆。`,
    `【关键参数】${specText}。`,
    `【已知异常】${fault}。`,
    `【交付方式】一件一链接，实物拍摄，${grade === "故障件" ? "按故障件出售，不保证功能" : "发货前复测通电"}，顺丰 / 京东发货。`,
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
      { url: `https://www.${p.brand.toLowerCase().replace(/[^a-z]/g, "")}.com/spec/${p.pnStd}`, usedFor: "spec", excerpt: `${p.description} 官方规格` },
      { url: "https://www.goofish.com/search?q=" + encodeURIComponent(p.pnStd), usedFor: "wording", excerpt: "同款在售常用描述：企业级、拆机、通电正常" },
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
type Plan = { status: DossierStatus; identity: "sn" | "self_code" | "internal"; prov: ProvenanceKind; claimants?: string[]; sold?: boolean; split?: number; kitExpired?: boolean };
const PLAN: Plan[] = [
  { status: "enrich", identity: "sn", prov: "site_return_bad" },
  { status: "enrich", identity: "sn", prov: "site_return_problem" },
  { status: "enrich", identity: "internal", prov: "site_return_bad", split: 4 },
  { status: "enrich", identity: "self_code", prov: "exchange_return" },
  { status: "enrich", identity: "sn", prov: "sales_return" },
  { status: "enrich", identity: "sn", prov: "site_return_bad", kitExpired: true },
  { status: "enrich", identity: "internal", prov: "site_return_bad", split: 4 },
  { status: "ready", identity: "sn", prov: "site_return_bad" },
  { status: "ready", identity: "sn", prov: "site_return_problem" },
  { status: "ready", identity: "sn", prov: "exchange_return" },
  { status: "ready", identity: "self_code", prov: "site_return_bad" },
  { status: "ready", identity: "sn", prov: "site_return_bad" },
  { status: "ready", identity: "sn", prov: "sales_return" },
  { status: "ready", identity: "sn", prov: "site_return_bad" },
  { status: "ready", identity: "internal", prov: "site_return_bad", split: 4 },
  { status: "claimed", identity: "sn", prov: "site_return_bad", claimants: ["u_xiaozhao"] },
  { status: "claimed", identity: "sn", prov: "site_return_problem", claimants: ["u_xiaozhao", "u_laowang"] },
  { status: "claimed", identity: "sn", prov: "site_return_bad", claimants: ["u_laowang"] },
  { status: "claimed", identity: "sn", prov: "exchange_return", claimants: ["u_xiaochen"] },
  { status: "claimed", identity: "sn", prov: "site_return_bad", claimants: ["u_xiaozhao", "u_xiaochen"] },
  { status: "claimed", identity: "self_code", prov: "site_return_bad", claimants: ["u_laowang"] },
  { status: "sold", identity: "sn", prov: "site_return_bad", claimants: ["u_xiaozhao"], sold: true },
  { status: "sold", identity: "sn", prov: "site_return_problem", claimants: ["u_laowang", "u_xiaozhao"], sold: true },
  { status: "sold", identity: "sn", prov: "sales_return", claimants: ["u_xiaochen"], sold: true },
  { status: "sold", identity: "sn", prov: "site_return_bad", claimants: ["u_xiaozhao"], sold: true },
  { status: "sold", identity: "sn", prov: "site_return_bad", claimants: [], sold: true },
  { status: "closed", identity: "sn", prov: "site_return_bad" },
  { status: "void", identity: "sn", prov: "site_return_bad" },
  { status: "enrich", identity: "sn", prov: "site_return_bad" },
  { status: "ready", identity: "sn", prov: "site_return_bad" },
];

export function buildDossiers(): Dossier[] {
  const dossiers: Dossier[] = [];
  let seq = 0;
  let headSeq = 30;
  const userName = (id: string) => USERS.find((u) => u.userId === id)!.name;
  for (const plan of PLAN) {
    const p = CATALOG[seq % CATALOG.length];
    const createdDaysAgo = between(3, 40);
    seq += 1;
    headSeq += 1;
    const headNo = `RKD-202608${String(between(10, 28)).padStart(2, "0")}-${String(headSeq).padStart(4, "0")}`;
    const sn = plan.identity === "sn" ? fakeSn(p.brand) : undefined;
    const selfCode = plan.identity !== "internal" ? `ZT-2026-08${String(between(10, 28)).padStart(2, "0")}-${String(between(1, 99)).padStart(2, "0")}` : undefined;
    const internalNo = `U-202608-${String(seq).padStart(4, "0")}`;
    const fault = pick(FAULTS[p.categoryMajor] ?? [""]);
    const dossierNo = `EC-2026${String(8 + (seq > 20 ? 1 : 0)).padStart(2, "0")}${String(between(1, 28)).padStart(2, "0")}-${String(seq).padStart(4, "0")}`;
    const testResult = plan.prov === "site_return_problem" || plan.prov === "exchange_return" || plan.prov === "sales_return" ? "成品" : pick(["坏品", "坏品", "废品"]);
    const d: Dossier = {
      dossierId: nextId("d"),
      dossierNo,
      identityKind: plan.identity,
      identityKey: plan.identity === "sn" ? sn! : plan.identity === "self_code" ? selfCode! : internalNo,
      snRaw: sn,
      selfCode,
      internalNo,
      generation: 1,
      pnRaw: rnd() < 0.2 ? p.pnStd.toLowerCase() : p.pnStd,
      pnStd: p.pnStd,
      part: rnd() < 0.9 || plan.status !== "enrich" ? { ...p } : undefined,
      provenanceKind: plan.prov,
      sourceRef: { docType: "rkd_inbound", headNo, lineSeq: between(1, 9), batchId: "b_0001" },
      sourceQtySplitIndex: plan.split ? (seq % plan.split) + 1 : 1,
      sourceQtyTotal: plan.split ?? 1,
      projectNameSnapshot: pick(PROJECTS),
      wbddNo: `WBDD-2026${String(between(1, 8)).padStart(2, "0")}-${String(between(100, 999))}`,
      ownershipStatus: plan.prov === "exchange_return" ? "unknown" : "company",
      h3TestResult: testResult,
      h3FaultDesc: fault,
      h3Location: pick(LOCATIONS),
      h3InboundDate: dateOnly(createdDaysAgo + 2),
      h3PurchaseUnitPrice: Math.round(p.refCost * 1.13),
      h3SalesUnitPrice: rnd() < 0.7 ? p.refSale : undefined,
      status: plan.status,
      attachments: [],
      copies: [],
      kits: [],
      claims: [],
      timeline: [],
      createdAt: iso(createdDaysAgo, 11),
      updatedAt: iso(Math.max(0, createdDaysAgo - 2), 11),
    };
    d.timeline.push({ at: d.createdAt, actor: "阿强", kind: "created", text: `导入批次应用，建档（来源 ${headNo} 第 ${d.sourceRef.lineSeq} 行${plan.split ? `，数量 ${plan.split} 拆第 ${d.sourceQtySplitIndex} 件` : ""}）` });
    if (d.part) d.timeline.push({ at: iso(createdDaysAgo, 11), actor: "系统", kind: "part_resolved", text: `型号解析到 ${p.pnStd}（${p.resolveReason === "exact" ? "精确匹配" : "近似匹配"}）` });

    const hasInspection = plan.status !== "enrich" || rnd() < 0.5;
    const hasPhotos = plan.status !== "enrich" || rnd() < 0.5;
    if (hasInspection) {
      const rep = makeAttachment("report_pdf", `${d.identityKey}__report.pdf`, "老周", createdDaysAgo - 1);
      d.attachments.push(rep);
      const grade: ConditionGrade = testResult === "废品" ? "故障件" : testResult === "坏品" ? pick(["故障件", "功能件"]) : pick(["95新", "9成新", "8成新", "功能件"]);
      d.inspection = makeInspection(p.categoryMajor, grade, fault, "老周", createdDaysAgo - 1, rep.fileId);
      d.timeline.push({ at: d.inspection.recordedAt, actor: "老周", kind: "inspection", text: `上传检测报告，成色 ${grade}` });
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
      const price = Math.round((p.refSale * (d.inspection?.conditionGrade === "故障件" ? 0.25 : 0.55)) / 10) * 10 + 8;
      const deal: Deal = {
        dealId: nextId("dl"),
        dealNo: `SS-2026${String(8 + 1).padStart(2, "0")}${String(between(1, 3)).padStart(2, "0")}-${String(seq).padStart(4, "0")}`,
        dossierId: d.dossierId,
        soldByUserId: seller,
        soldByName: userName(seller),
        soldPrice: price,
        soldAt: dateOnly(between(0, 6)),
        buyerNote: pick(["杭州买家，做机房备件", "深圳买家，自用", "闲鱼用户 f***3，同城自提", "北京买家，二次询价后成交"]),
        channel: "xianyu",
        channelAccountText: pick(["小赵的闲鱼", "老王闲鱼号", undefined]) as string | undefined,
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
      d.timeline.push({ at: iso(createdDaysAgo - 1, 10), actor: "阿强", kind: "void", text: "作废：与 EC-20260812-0003 重复建档" });
    }
    d.timeline.sort((a, b) => (a.at < b.at ? -1 : 1));
    dossiers.push(d);
  }
  return dossiers;
}

// ---------- 导入批次 ----------
export function buildBatches(dossiers: Dossier[]): ImportBatch[] {
  const rows: CandidateRow[] = dossiers.slice(0, 22).map((d, i) => ({
    key: `r${i}`,
    headNo: d.sourceRef.headNo,
    lineSeq: d.sourceRef.lineSeq,
    inboundDate: d.h3InboundDate,
    inboundCategory: d.provenanceKind === "sales_return" ? "销售退货" : d.provenanceKind === "exchange_return" ? "换购或维修入库" : pick(["维保拆旧返件", "旧库退返"]),
    dataStatus: "已生效",
    testResult: d.h3TestResult,
    faultDesc: d.h3FaultDesc,
    pn: d.pnRaw,
    selfCode: d.selfCode ?? "",
    sn: d.snRaw ?? "",
    qty: d.sourceQtyTotal,
    location: d.h3Location,
    projectName: d.projectNameSnapshot ?? "",
    provenanceKind: d.provenanceKind,
    candidateReason: d.provenanceKind === "site_return_bad" ? "返件类 + 测试结果=坏品" : d.provenanceKind === "site_return_problem" ? "返件类 + 成品 + 故障现象非空" : d.provenanceKind === "exchange_return" ? "入库类别=换购或维修入库（候选映射）" : "入库类别=销售退货（候选映射）",
    pnResolved: !!d.part,
    selected: true,
  }));
  // 追加几行非候选 / 异常行，让预检报告有内容
  rows.push(
    { key: "x1", headNo: "RKD-20260826-0061", lineSeq: 2, inboundDate: "2026-08-26", inboundCategory: "采购入库", dataStatus: "已生效", testResult: "坏品", faultDesc: "到货即坏", pn: "P00922-B21", selfCode: "", sn: "CN9K2M4X7Q1", qty: 1, location: "坏品区 A-02", projectName: "", provenanceKind: "purchase_inbound_bad", candidateReason: "采购入库坏品（默认不勾）", pnResolved: true, selected: false },
    { key: "x2", headNo: "RKD-20260827-0064", lineSeq: 1, inboundDate: "2026-08-27", inboundCategory: "维保拆旧返件", dataStatus: "草稿", testResult: "坏品", faultDesc: "", pn: "00WG690", selfCode: "", sn: "S4A1B2C3D4E", qty: 1, location: "坏品区 A-01", projectName: "某银行北京数据中心维保", provenanceKind: "site_return_bad", candidateReason: "数据状态=草稿，只认已生效", pnResolved: true, selected: false },
    { key: "x3", headNo: "RKD-20260827-0064", lineSeq: 3, inboundDate: "2026-08-27", inboundCategory: "维保拆旧返件", dataStatus: "已生效", testResult: "坏品", faultDesc: "不识别", pn: "一批线缆", selfCode: "", sn: "", qty: 12, location: "坏品区 B-05", projectName: "某券商机房整体维保", provenanceKind: "site_return_bad", candidateReason: "PN 解析不到主数据；无 SN；数量 12", pnResolved: false, selected: false },
    { key: "x4", headNo: "RKD-20260828-0066", lineSeq: 1, inboundDate: "2026-08-28", inboundCategory: "盘盈入库", dataStatus: "已生效", testResult: "成品", faultDesc: "", pn: "SFP-10G-SR", selfCode: "ZT-2026-0828-04", sn: "FNS2K9Q3", qty: 1, location: "退换货暂存 C-01", projectName: "", provenanceKind: null, candidateReason: "入库类别「盘盈入库」不在已验证枚举内", pnResolved: true, selected: false },
  );
  const applied: ImportBatch = {
    batchId: "b_0001",
    docType: "rkd_inbound",
    fileName: "入库单-列表导出-20260829.xlsx",
    fileHash: "9f2e6c1a7b0d4e5f3a8c2b1d0e9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c3d2e1f",
    sizeKb: 48210,
    uploadedBy: "阿强",
    createdAt: iso(5, 9),
    appliedAt: iso(5, 9),
    status: "applied",
    report: {
      rowsTotal: 1284,
      headsTotal: 173,
      candidates: 22,
      noSn: 3,
      splitRows: [{ headNo: dossiers[2].sourceRef.headNo, lineSeq: dossiers[2].sourceRef.lineSeq, pn: dossiers[2].pnStd, qty: 4 }, { headNo: dossiers[6].sourceRef.headNo, lineSeq: dossiers[6].sourceRef.lineSeq, pn: dossiers[6].pnStd, qty: 4 }],
      pnUnresolved: ["一批线缆", "CD8-R3.84(近似→CD6-R 3.84TB)"],
      unknownEnums: [{ column: "入库类别", value: "盘盈入库", count: 1 }],
      maskedColumns: ["创建人", "拥有者", "所属部门", "本仓测试人员", "仓库收货人员", "维保需求人", "项目经理", "客户名称", "供应商", "收款账户", "快递单号", "图片/附件", "测试报告"],
      diff: { added: 26, missing: 0, changed: 0 },
      rowCountDeclared: 1284,
    },
    candidateRows: rows,
    createdDossierIds: dossiers.slice(0, 22).map((d) => d.dossierId),
  };
  const pending: ImportBatch = {
    batchId: "b_0002",
    docType: "rkd_inbound",
    fileName: "入库单-列表导出-20260902.xlsx",
    fileHash: "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b",
    sizeKb: 51930,
    uploadedBy: "阿强",
    createdAt: iso(1, 9),
    status: "pending",
    report: {
      rowsTotal: 1352,
      headsTotal: 181,
      candidates: 9,
      noSn: 2,
      splitRows: [{ headNo: "RKD-20260901-0071", lineSeq: 2, pn: "HMA84GR7CJR4N-WM", qty: 6 }],
      pnUnresolved: ["一批线缆"],
      unknownEnums: [{ column: "入库类别", value: "盘盈入库", count: 1 }],
      maskedColumns: ["创建人", "拥有者", "所属部门", "本仓测试人员", "仓库收货人员", "维保需求人", "项目经理", "客户名称", "供应商", "收款账户", "快递单号", "图片/附件", "测试报告"],
      diff: { added: 9, missing: 2, changed: 1 },
      rowCountDeclared: 1350,
    },
    candidateRows: [
      ...dossiers.slice(22, 28).map((d, i) => ({ ...rows[0], key: `p${i}`, headNo: `RKD-20260901-00${70 + i}`, lineSeq: i + 1, inboundDate: "2026-09-01", inboundCategory: "维保拆旧返件", testResult: d.h3TestResult, faultDesc: d.h3FaultDesc, pn: d.pnStd, selfCode: d.selfCode ?? "", sn: d.snRaw ?? "", qty: 1, location: d.h3Location, projectName: d.projectNameSnapshot ?? "", provenanceKind: d.provenanceKind, candidateReason: "返件类 + 测试结果=坏品", pnResolved: true, selected: true })),
      { key: "p6", headNo: "RKD-20260901-0071", lineSeq: 2, inboundDate: "2026-09-01", inboundCategory: "旧库退返", dataStatus: "已生效", testResult: "坏品", faultDesc: "压测报错", pn: "HMA84GR7CJR4N-WM", selfCode: "", sn: "", qty: 6, location: "坏品区 B-02", projectName: "某政务云平台维保", provenanceKind: "site_return_bad", candidateReason: "返件类 + 坏品；无 SN，数量 6 → 拆 6 条弱身份档案", pnResolved: true, selected: true },
      { key: "p7", headNo: "RKD-20260902-0074", lineSeq: 1, inboundDate: "2026-09-02", inboundCategory: "销售退货", dataStatus: "已生效", testResult: "成品", faultDesc: "客户退货，未拆封", pn: "MTFDDAK960TDT", selfCode: "ZT-2026-0902-01", sn: "MSA2K7Q1P3X", qty: 1, location: "退换货暂存 C-01", projectName: "", provenanceKind: "sales_return", candidateReason: "入库类别=销售退货（候选映射）", pnResolved: true, selected: true },
      { key: "p8", headNo: "RKD-20260902-0075", lineSeq: 1, inboundDate: "2026-09-02", inboundCategory: "采购入库", dataStatus: "已生效", testResult: "坏品", faultDesc: "到货即坏", pn: "0F31GH", selfCode: "", sn: "CN0F31GH7Q2", qty: 1, location: "坏品区 A-02", projectName: "", provenanceKind: "purchase_inbound_bad", candidateReason: "采购入库坏品（默认不勾，应退供应商）", pnResolved: true, selected: false },
      { key: "p9", headNo: "RKD-20260902-0076", lineSeq: 1, inboundDate: "2026-09-02", inboundCategory: "维保拆旧返件", dataStatus: "已生效", testResult: "废品", faultDesc: "不识别", pn: "一批线缆", selfCode: "", sn: "", qty: 3, location: "坏品区 B-05", projectName: "某券商机房整体维保", provenanceKind: "site_return_bad", candidateReason: "PN 解析不到主数据；无 SN", pnResolved: false, selected: false },
    ],
    createdDossierIds: [],
  };
  return [pending, applied];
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
    { inboxId: nextId("ib"), fileName: "S4O1B2C3D4E__01.jpg", zipName: "0902拍照.zip", parsedSn: "S4O1B2C3D4E", parsedSeq: 1, parsedKind: "photo_main", matchMethod: "filename", confidence: 0.6, status: "pending", reason: "未命中档案；疑似 O/0 混淆（S40...）" },
    { inboxId: nextId("ib"), fileName: "ZT-2026-0815-07__02.jpg", zipName: "0902拍照.zip", parsedSn: "ZT-2026-0815-07", parsedSeq: 2, parsedKind: "photo_detail", matchMethod: "filename", confidence: 0.5, status: "pending", reason: "自贴码命中 2 条档案（一对多）" },
    { inboxId: nextId("ib"), fileName: `${matched[0]?.identityKey ?? "SN"}__02.jpg`, zipName: "0901拍照.zip", parsedSn: matched[0]?.identityKey ?? null, parsedSeq: 2, parsedKind: "photo_detail", matchMethod: "filename", confidence: 1, status: "duplicate", matchedDossierId: matched[0]?.dossierId, reason: "同内容文件已存在，只新建关联" },
  );
  return items;
}

export const DEFAULT_SETTINGS: BusinessSettings = {
  provenanceWhitelist: ["site_return_bad", "site_return_problem", "exchange_return", "sales_return"],
  resaleConfirmRequired: false,
  kitReviewRequired: false,
  complianceRequired: false,
  completenessItems: ["part", "mainImage", "inspection", "copy"],
  defaultShippingPolicy: "包邮",
  shipFrom: "北京",
  priceRefreshTime: "02:30",
  llmEnabled: true,
  webEnrichEnabled: true,
  visionEnabled: false,
  longUnsoldDays: 7,
};

export function buildAudit(dossiers: Dossier[]): AuditLog[] {
  const logs: AuditLog[] = [];
  dossiers.forEach((d) => d.timeline.forEach((t) => logs.push({ at: t.at, actor: t.actor, action: t.kind, entity: d.dossierNo, detail: t.text })));
  logs.push({ at: iso(2, 3), actor: "系统", action: "price_refresh", entity: "参考价", detail: "夜间刷新 12 个型号的参考价快照，全部成功" });
  logs.push({ at: iso(1, 9), actor: "阿强", action: "import_preview", entity: "b_0002", detail: "上传 入库单-列表导出-20260902.xlsx，预检完成" });
  return logs.sort((a, b) => (a.at < b.at ? 1 : -1));
}
