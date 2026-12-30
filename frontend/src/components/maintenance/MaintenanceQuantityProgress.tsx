import type { MouseEventHandler } from "react";
import { Link } from "react-router-dom";
import type { MaintenanceQuantities } from "../../api/maintenanceReturnRequestSummary";
import { COLORS } from "../../theme";
import "./maintenanceQuantityProgress.css";

/** 保留十进制原值，只裁掉多余的小数尾零。 */
function qty(value: string | null) {
  return value == null ? "—" : value.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
}

type Segment = { label: string; value: string | null; color: string };

function formatProgress(percent: number): string {
  if (percent > 0 && percent < 0.1) return "<0.1%";
  if (percent > 99.9 && percent < 100) return ">99.9%";
  return `${Number(percent.toFixed(1))}%`;
}

function QuantityBar({ label, title, total, completed, empty, segments, extra }: {
  label: string;
  title: string;
  total: string | null;
  completed: number;
  empty: string;
  segments: Segment[];
  extra?: string;
}) {
  const unknown = total == null || Number(total) < 0
    || segments.some(({ value }) => value == null || Number(value) < 0);
  const percent = !unknown && Number(total) > 0 ? completed / Number(total) * 100 : null;
  return (
    <div>
      <div className="maintenance-quantity-heading">
        <strong>{title} {qty(total)}</strong>
        {percent != null ? <strong>{formatProgress(percent)}</strong>
          : unknown || completed > 0 ? <span className="maintenance-quantity-warning">待核对</span> : <span>{empty}</span>}
      </div>
      {percent != null && (
        <div className="maintenance-quantity-bar" role="progressbar" aria-label={label}
          aria-valuenow={Math.min(percent, 100)} aria-valuetext={formatProgress(percent)}>
          {segments.map(({ label, value, color }) => (
            <span key={label} style={{ width: `${Number(value) / Number(total) * 100}%`, backgroundColor: color }} />
          ))}
        </div>
      )}
      <div className="maintenance-quantity-detail">
        {segments.map(({ label, value, color }) => (
          <span key={label}><i style={{ backgroundColor: color }} />{label} {qty(value)}</span>
        ))}
        {extra && <span>{extra}</span>}
      </div>
    </div>
  );
}

/** 下单后的去向和旧件回收使用各自的分母，余额均以服务端汇总为准。 */
export function reviewUrl(projectId: string, reason = "all", orderId?: string) {
  const query = new URLSearchParams({ review: reason });
  if (orderId) query.set("order", orderId);
  return `/maintenance/projects/${encodeURIComponent(projectId)}?${query}`;
}

export default function MaintenanceQuantityProgress({ summary: q, projectId, orderId, onReview, onProjectLinkClick }: {
  summary?: MaintenanceQuantities | null;
  projectId?: string | null;
  orderId?: string;
  onReview?: (reason: string) => void;
  onProjectLinkClick?: MouseEventHandler<HTMLAnchorElement>;
}) {
  if (!q) return <span style={{ color: COLORS.text3 }}>数量汇总暂不可用</span>;
  const action = (reason: string, title: string) => {
    const className = "quantity-review-action";
    if (onReview) return <button type="button" className={className} onClick={() => onReview(reason)}>{title}</button>;
    if (!projectId) return <span>{title}</span>;
    const href = reviewUrl(projectId, reason, orderId);
    // 只有项目墙需要保留路由历史与浏览位置，独立需求单列表也可在路由外使用。
    return onProjectLinkClick
      ? <Link className={className} to={href} onClick={onProjectLinkClick}>{title}</Link>
      : <a className={className} href={href}>{title}</a>;
  };
  const unlinked = Number(q.unlinked_issue_qty) > 0 || Number(q.unlinked_receipt_qty) > 0;
  return (
    <div className="maintenance-quantities">
      <div className="maintenance-quantity-grid">
        <QuantityBar label="需求进度" title="累计需求" total={q.demand_qty} empty="暂无需求"
          completed={Number(q.demand_qty) - Number(q.remaining_demand_qty)}
          segments={[
            { label: "已领用", value: q.issued_qty, color: COLORS.accent },
            { label: "未使用退回", value: q.unused_qty, color: COLORS.success },
            { label: "剩余", value: q.remaining_demand_qty, color: COLORS.border },
          ]} />
        <QuantityBar label="旧件返还进度" title="应返旧件" total={q.required_qty}
          empty={Number(q.pending_requirement_qty) > 0 ? "待核对" : "无应返旧件"}
          completed={Number(q.replaced_qty)} extra={`免返 ${qty(q.exempt_qty)}`}
          segments={[
            { label: "已返旧件", value: q.replaced_qty, color: COLORS.success },
            { label: "待返旧件", value: q.pending_return_qty, color: COLORS.border },
          ]} />
      </div>
      {(q.needs_review || unlinked) && <div className="maintenance-quantity-warning">
        {Number(q.unclassified_qty) > 0 && action("classification", `实收类型待核对 ${qty(q.unclassified_qty)}`)}
        {Number(q.pending_requirement_qty) > 0 && action("requirement", `返还要求待判定 ${qty(q.pending_requirement_qty)}`)}
        {!!q.requirement_mismatch_count && action("requirement_mismatch", `冻结数量不符 ${q.requirement_mismatch_count} 条`)}
        {!!q.review_required_count && action("quantity", `实收数量待审 ${q.review_required_count} 条`)}
        {!!q.ownership_conflicts && action("ownership", `归属冲突 ${q.ownership_conflicts} 单`)}
        {unlinked && action("unlinked", `未关联需求单 · 领用 ${qty(q.unlinked_issue_qty)} · 实收 ${qty(q.unlinked_receipt_qty)}`)}
        {!orderId && !!q.pending_order_count && <div>仍有 {q.pending_order_count} 张需求单待返</div>}
        {(projectId || onReview) ? action("all", "查看全部待核对记录")
          : <div>请交由有项目明细权限的经办人核对</div>}
      </div>}
    </div>
  );
}
