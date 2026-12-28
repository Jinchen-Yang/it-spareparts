import { Tag } from "antd";
import { CheckCircleOutlined, ClockCircleOutlined, EditOutlined, RobotOutlined } from "@ant-design/icons";
import { tokens } from "../tokens";
import type { FillStatus } from "../api";

export const fillStatusLabels: Record<FillStatus, string> = {
  pending: "待填",
  ai_filled: "AI 已填",
  confirmed: "已确认",
  needs_review: "待人工修改",
};

// 状态色显式取语义 token，避开全局 .ant-tag-blue 的中性化规则。
const appearance = {
  pending: { color: tokens.color.status.pending, background: tokens.color.tag.warning.background, Icon: ClockCircleOutlined },
  ai_filled: { color: tokens.color.status.ai, background: tokens.color.accentSoft, Icon: RobotOutlined },
  confirmed: { color: tokens.color.status.confirmed, background: tokens.color.tag.success.background, Icon: CheckCircleOutlined },
  needs_review: { color: tokens.color.status.manual, background: tokens.color.tag.warning.background, Icon: EditOutlined },
} as const;

export default function PnStatus({ status }: { status: FillStatus }) {
  const { color, background, Icon } = appearance[status];
  return <Tag icon={<Icon aria-hidden="true" />} style={{ color, backgroundColor: background, borderColor: color }}>{fillStatusLabels[status]}</Tag>;
}
