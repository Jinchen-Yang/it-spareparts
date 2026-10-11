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
export function shortSpecs(specs: Record<string, unknown> | undefined): string {
  return Object.entries(specs || {}).slice(0, 3).map(([key, value]) => `${key} ${displayValue(value)}`).join(" · ");
}
