import type { ReceiptReturnType } from "../../../api/maintenanceOperations";

export const returnTypeOptions: { value: ReceiptReturnType; label: string }[] = [
  { value: "unused", label: "未使用备件退回" },
  { value: "replaced", label: "换下来的旧件返还" },
];

export function returnTypeLabel(value: unknown): string {
  return returnTypeOptions.find((option) => option.value === value)?.label ?? "待核对";
}
