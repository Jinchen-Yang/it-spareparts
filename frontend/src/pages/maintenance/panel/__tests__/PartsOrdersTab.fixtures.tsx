import { cleanup, fireEvent, render, screen } from "../../../../test/antdRender";
import { afterEach, beforeEach, expect, vi } from "vitest";
import type { BoardOrderRow } from "../../../../api/maintenanceBossBoard";
import PartsOrdersTab from "../PartsOrdersTab";

const mocks = vi.hoisted(() => ({
  getBoardProjectOrders: vi.fn(),
  listProjectPartsRows: vi.fn(),
  getProjectProcurement: vi.fn(),
  createDemandLine: vi.fn(),
  getMaintenanceRowFields: vi.fn(),
  exportProjectRows: vi.fn(),
  validateProjectMaster: vi.fn(),
  applyProjectMaster: vi.fn(),
  saveBlob: vi.fn(),
}));

vi.mock("../../../../api/maintenanceRowFilters", async () => {
  const actual = await vi.importActual<typeof import("../../../../api/maintenanceRowFilters")>(
    "../../../../api/maintenanceRowFilters",
  );
  return { ...actual, getMaintenanceRowFields: mocks.getMaintenanceRowFields, exportProjectRows: mocks.exportProjectRows };
});

vi.mock("../../../../api/maintenanceSourceCancelCascade", () => ({
  listSourceCancellations: async () => ({ data: { items: [], total: 0, page: 1, page_size: 10 } }),
  getSourceCancellation: vi.fn(),
  confirmSourceCancellation: vi.fn(),
}));

vi.mock("../../../../api/maintenanceBossBoard", async () => {
  const actual = await vi.importActual<
    typeof import("../../../../api/maintenanceBossBoard")
  >("../../../../api/maintenanceBossBoard");
  return { ...actual, getBoardProjectOrders: mocks.getBoardProjectOrders };
});

vi.mock("../../../../api/maintenanceWorkbooks", async () => {
  const actual = await vi.importActual<
    typeof import("../../../../api/maintenanceWorkbooks")
  >("../../../../api/maintenanceWorkbooks");
  return {
    ...actual, listProjectPartsRows: mocks.listProjectPartsRows, saveBlob: mocks.saveBlob,
    validateProjectMaster: mocks.validateProjectMaster, applyProjectMaster: mocks.applyProjectMaster,
  };
});

vi.mock("../../../../api/maintenanceProjectProcurement", async () => {
  const actual = await vi.importActual<
    typeof import("../../../../api/maintenanceProjectProcurement")
  >("../../../../api/maintenanceProjectProcurement");
  return { ...actual, getProjectProcurement: mocks.getProjectProcurement };
});

vi.mock("../../../../api/maintenanceDemands", async () => {
  const actual = await vi.importActual<
    typeof import("../../../../api/maintenanceDemands")
  >("../../../../api/maintenanceDemands");
  return { ...actual, createDemandLine: (...a: unknown[]) => mocks.createDemandLine(...a) };
});

// DemandLineCreate 是独立专项（__tests__/DemandLineCreate.test.tsx）覆盖的对象；
// 这里只以轻桩接入，验证 tab 的入口/权限/成功后回读联动。
// 注意路径：被测组件 import "../DemandLineCreate"（maintenance/ 目录），本测试
// 文件在 panel/__tests__，vi.mock 的模块说明符必须相对测试文件写成 "../../DemandLineCreate"
// 才能命中同一模块——写 "../DemandLineCreate" 指向 panel/ 下不存在的文件，桩不生效。
vi.mock("../../DemandLineCreate", () => ({
  default: ({ onCreated, onClose }: { onCreated: () => void; onClose: () => void }) => (
    <div>
      <button onClick={() => { onCreated(); onClose(); }}>桩创建成功</button>
      <button onClick={onClose}>桩关闭</button>
    </div>
  ),
}));

vi.mock("../../DemandLineBatchCreate", () => ({
  default: ({ onCommitted, onClose }: {
    onCommitted: () => void | Promise<unknown>; onClose: () => void;
  }) => (
    <div>
      <button onClick={() => { void onCommitted(); }}>桩批量保存</button>
      <button onClick={onClose}>桩批量关闭</button>
    </div>
  ),
}));


export const stat = <T,>(value: T) => ({ state: "ready" as const, value, as_of: null });
const notImported = () => ({ state: "not_imported" as const, value: null, as_of: null });

