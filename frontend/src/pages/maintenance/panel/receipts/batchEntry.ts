import { type ReceiptReturnType, type ReturnReceiptDemandCandidate } from "../../../../api/maintenanceOperations";

/**
 * 与后端 register_receipt/_validate_serial_numbers 的硬约束对齐（只读镜像，改后端时同步）：
 * PN ≤128、SN ≤128/个、单条 SN ≤1000、qty 正整数 <10^11、idempotency_key ≤128
 * （本组件 key = "br-" + 36 位批次 UUID + "-" + 行序号，最长 ~44 字符，天然在上限内）
 */
export const PN_MAX = 128;
export const SN_MAX = 128;
export const SERIALS_MAX = 1000;
const QTY_MAX = 10 ** 11 - 1;

/** 无 SN 数量行的显式前缀：禁止凭“全数字”猜数量——纯数字/前导零一律是 SN 候选 */
export const QTY_PREFIX = "qty:";

export function uuid(): string {
  return globalThis.crypto?.randomUUID?.()
    ?? `f-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}`;
}

/** 行冻结 payload：首次提交时快照，重试原样复用；成功行的身份永不重算、永不复用到新内容 */
interface LineFingerprint {
  wbddNo: string | null;
  sourceOrderId: string | null;
  returnType: ReceiptReturnType;
  pn: string;
  serials: string[];
  qty: number;
}

export function fingerprintOf(line: BatchLine, demand: ReturnReceiptDemandCandidate | undefined, returnType: ReceiptReturnType): LineFingerprint {
  return {
    wbddNo: demand?.order_no ?? null,
    sourceOrderId: demand?.source_order_id ?? null,
    returnType,
    pn: line.pn,
    serials: line.serials,
    qty: line.serials.length || line.qty || 0,
  };
}

/** 批量行（解析后的中间形态） */
export interface BatchLine {
  key: string;
  pn: string;
  serials: string[];
  /** 仅无 SN 行可显式数量；有 SN 行数量恒等于 SN 数 */
  qty: number | null;
  error: string | null;
}

/** 提交结果行。unknown=响应丢失（服务器可能已登记）：重试必须复用原 key 走幂等重放 */
export interface ResultRow {
  /**
   * 行稳定身份 = 服务端幂等键：批次 UUID + 行序号（同批两行内容完全相同也各自独立，
   * 不含业务原文）。只在首次提交时生成一次，重试直接从本字段复用，绝不重算。
   */
  idempotencyKey: string;
  fingerprint: LineFingerprint;
  pn: string;
  qty: number;
  status: "pending" | "ok" | "replayed" | "failed" | "unknown" | "skipped";
  /**
   * 本行历史上是否曾落为「结果未知」（响应丢失，服务器可能已登记）。一旦为 true，
   * 除非 API 成功或幂等重放核实，任何后续错误都不得把行降级为 failed——重试被 4xx 拒
   * （登录过期 401/权限变化 403 等）只证明“本次重试被拒”，不能证明首次没登记成功。
   * 随行存进 results 跨重试轮次存活；重试置 pending 时靠对象展开自动携带。
   */
  wasUnknown: boolean;
  detail: string;
}

/**
 * 解析批量粘贴文本。每行格式（分隔符支持逗号/制表符/多个空白混用）：
 *   PN,SN1,SN2,SN3        —— SN 行，数量 = SN 个数
 *   PN,qty:数量           —— 无 SN 数量行（必须带 qty: 前缀）
 *   PN                    —— 报错：缺数量或 SN
 *
 * 铁律：禁止凭“全数字”猜数量。纯数字/前导零（如 007、1001）一律按 SN 候选保留字符串；
 * 无 SN 数量必须显式写 qty: 前缀。空行忽略；# 开头视为注释行；SN 行内/跨行去重报错；
 * 首列空 = PN 空（报错，不移位）；SN 中间空列报错（尾随空列容忍，Excel 复制常见）。
 *
 * 拆分必须保留真实列边界：对原 rowText 按 \t/, 逐个单分隔符拆分再逐 cell trim——绝不能
 * 先 trim 整行（会吃掉 Excel 首列空 PN 的前导 tab，把 SN 移位当 PN），也不能用 /[\t,]+/
 * 折叠连续分隔符（会把 PN-A,,SN-B 的空中间列藏起来）。空格不是分隔符（只在 cell 内部
 * 被 trim），与旧行为一致。
 */
