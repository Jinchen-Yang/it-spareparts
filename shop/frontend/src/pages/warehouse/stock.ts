import type { Grade, StockAction, StockOpening, WarehousePn, WarehouseSku } from "../../api";

export const gradeLabel: Record<Grade, string> = { good: "好件", bad: "坏件" };
export const stockActions: Record<StockAction, string> = {
  receive: "入库", issue: "出库", transfer: "移库", count: "盘点", regrade: "改判",
};
export const historyLabels: Record<string, string> = {
  ...stockActions, bind: "建档", opening: "期初", reserve: "订单占用", release: "释放占用", ship: "订单出库",
};
export const dateLabel = (time: string | number) => new Date(time).toLocaleString("zh-CN", {
  hour12: false, timeZone: "Asia/Shanghai",
});
export const money = (cents: number | null) => cents == null ? "" : (cents / 100).toFixed(2);
export const message = (e: unknown) => e instanceof Error ? e.message : "请求未完成，请重试";
export const serialList = (value: string) => value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
export const locationCode = (value: string) => value.trim().toUpperCase() === "HOLD" ? "HOLD" : value.trim();

export function parsePrice(value: string) {
  const normalized = value.trim();
  if (!normalized) return null;
  if (!/^\d+(\.\d{1,2})?$/.test(normalized)) return NaN;
  const [whole, fraction = ""] = normalized.split(".");
  const cents = Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
  return cents < 1 || cents > 100_000_000 ? NaN : cents;
}

export function validateSerials(serials: string[], quantity: number) {
  if (quantity > 500 || serials.length > 500) return "单次最多 500 个 SN，请先核对数量。";
  if (serials.length !== quantity) return `请逐件录入 SN，需要 ${quantity} 个，当前 ${serials.length} 个。`;
  if (new Set(serials).size !== serials.length) return "SN 重复，请逐件核对。";
  if (serials.some((s) => s.length > 100)) return "单个 SN 不能超过 100 个字符。";
}

export interface WarehouseSelection {
  item: WarehousePn;
  sku: WarehouseSku;
}

export function validateMovement(
  entry: StockOpening, action: StockAction, sku: WarehouseSku, destination: string,
) {
  const { location, quantity, serials } = entry;
  if (!sku.balance) return "库存未知，请先刷新核对。";
  if (!location) return "请填写库位。";
  if (action === "transfer" && (!destination || destination === location)) return "请填写不同的目标库位。";
  const min = action === "count" ? 0 : 1;
  if (!Number.isInteger(quantity) || quantity < min || quantity > 399960) return `件数须为 ${min} 到 399960 的整数。`;
  const row = sku.balance.locations.find((x) => x.location === location);
  if (action === "issue" && location === "HOLD") return "待检件须验收后移库，不能直接出库。";
  if (action === "count") {
    if (quantity < (row?.reserved ?? 0)) return "实盘数量低于订单占用，请先核对订单。";
  } else if (action !== "receive") {
    if (!row) return "所选库位没有当前商品，请核对库位。";
    if (quantity > row.quantity - row.reserved) return "该库位未占用数量不足，请核对。";
  }
  if (sku.balance.tracked) {
    const problem = validateSerials(serials, quantity);
    if (problem) return problem;
    const known = new Set(row?.serials);
    if (action === "count" && known.size !== quantity) return "实盘 SN 与账面不符，请核实后逐件收发或移库。";
    if (action !== "receive" && serials.some((sn) => !known.has(sn))) return "填入的 SN 不在本库位，请核对。";
  }
}

export function copyStatus(status: string) {
  if (status === "confirmed") return "文案已确认";
  if (status === "ai_filled") return "AI 文案待确认";
  return "文案待核对";
}