/** 需求单行：WBDD 单号与项目名都不含合同号——旧「包含匹配」在这种数据上永远为空。 */
export const orderRow = (no: string, contract: string): BoardOrderRow => ({
  source_order_id: `RAW-${no}`,
  order_no: no,
  order_date: "2026-08-01",
  data_status: "已生效",
  linked_sales_order_no: contract,
  project_raw: "合成项目A",
  is_pre_delivery: false,
  contact_info_state: "visible" as "visible" | "restricted",
  receiver_address: null as string | null,
  receiver: null as string | null,
  receiver_phone: null as string | null,
  line_count: 1,
  known_apply_cost_inc_tax: stat({
    actual_amount: "100.00", estimated_amount: "0.00", known_amount: "100.00",
    missing_lines: 0, coverage_pct: 100, quality: "actual_only",
  }),
  self_report: {
    head_demand_qty: "1", head_purchase_qty: "1",
    head_shipped_qty: "1", head_returned_qty: "0",
  },
  facts: {
    shipped_qty: stat("1.000"),
    returned_good_qty: notImported(),
    returned_bad_qty: notImported(),
  },
  facts_scope: "project" as const,
});

export const lineRow = (id: number, pn: string, orderNo: string, contract = "XSDD-1") => ({
  line_id: id, pn_std: pn, order_no: orderNo, order_date: "2026-08-01",
  sales_order_no: contract, description: `${pn} 描述`, qty: "2", return_qty: "0",
  returned_qty: null, pending_return_qty: null, warehouse: "北京成品仓",
  unit_cost_ex_tax: "88.50", unit_cost_inc_tax: "100.00",
  cost_amount_inc_tax: "200.00", cost_source: "direct", confidence: "high",
});

/** 两张需求单各一行：PN 明细 mock 按 order_no / contract_no 真过滤，断言不靠无关文本撑着。 */
const LINES = [
  lineRow(1, "PN-1", "WBDD-1", "XSDD-1"),
  lineRow(2, "PN-2", "WBDD-2", "XSDD-2"),
];

export const ordersPayload = (rows: ReturnType<typeof orderRow>[]) => ({
  data: { rows, total: rows.length, page: 1, page_size: 10 },
});

export const emptyProcurement = {
  data: { project_id: "p1", purchases: [], total: 0, page: 1, page_size: 10 },
};

export function renderTab(contractNos = ["XSDD-1", "XSDD-2"], registerRefresh = vi.fn()) {
  return render(
    <PartsOrdersTab
      projectId="p1"
      exportBase="合成项目A"
      canUpload={false}
      contractNos={contractNos}
      onChanged={vi.fn().mockResolvedValue(true)}
      registerRefresh={registerRefresh}
    />,
  );
}

/** 需求单表里的单号是操作按钮；PN 明细表「维保单号」列是纯文本。 */
export const orderLink = (no: string) =>
  screen.queryByRole("button", { name: no });

/** 页面向父级最后一次登记的本 tab 读回函数（落库后的读回屏障）。 */
export const lastRegistered = (registerRefresh: ReturnType<typeof vi.fn>) => {
  const registered = registerRefresh.mock.calls
    .filter(([key, fn]) => key === "parts-orders" && fn);
  expect(registered.length).toBeGreaterThan(0);
  return registered[registered.length - 1][1] as () => Promise<boolean>;
};

export async function chooseContract(no: string) {
  fireEvent.mouseDown(screen.getByRole("combobox"));
  const option = (await screen.findAllByText(no))
    .map((el) => el.closest(".ant-select-item-option"))
    .find(Boolean);
  expect(option).toBeTruthy();
  fireEvent.click(option!);
}

beforeEach(() => {
  vi.resetAllMocks();
  localStorage.clear();
  localStorage.setItem("beta_features", JSON.stringify({ maintenance: true }));
  mocks.getBoardProjectOrders.mockImplementation(
    (_id: string, params?: { contract_no?: string }) => Promise.resolve(
      params?.contract_no === "XSDD-2"
        ? ordersPayload([orderRow("WBDD-2", "XSDD-2")])
        : ordersPayload([orderRow("WBDD-1", "XSDD-1"), orderRow("WBDD-2", "XSDD-2")]),
    ),
  );
  mocks.listProjectPartsRows.mockImplementation(
    (_id: string, params?: { order_no?: string; contract_no?: string; page?: number }) => {
      const rows = LINES.filter((row) =>
        (!params?.order_no || row.order_no === params.order_no)
        && (!params?.contract_no || row.sales_order_no === params.contract_no));
      return Promise.resolve({
        sheet: "03_备件订单", total: rows.length, page: params?.page ?? 1, page_size: 20, rows,
      });
    },
  );
  mocks.getProjectProcurement.mockResolvedValue(emptyProcurement);
  mocks.getMaintenanceRowFields.mockResolvedValue({
    fields: [{ field: "pn_std", label: "PN", type: "text", operators: ["contains", "eq", "is_empty"] }],
    amount_filter_allowed: false,
  });
  mocks.exportProjectRows.mockResolvedValue(new Blob(["csv"]));
});

afterEach(() => {
  vi.unstubAllEnvs();
  cleanup();

});

export { mocks };
