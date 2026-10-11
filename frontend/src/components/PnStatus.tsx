import { Tag } from "antd";
import type { FillStatus } from "../api";

export const fillStatusLabels: Record<FillStatus, string> = {
  pending: "待填",
  ai_filled: "AI 已填",
  confirmed: "已确认",
  needs_review: "待人工修改",
};

export default function PnStatus({ status }: { status: FillStatus }) {
  const colors: Record<FillStatus, string> = { pending: "default", ai_filled: "blue", confirmed: "green", needs_review: "orange" };
  return <Tag color={colors[status]}>{fillStatusLabels[status]}</Tag>;
}