export function parseBatchText(text: string): BatchLine[] {
  const lines: BatchLine[] = [];
  const seen = new Map<string, number>(); // sn -> 行号（跨行查重）
  const rows = text.split(/\r?\n/);
  rows.forEach((rowText, index) => {
    const trimmed = rowText.trim();
    if (!trimmed || trimmed.startsWith("#")) return;
    // 对原 rowText 按 \t/, 逐个分隔（连续分隔符不折叠），再逐 cell trim：
    // 前导 tab 留出空 PN 位、连续分隔符留出空中间列位，二者都必须报错而非被吞掉
    const cells = rowText
      .split(/[\t,]/)
      .map((cell) => cell.trim());
    // 只去尾部空列（Excel 复制常带尾逗号）；首列保留原位——空 PN 必须报错，不能移位成 SN 当 PN
    while (cells.length && cells[cells.length - 1] === "") cells.pop();
    if (!cells.length) return;
    const pn = cells[0];
    const rest = cells.slice(1);
    let error: string | null = null;
    let serials: string[] = [];
    let qty: number | null = null;

    if (!pn) {
      error = "PN 不能为空（首列为空）";
    } else if (rest.length === 0) {
      error = `缺少数量或 SN（写 ${QTY_PREFIX}数量 表示无 SN 数量）`;
    } else if (rest[0].toLowerCase().startsWith(QTY_PREFIX)) {
      const valueText = rest[0].slice(QTY_PREFIX.length).trim();
      const value = /^\d+$/.test(valueText) ? Number(valueText) : NaN;
      if (valueText === "" || !(value > 0) || !Number.isInteger(value) || value > QTY_MAX) {
        error = `${QTY_PREFIX} 后必须是正整数（≤${QTY_MAX}）`;
      } else if (rest.length > 1) {
        error = `${QTY_PREFIX} 行不能再带 SN（带 SN 时数量=SN 个数，去掉 ${QTY_PREFIX} 行）`;
      } else {
        qty = value;
      }
    } else {
      // 其余（含纯数字/前导零）一律按 SN 字符串处理，绝不猜数量
      serials = rest;
      const localSeen = new Set<string>();
      for (const sn of serials) {
        if (!sn) { error = "SN 不能为空白"; break; }
        if (localSeen.has(sn)) { error = `SN 重复：${sn}`; break; }
        localSeen.add(sn);
        const firstLine = seen.get(sn);
        if (firstLine !== undefined && firstLine !== index) {
          error = `SN 与第 ${firstLine + 1} 行重复：${sn}`;
          break;
        }
      }
      if (!error) serials.forEach((sn) => seen.set(sn, index));
    }
    lines.push({ key: `${index}-${pn}`, pn, serials, qty, error });
  });
  return lines;
}

/** 单行本地预检（pn/SN 长度、单行 SN 上限、数量上限），与后端约束镜像对齐 */
export function validateLineConstraints(line: BatchLine): string | null {
  if (line.pn.length > PN_MAX) return `PN 长度 ${line.pn.length} 超上限 ${PN_MAX}`;
  if (line.serials.length > SERIALS_MAX) {
    return `SN 数 ${line.serials.length} 超单条上限 ${SERIALS_MAX}，请拆成多行`;
  }
  for (const sn of line.serials) {
    if (sn.length > SN_MAX) return `SN ${sn.slice(0, 16)}… 长度 ${sn.length} 超上限 ${SN_MAX}`;
  }
  const qty = line.serials.length || line.qty || 0;
  if (line.qty !== null && line.qty > QTY_MAX) return `数量超上限 ${QTY_MAX}`;
  if (qty <= 0) return "数量必须大于 0";
  return null;
}

/**
 * 错误分类（failed vs unknown 的唯一判据）：只有“确定的客户端拒绝”才算 failed——
 * 非 408 的 4xx（校验不过/业务规则拒绝，服务器明确没登记，丢弃 key 安全）。
 * 其余一律 unknown：无响应（网络断/超时）自不必说；5xx/代理 502 同样可能是数据库
 * 已成功后上游断响应——服务端对全新 key 无法兜底，只能靠原 key 幂等重放核对，
 * 绝不能当确定失败放开「新批次」守卫。408 归 unknown（请求超时，服务器可能已处理）。
 */
export function isDefiniteRejection(error: unknown): boolean {
  const status = (error as { response?: { status?: unknown } })?.response?.status;
  return typeof status === "number" && status >= 400 && status < 500 && status !== 408;
}

/** 提交会话：isCurrent 通过对象引用同一性判定；任何切换/关闭/unmount 置 null 即全部作废 */
export interface SubmitSession {
  projectId: string;
  inFlight?: string;
}

export const canRetry = (row: ResultRow) =>
  row.status === "failed" || row.status === "unknown" || row.status === "skipped";
