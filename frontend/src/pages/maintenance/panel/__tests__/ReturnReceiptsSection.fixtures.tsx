import { cleanup } from "../../../../test/antdRender";
import { afterEach, beforeEach, vi } from "vitest";

const mocks = vi.hoisted(() => ({ summary: vi.fn(), search: vi.fn(), demands: vi.fn(), projects: vi.fn(), create: vi.fn(), update: vi.fn(), voidReceipt: vi.fn(), audit: vi.fn(), categories: vi.fn() }));
vi.mock("../../../../api/maintenanceOperations", async () => ({
  ...await vi.importActual<typeof import("../../../../api/maintenanceOperations")>("../../../../api/maintenanceOperations"),
  getReturnReceiptDemands: mocks.demands, getReturnReceiptSummary: mocks.summary, searchReturnReceipts: mocks.search, createReturnReceipt: mocks.create,
  updateReturnReceipt: mocks.update, voidReturnReceipt: mocks.voidReceipt, getReturnReceiptAudit: mocks.audit,
  listMaintenancePartCategories: mocks.categories,
}));
vi.mock("../../../../api/maintenanceProjects", () => ({ listMaintenanceProjects: mocks.projects }));
vi.mock("../../../../components/PartPicker", () => ({ default: ({ onChange }: { onChange: (id: number, part: unknown) => void }) =>
  <button onClick={() => onChange(12, { pn_std: "RETURN-PN", description: "返件型号" })}>选择测试返件</button> }));
vi.mock("../ReturnReceiptImport", () => ({ default: () => <button>导入入库单</button> }));
export const receipt = { receipt_id: "r1", project_id: "p1", source: "manual", source_order_id: "d1", order_no: "WBDD-1", batch_id: null,
  head_no: "MANUAL-1", part_id: 12, pn: "PN-1", description: "旧描述", qty: "2.000", condition: "坏品", note: "旧备注", evidence_ref: "旧凭据",
  occurred_at: null, line_status: "active", version: 3, created_by: "实名用户", created_at: null, updated_by: null, updated_at: null, voided_by: null, voided_at: null, void_reason: null };
export const summary = { project_id: "p1", project_total_qty: "2", unassigned_qty: "0", by_demand: [{ source_order_id: "d1", order_no: "WBDD-1", qty: "2" }] };
export const busyMessage = "维保数据正在更新，请稍后重试";
export const busyError = { response: { status: 409, data: { detail: { code: "return_receipt_data_busy", message: busyMessage } } } };
export function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
beforeEach(() => {
  vi.clearAllMocks(); mocks.demands.mockReset(); localStorage.clear(); localStorage.setItem("permissions", JSON.stringify({ action_maintenance_bad_return_manage: true }));
  mocks.summary.mockResolvedValue({ data: summary }); mocks.search.mockResolvedValue({ data: { items: [receipt], total: 1 } });
  mocks.categories.mockResolvedValue({ data: { categories: [{ major: "硬盘", minors: ["SAS"] }] } });
  // 默认口径：全量候选 1 张；按 part_id 的建议请求默认无匹配（不预填，老用例保持 wbdd_no 为空）
  mocks.demands.mockImplementation((_id: string, input: { part_id?: number } = {}) =>
    input.part_id
      ? Promise.resolve({ data: { rows: [], total: 0, page: 1, page_size: 50 } })
      : Promise.resolve({ data: { rows: [{ source_order_id: "d1", order_no: "WBDD-1", demand_qty: "20.000", received_qty: "2.000", remaining_qty: "18.000", max_qty: "18.000", basis_state: "complete", is_current: false }], total: 1, page: 1, page_size: 100 } }));
  mocks.projects.mockResolvedValue({ data: { rows: [{ project_id: "p1", display_name: "原项目", project_code: "P1" }, { project_id: "p2", display_name: "目标项目", project_code: "P2" }], total: 2 } });
  mocks.create.mockResolvedValue({ data: { ...receipt, replayed: false } }); mocks.update.mockResolvedValue({ data: receipt }); mocks.voidReceipt.mockResolvedValue({ data: receipt }); mocks.audit.mockResolvedValue({ data: { items: [] } });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

export { mocks };
