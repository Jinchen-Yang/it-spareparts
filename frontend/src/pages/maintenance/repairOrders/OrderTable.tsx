import { Button, Tag } from "antd";
import type { RepairOrder, RepairRole } from "../../../api/inspectionRepair";
import { formatBusinessDateTime } from "../../../utils/date";
import {
  fixedDispositionLabel, fixedDispositionOrderQty, isDispatchInbox, legacyDispatch, orderOwner, orderStage, pendingQty, warehouseNames,
  type Stage,
} from "./workOrders";

const stageColor: Record<Stage, string> = {
  待领取: "gold", 维修中: "blue", 待定去向: "purple", 已完成: "green", 已退回主管: "volcano",
  待补派: "orange", 待派工程师: "gold", 已退回总管: "volcano", 已退回建单人: "volcano",
};

export default function OrderTable({
  orders, role, username, busy, onOpen, onClaim, onEdit,
}: {
  orders: RepairOrder[];
  role: RepairRole;
  username: string;
  busy: boolean;
  onOpen: (order: RepairOrder) => void;
  onClaim: (order: RepairOrder) => void;
  onEdit: (order: RepairOrder) => void;
}) {
  return (
    <table className="wo-table">
      <thead><tr>{["维修单", "备件 / PN", "维修进度", "当前负责人 / 维修库", "操作"].map(label => <th key={label} scope="col">{label}</th>)}</tr></thead>
      <tbody>
        {orders.map(order => {
          const first = order.lines[0];
          const admin = role === "admin";
          const stage = admin ? "待定去向" : orderStage(order);
          const count = order.lines.reduce((sum, line) => sum + line.qty, 0);
          const reported = order.lines.reduce((sum, line) => sum + line.fixed + line.unfixed, 0);
          const pending = order.lines.reduce((sum, line) => sum + pendingQty(line, "fixed") + pendingQty(line, "unfixed"), 0);
          const progress = admin ? [] : [`已登记 ${reported}/${count} 件`];
          if (pending > 0) progress.push(`待定去向 ${pending} 件`);
          const taggedQty = fixedDispositionOrderQty(order);
          const assignable = isDispatchInbox(order, role, username) || (role === "supervisor" && stage === "待领取");
          const reassignInEditor = legacyDispatch(order) && stage === "待补派";
          const handling = role === "technician" || role === "tracker";
          return <tr key={order.id}>
            <td className="wo-id">
              <Button type="link" size="small" disabled={busy} onClick={() => onOpen(order)}>{order.id}</Button>
              <small>{order.creatorName || order.creator} · {formatBusinessDateTime(order.createdAt)}</small>
            </td>
            <td className="wo-part">
              <strong>{first?.description || first?.pn || "—"}</strong>
              <small>{first?.pn}{order.lines.length > 1 && ` 等 ${order.lines.length} 条`} · {admin ? pending : count} 件</small>
            </td>
            <td className="wo-stage-cell">
              <Tag color={stageColor[stage]}>{stage}</Tag>
              {taggedQty > 0 && <Tag className="wo-result-tag" color="green">{fixedDispositionLabel} {taggedQty} 件</Tag>}
              <small>{progress.join(" · ")}</small>
            </td>
            <td className="wo-owner">
              {orderOwner(order)}
              <small>{warehouseNames[order.mode]}
                {stage === "维修中" && order.manager && order.assignee && ` · 总管 ${order.managerName || order.manager}`}
              </small>
            </td>
            <td className="wo-row-action">
              {role === "supervisor" && <Button type="link" size="small" disabled={busy} onClick={() => onEdit(order)}>
                {reassignInEditor ? "改派承接人" : "编辑"}
              </Button>}
              {assignable && !reassignInEditor && <Button type="link" size="small" disabled={busy} onClick={() => onOpen(order)}>
                {order.returned ? "重新分配" : "分配"}
              </Button>}
              {role === "technician" && stage === "待领取" && <Button size="small" disabled={busy} onClick={() => onClaim(order)}>领取任务</Button>}
              {handling && order.assignee === username && stage === "维修中" &&
                <Button type="link" size="small" disabled={busy} onClick={() => onOpen(order)}>办理</Button>}
              {stage === "维修中" && (role === "manager" || (order.route === "external" && (role === "supervisor" || role === "sales"))) &&
                <Button type="link" size="small" disabled={busy} onClick={() => onOpen(order)}>改派</Button>}
              {admin && <Button type="link" size="small" disabled={busy} onClick={() => onOpen(order)}>登记去向</Button>}
            </td>
          </tr>;
        })}
      </tbody>
    </table>
  );
}
