export function fmtQty(value: string | number | null | undefined): string {
  if (value == null) return "—";
  if (!Number.isFinite(Number(value))) return "待核对";
  const text = String(value);
  return /^-?\d+(?:\.\d+)?$/.test(text) ? text.replace(/(\.\d*?[1-9])0+$|\.0+$/, "$1") : text;
}
