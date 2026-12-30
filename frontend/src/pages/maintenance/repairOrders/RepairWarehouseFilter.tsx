import type { RepairMode, RepairOrder } from "../../../api/inspectionRepair";
import { pendingAssignment, pendingQty, warehouseNames } from "./workOrders";

export type Warehouse = "all" | RepairMode;
const options = ["all", "internal", "external"] as const;

export default function RepairWarehouseFilter({ orders, selected, pendingOnly, onChange }: {
  orders: RepairOrder[];
  selected: Warehouse;
  pendingOnly: boolean;
  onChange: (value: Warehouse) => void;
}) {
  return <div className="wo-warehouses" role="group" aria-label="按维修库筛选">
    {options.map(mode => {
      const rows = mode === "all" ? orders : orders.filter(order => order.mode === mode);
      const unassigned = pendingOnly ? 0 : rows.filter(pendingAssignment).length;
      let remaining = 0;
      for (const order of rows) {
        for (const line of order.lines) {
          remaining += pendingOnly ? pendingQty(line, "fixed") + pendingQty(line, "unfixed")
            : line.qty - line.fixed - line.unfixed;
        }
      }
      return <button key={mode} type="button" aria-pressed={mode === selected} onClick={() => onChange(mode)}>
        <span>{mode === "all" ? "全部" : warehouseNames[mode]} <strong>{rows.length} 单</strong></span>
        <small>{!pendingOnly && <span>待派 {unassigned} 单</span>}
          <span>{pendingOnly ? "待定去向" : "待处理"} {remaining} 件</span>
        </small>
      </button>;
    })}
  </div>;
}
