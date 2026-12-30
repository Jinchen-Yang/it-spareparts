import type {
  RepairDestination, RepairLine, RepairMode, RepairOrder, RepairResult, RepairRole, RepairStage,
} from "../../../api/inspectionRepair";

export const roleNames: Record<RepairRole, string> = {
  sales: "销售人员",
  supervisor: "维修主管",
  manager: "委内总管",
  technician: "维修人员",
  tracker: "委外跟进人",
  admin: "去向管理员",
};

export const destinationLabels: Record<RepairDestination, string> = {
  company: "主公司",
  shop: "电商",
  retry: "二次维修",
};

export const fixedDispositionLabel = "修好 · 已登记去向";
export const maxOrderLines = 100;
export const orderLimitHint = `每单最多 ${maxOrderLines} 条任务。请将其余任务另行建单。`;

export function fixedDispositionQty(line: RepairLine): number {
  if (line.fixed <= 0) return 0;
  return (line.dispositions ?? []).reduce((total, entry) =>
    entry.result === "fixed" && entry.qty > 0 ? total + entry.qty : total, 0);
}

export function fixedDispositionOrderQty(order: RepairOrder): number {
  return order.lines.reduce((total, line) => total + fixedDispositionQty(line), 0);
}

export const warehouseNames: Record<RepairMode, string> = { internal: "委内库", external: "委外库" };
export const stages = [
  "待领取", "维修中", "待定去向", "已完成", "已退回主管", "待补派", "待派工程师", "已退回总管", "已退回建单人",
] as const;
export type Stage = typeof stages[number];

export function pendingQty(line: RepairLine, outcome: RepairResult): number {
  return line[outcome] - (line.dispositions ?? [])
    .filter(item => item.result === outcome)
    .reduce((total, item) => total + item.qty, 0);
}

export function orderPhase(order: RepairOrder): RepairStage {
  if (order.stage) return order.stage;
  // 兼容历史回执。新单以服务端阶段为准，委内总管接单不等同于工程师开始维修。
  const unfinished = order.lines.some(line => line.fixed + line.unfixed < line.qty);
  if (!unfinished) return order.lines.some(line => pendingQty(line, "fixed") + pendingQty(line, "unfixed") > 0)
    ? "pending_disposition" : "completed";
  if (order.assignee) return "in_progress";
  if (order.returned) return "returned";
  if (order.route === "managed") return order.manager ? "awaiting_engineer" : "needs_dispatch";
  if (order.route === "external") return "needs_dispatch";
  if (order.route === "pool" && order.lines.every(line => !line.fixed && !line.unfixed)) return "pool";
  return "returned";
}

export function orderStage(order: RepairOrder): Stage {
  switch (orderPhase(order)) {
    case "pool": return "待领取";
    case "needs_dispatch": return "待补派";
    case "awaiting_engineer": return "待派工程师";
    case "in_progress": return "维修中";
    case "pending_disposition": return "待定去向";
    case "completed": return "已完成";
    case "returned":
      if (order.route === "managed") return "已退回总管";
      if (order.route === "external") return "已退回建单人";
      return "已退回主管";
  }
}

export function legacyDispatch(order: RepairOrder): boolean {
  return order.route !== "managed" && order.route !== "external";
}

export function orderOwner(order: RepairOrder): string {
  const phase = orderPhase(order);
  if (phase === "pending_disposition") return "去向管理员";
  if (phase === "completed") {
    const last = order.assigneeName || order.assignee;
    return last ? `末任承办人 ${last}` : "已完成";
  }
  if (phase === "pool") return "待领取或分配";
  // 人员失权后仍保留原接办信息用于追溯。待补派、待分配时的责任人以当前阶段为准。
  if (phase === "needs_dispatch") return legacyDispatch(order) ? "维修主管" : order.creatorName || order.creator;
  if (phase === "awaiting_engineer") return order.managerName || order.manager || "维修主管";
  if (phase === "returned") {
    if (order.route === "managed") return order.managerName || order.manager || "维修主管";
    if (order.route === "external") return order.creatorName || order.creator;
    return "维修主管";
  }
  if (order.assignee) return order.assigneeName || order.assignee;
  if (order.manager) return order.managerName || order.manager;
  if (order.route === "managed" || order.route === "external") return order.creatorName || order.creator;
  return "维修主管";
}

export function pendingAssignment(order: RepairOrder): boolean {
  const phase = orderPhase(order);
  return phase === "pool" || phase === "needs_dispatch" || phase === "awaiting_engineer" || phase === "returned";
}

export function isDispatchInbox(order: RepairOrder, role: RepairRole, username: string): boolean {
  const phase = orderPhase(order);
  if (role === "manager") {
    return order.route === "managed" && order.manager === username &&
      (phase === "awaiting_engineer" || phase === "returned");
  }
  if (role !== "supervisor" && !(role === "sales" && order.creator === username)) return false;
  if (phase === "needs_dispatch") return role === "supervisor" || !legacyDispatch(order);
  return phase === "returned" && (order.route === "external" || (role === "supervisor" && order.route !== "managed"));
}
