import { act, cleanup, fireEvent, render, screen, waitFor, within } from "../../../test/antdRender";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MAINTENANCE_CHANGED_STORAGE_KEY } from "../../../utils/maintenanceRefresh";
import { quantities } from "../../../test/maintenanceQuantities";

const assign = vi.fn();
vi.mock("../../../api/maintenanceSourceAssignments", () => ({
  assignMaintenanceSourceOrders: (...args: unknown[]) => assign(...args),
}));
vi.mock("../../../api/maintenanceProjects", () => ({
  listMaintenanceProjects: async () => ({ data: { total: 1, rows: [{
    project_id: "target", project_code: "PR-1", display_name: "挂靠目标", is_active: true,
  }] } }),
}));
const searchMaintenanceDemands = vi.fn();
const voidFastMaintenanceDemands = vi.fn();
const restoreMaintenanceDemand = vi.fn();
const uploadWbdd = vi.fn();
const getWbddMissing = vi.fn();
const reconcileWbdd = vi.fn();
const listDemandLines = vi.fn();

vi.mock("../../../api/maintenanceDemands", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "../../../api/maintenanceDemands",
  );
  return {
    ...actual,
    searchMaintenanceDemands: (...args: unknown[]) => searchMaintenanceDemands(...args),
    voidFastMaintenanceDemands: (...args: unknown[]) => voidFastMaintenanceDemands(...args),
    restoreMaintenanceDemand: (...args: unknown[]) => restoreMaintenanceDemand(...args),
    listDemandLines: (...args: unknown[]) => listDemandLines(...args),
  };
});

vi.mock("../DemandLineBatchCreate", () => ({
  default: ({ onCommitted }: { onCommitted: () => void | Promise<unknown> }) => (
    <button onClick={() => { void onCommitted(); }}>桩全局批量保存</button>
  ),
}));

vi.mock("../../../api/maintenanceWbddImport", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "../../../api/maintenanceWbddImport",
  );
  return {
    ...actual,
    uploadWbdd: (...args: unknown[]) => uploadWbdd(...args),
    getWbddMissing: (...args: unknown[]) => getWbddMissing(...args),
    reconcileWbdd: (...args: unknown[]) => reconcileWbdd(...args),
  };
});

import MaintenanceDemandsPage from "../MaintenanceDemandsPage";

const BOTH_PERMS = {
  action_maintenance_demand_delete: true,
  action_maintenance_wbdd_import: true,
};

const missingPayload = {
  readiness: "ready",
  candidate_digest: "preview-digest",
  missing_lines: [],
  missing_line_count: 0,
  total_candidate_count: 2,
  coverage: { daily_windows: [], source_order_count: 3, blocked_order_count: 0 },
  warnings: [],
  batch_id: 7,
  uploaded_at: "2026-08-19 09:30",
  window: { from: "2026-08-01", to: "2026-08-19" },
  missing_count: 2,
  truncated: false,
  missing_orders: [
    {
      source_order_id: "RAW-1",
      order_no: "XQD-001",
      order_date: "2026-08-10",
      line_count: 3,
      assigned_project_id: "P-100",
    },
    {
      source_order_id: "RAW-2",
      order_no: "XQD-002",
      order_date: "2026-08-11",
      line_count: 5,
      assigned_project_id: null,
    },
  ],
};

const demandRow = (id: string, no: string, extra: Record<string, unknown> = {}) => ({
  source_order_id: id,
  order_no: no,
  order_date: "2026-08-12",
  project: "项目甲",
  project_raw: "项目甲",
  linked_sales_order_no: "XSDD-1",
  line_count: 2,
  downstream_references: [],
  version_digest: "v1",
  ...extra,
});

const demandPage = (items: unknown[]) => ({
  data: { items, total: items.length, page: 1, page_size: 20 },
});

/** 取最后一次调用的首个入参（tsconfig 的 lib 早于 es2022，没有 Array.at）。 */
function lastArg(mock: { mock: { calls: unknown[][] } }) {
  const calls = mock.mock.calls;
  return calls[calls.length - 1]?.[0];
}

/** 在作废原因弹窗里填原因并确认（antd 两字按钮自动插空格，正则要容忍）。 */
async function confirmVoidWithReason(reason: string) {
  const dialog = await screen.findByRole("dialog");
  fireEvent.change(
    within(dialog).getByPlaceholderText(/作废原因/),
    { target: { value: reason } },
  );
  fireEvent.click(within(dialog).getByRole("button", { name: /确认作废/ }));
}

async function confirmSyncWithReason(reason: string) {
  const dialog = await screen.findByRole("dialog");
  fireEvent.change(within(dialog).getByRole("textbox", { name: "同步原因" }), { target: { value: reason } });
  fireEvent.click(within(dialog).getByRole("button", { name: "确认同步" }));
}

beforeEach(() => {
  searchMaintenanceDemands.mockReset();
  voidFastMaintenanceDemands.mockReset();
  restoreMaintenanceDemand.mockReset();
  uploadWbdd.mockReset();
  getWbddMissing.mockReset();
  reconcileWbdd.mockReset();
  listDemandLines.mockReset();
  reconcileWbdd.mockResolvedValue({ data: { voided_orders: 1, voided_lines: 3, voided_site_lines: 0, voided_site_issues: 0 } });
  localStorage.clear();
  getWbddMissing.mockResolvedValue({ data: missingPayload });
  searchMaintenanceDemands.mockResolvedValue(demandPage([demandRow("RAW-9", "XQD-009")]));
  voidFastMaintenanceDemands.mockResolvedValue({
    data: {
      voided: 1,
      results: [{ source_order_id: "RAW-1", order_no: "XQD-001", status: "voided" }],
    },
  });
  restoreMaintenanceDemand.mockResolvedValue({ data: {} });
  uploadWbdd.mockResolvedValue({
    data: {
      batch_id: 8,
      snapshot_diff: { missing_orders: 2, sample_order_nos: [], window: null },
    },
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  cleanup();

});

describe("需求单与数据同步页", () => {
  it("未归属需求单可从对应行选择项目，按原单身份确认后读回", async () => {
    localStorage.setItem("permissions", JSON.stringify({ action_maintenance_project_manage: true, data_profit: true }));
    searchMaintenanceDemands.mockResolvedValueOnce(demandPage([demandRow("RAW-9", "XQD-009", {
      return_summary: { effective: false, basis_state: "inactive", reason_codes: ["unassigned_order"],
        project_id: null, received_qty: "0", demand_qty: "3", pending_qty: null },
    })]));
    assign.mockResolvedValue({ data: {} });
    render(<MaintenanceDemandsPage />);
    fireEvent.click(await screen.findByText("选择归属项目"));
    fireEvent.click(await screen.findByText("挂靠目标"));
    fireEvent.click(await screen.findByText("确认挂靠"));
    await waitFor(() => expect(assign).toHaveBeenCalledWith(expect.objectContaining({
      project_id: "target", items: [{ source_order_id: "RAW-9" }],
    })));
    await waitFor(() => expect(screen.queryByText("选择归属项目")).toBeNull());
  });

  it("其他标签页更正后自动刷新需求单，不重复发布通知", async () => {
    render(<MaintenanceDemandsPage />);
    await screen.findByText("XQD-009");
    searchMaintenanceDemands.mockResolvedValue(demandPage([demandRow("RAW-10", "XQD-010")]));
    window.dispatchEvent(new StorageEvent("storage", { key: MAINTENANCE_CHANGED_STORAGE_KEY, newValue: "88" }));
    expect(await screen.findByText("XQD-010")).toBeVisible();
    expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2);
    expect(localStorage.getItem(MAINTENANCE_CHANGED_STORAGE_KEY)).toBeNull();
  });
  it("列表和详情的摘要失败均不遮住需求单及明细，明确提示暂不可用", async () => {
    searchMaintenanceDemands.mockResolvedValue(demandPage([demandRow("RAW-9", "XQD-009", {
      return_summary: null, return_summary_error: "summary_unavailable",
    })]));
    listDemandLines.mockResolvedValue({ data: { items: [{
      raw_line_id: "L1", order_raw_id: "RAW-9", order_no: "XQD-009", line_no: 1,
      part_id: 1, pn_std: "PN-AVAILABLE", pn_raw: "PN-AVAILABLE", description: null,
      qty: "5.000", return_qty: "0.000", serial_numbers: null, edited_source: "wbdd",
      manual_override: {}, is_active: true, digest: "d".repeat(64),
    }], return_summary: null, return_summary_error: "summary_unavailable" } });
    render(<MaintenanceDemandsPage />);
    expect(await screen.findByText("摘要暂不可用")).toBeInTheDocument();
    expect(screen.getByText("XQD-009")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看明细" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("摘要暂不可用")).toBeInTheDocument();
    expect(within(dialog).getByText("PN-AVAILABLE")).toBeInTheDocument();
    expect(within(dialog).queryByText(/已收|差额|无退回/)).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();
  });
  it("只读用户在列表和详情看到同一组整单数量，需求剩余、待返旧件和收货差额分开显示", async () => {
    const returnSummary = { source_order_id: "RAW-9", order_no: "XQD-009", project_id: "p1", effective: true,
      demand_qty: "10.000", received_qty: "3.500", pending_qty: "6.500", remaining_qty: "6.500", over_received_qty: "0.000",
      quantity_summary: quantities,
      basis_state: "complete", reason_codes: [], undated_receipt_qty: "0.000" };
    searchMaintenanceDemands.mockResolvedValue(demandPage([demandRow("RAW-9", "XQD-009", { return_summary: returnSummary })]));
    listDemandLines.mockResolvedValue({ data: { items: [], return_summary: returnSummary } });
    render(<MaintenanceDemandsPage />);
    expect(await screen.findByText("已收 3.5 / 下单 10")).toBeInTheDocument();
    expect(screen.getByText("差额 6.5")).toBeInTheDocument();
    expect(screen.getByText("剩余 2.5")).toBeInTheDocument();
    expect(screen.getByText("待返旧件 3")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看明细" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("已收 3.5 / 下单 10")).toBeInTheDocument();
    expect(within(dialog).getByText("差额 6.5")).toBeInTheDocument();
    expect(within(dialog).getByText("剩余 2.5")).toBeInTheDocument();
    expect(within(dialog).getByText("待返旧件 3")).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: /批量修改/ })).not.toBeInTheDocument();
    expect(listDemandLines).toHaveBeenCalledWith("RAW-9");
  });
  it("需求管理权限控制单条、批量新增与明细编辑入口", async () => {
    render(<MaintenanceDemandsPage />);
    await screen.findByText("XQD-009");
    expect(screen.queryByRole("button", { name: "新增手工需求" })).toBeNull();
    expect(screen.queryByRole("button", { name: "批量新增需求" })).toBeNull();
    expect(screen.queryByRole("button", { name: "编辑明细" })).toBeNull();
    cleanup();

    localStorage.setItem("permissions", JSON.stringify({
      action_maintenance_demand_manage: true,
    }));
    render(<MaintenanceDemandsPage />);
    await screen.findByText("XQD-009");
    expect(screen.getByRole("button", { name: "新增手工需求" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "批量新增需求" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "编辑明细" })).toBeTruthy();
  });

  it("全局批量新增入口在部分成功后刷新当前需求列表", async () => {
    localStorage.setItem("permissions", JSON.stringify({
      action_maintenance_demand_manage: true,
    }));
    render(<MaintenanceDemandsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "批量新增需求" }));
    fireEvent.click(screen.getByText("桩全局批量保存"));
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2));
  });

  it("搜索结果按 WBDD 展示各自联系信息，空字段显示 — 并区分无权限", async () => {
    const address = "合成长地址路".repeat(70) + "9号楼";
    searchMaintenanceDemands.mockResolvedValue(demandPage([
      demandRow("RAW-9", "XQD-009", { contact_info_state: "visible",
        receiver_address: address, receiver: "联系人甲", receiver_phone: "010-00123456" }),
      demandRow("RAW-10", "XQD-010", { contact_info_state: "visible",
        receiver_address: "乙市2号", receiver: "联系人乙", receiver_phone: "00123456789" }),
      demandRow("RAW-11", "XQD-011", { contact_info_state: "visible",
        receiver_address: null, receiver: null, receiver_phone: null }),
      demandRow("RAW-12", "XQD-012", { contact_info_state: "restricted",
        receiver_address: null, receiver: null, receiver_phone: null }),
    ]));
    render(<MaintenanceDemandsPage />);
    await screen.findByText("联系人甲");
    const first = within(screen.getByText("XQD-009").closest("tr")!);
    expect(first.getByText(address)).toBeInTheDocument();
    expect(first.getByText("010-00123456")).toBeInTheDocument();
    expect(first.queryByText("联系人乙")).toBeNull();
    const second = within(screen.getByText("XQD-010").closest("tr")!);
    expect(second.getByText("联系人乙")).toBeInTheDocument();
    expect(second.getByText("00123456789")).toBeInTheDocument();
    const empty = within(screen.getByText("XQD-011").closest("tr")!);
    expect(empty.getAllByText("—")).toHaveLength(3);
    expect(empty.queryByText("无权限查看联系信息")).toBeNull();
    const restricted = within(screen.getByText("XQD-012").closest("tr")!);
    expect(restricted.getByText("无权限查看联系信息")).toBeInTheDocument();
    expect(restricted.queryByText("—")).toBeNull();
  });

  it("渲染两个区块，进入页面即拉差异清单与需求单列表", async () => {
    render(<MaintenanceDemandsPage />);

    expect(await screen.findByText("需求单与数据同步")).toBeInTheDocument();
    expect(screen.getByText("氚云快照同步")).toBeInTheDocument();
    expect(screen.getByText("需求单")).toBeInTheDocument();

    await waitFor(() => expect(getWbddMissing).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(1));
    expect(searchMaintenanceDemands.mock.calls[0][0]).toEqual({
      page: 1,
      page_size: 20,
    });

    // 差异清单内容 + 批次信息
    expect(await screen.findByText("XQD-001")).toBeInTheDocument();
    expect(screen.getByText("XQD-002")).toBeInTheDocument();
    expect(screen.getByText(/批次 #7/)).toBeInTheDocument();
    expect(screen.getByText(/上传于 2026-08-19 09:30/)).toBeInTheDocument();
    // 需求单列表
    expect(screen.getByText("XQD-009")).toBeInTheDocument();
  });

  it("差异清单为空时给出说人话的空态", async () => {
    getWbddMissing.mockResolvedValue({
      data: { ...missingPayload, missing_count: 0, missing_orders: [] },
    });
    render(<MaintenanceDemandsPage />);
    expect(await screen.findByText("当前比较范围内没有缺失需求单")).toBeInTheDocument();
  });

  it("勾选差异清单行 → 填原因 → 确认同步 → 刷新清单与列表", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    render(<MaintenanceDemandsPage />);

    await screen.findByText("XQD-001");
    const batchBtn = screen.getByRole("button", { name: /^确认同步/ });
    expect(batchBtn).toBeDisabled();

    // 勾选第一行
    const row = screen.getByText("XQD-001").closest("tr")!;
    fireEvent.click(within(row).getByRole("checkbox"));
    await waitFor(() => expect(batchBtn).toBeEnabled());
    fireEvent.click(batchBtn);

    // 原因必填：空原因时确认按钮不可用
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("button", { name: /确认同步/ })).toBeDisabled();

    await confirmSyncWithReason("氚云侧已删除该单");

    await waitFor(() => expect(reconcileWbdd).toHaveBeenCalledTimes(1));
    expect(reconcileWbdd.mock.calls[0][1]).toMatchObject({
      source_order_ids: ["RAW-1"],
      reason: "氚云侧已删除该单",
    });
    expect(reconcileWbdd.mock.calls[0][1].idempotency_key).toBeTruthy();

    // 成功后差异清单与需求单列表都刷新
    await waitFor(() => expect(getWbddMissing).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2));
    expect(localStorage.getItem(MAINTENANCE_CHANGED_STORAGE_KEY)).toMatch(/^\d+$/);
  });

  it("差异清单支持全选后确认同步", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    render(<MaintenanceDemandsPage />);

    await screen.findByText("XQD-001");
    // 表头全选框
    const table = screen.getByText("XQD-001").closest("table")!;
    fireEvent.click(within(table).getAllByRole("checkbox")[0]);

    fireEvent.click(screen.getByRole("button", { name: /^确认同步/ }));
    await confirmSyncWithReason("整批消失");

    await waitFor(() => expect(reconcileWbdd).toHaveBeenCalledTimes(1));
    expect(reconcileWbdd.mock.calls[0][1].source_order_ids).toEqual([
      "RAW-1",
      "RAW-2",
    ]);
  });

  it("行内作废：填原因 → void-fast 单张 → 刷新", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    render(<MaintenanceDemandsPage />);

    await screen.findByText("XQD-009");
    fireEvent.click(screen.getByRole("button", { name: /^作\s*废$/ }));
    await confirmVoidWithReason("重复导入");

    await waitFor(() => expect(voidFastMaintenanceDemands).toHaveBeenCalledTimes(1));
    expect(voidFastMaintenanceDemands.mock.calls[0][0]).toMatchObject({
      source_order_ids: ["RAW-9"],
      reason: "重复导入",
    });
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2));
  });

  it("作废已提交但列表读回失败时清空旧行，只提示写成功但刷新失败", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    searchMaintenanceDemands
      .mockResolvedValueOnce(demandPage([demandRow("RAW-9", "XQD-009")]))
      .mockRejectedValueOnce(new Error("readback failed"));
    render(<MaintenanceDemandsPage />);

    await screen.findByText("XQD-009");
    fireEvent.click(screen.getByRole("button", { name: /^作\s*废$/ }));
    await confirmVoidWithReason("重复导入");

    expect(await screen.findByText(/已作废 1 张需求单，但页面刷新失败/))
      .toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("XQD-009")).toBeNull());
    expect(screen.queryByText(/已作废 1 张需求单，页面已刷新/)).toBeNull();
  });

  it("作废行灰显并给「恢复」入口；恢复需填原因（后端强制 reason 非空 + admin）", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    localStorage.setItem("role", "admin");
    searchMaintenanceDemands.mockResolvedValue(
      demandPage([demandRow("RAW-9", "XQD-009", { is_voided: true })]),
    );
    render(<MaintenanceDemandsPage />);

    expect(await screen.findByText("已作废")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^作\s*废$/ })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /^恢\s*复$/ }));
    // 弹窗填原因前「确认恢复」不可用
    const confirm = await screen.findByRole("button", { name: /确认恢复/ });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByPlaceholderText(/恢复原因/), {
      target: { value: "误作废，氚云侧单仍然有效" },
    });
    fireEvent.click(confirm);
    await waitFor(() =>
      expect(restoreMaintenanceDemand).toHaveBeenCalledWith(
        "RAW-9",
        "误作废，氚云侧单仍然有效",
      ));
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2));
  });

  it("恢复已提交但列表读回失败时清空旧作废行并明确提示", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    localStorage.setItem("role", "admin");
    searchMaintenanceDemands
      .mockResolvedValueOnce(
        demandPage([demandRow("RAW-9", "XQD-009", { is_voided: true })]),
      )
      .mockRejectedValueOnce(new Error("readback failed"));
    render(<MaintenanceDemandsPage />);

    await screen.findByText("已作废");
    fireEvent.click(screen.getByRole("button", { name: /^恢\s*复$/ }));
    fireEvent.change(screen.getByPlaceholderText(/恢复原因/), {
      target: { value: "误作废" },
    });
    fireEvent.click(screen.getByRole("button", { name: /确认恢复/ }));

    expect(await screen.findByText(/已恢复需求单 XQD-009，但页面刷新失败/))
      .toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("XQD-009")).toBeNull());
    expect(screen.queryByText(/已恢复需求单 XQD-009，页面已刷新/)).toBeNull();
  });

  it("非 admin 看不到「恢复」入口（后端 require_admin，给了也只会 403）", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    localStorage.setItem("role", "user");
    searchMaintenanceDemands.mockResolvedValue(
      demandPage([demandRow("RAW-9", "XQD-009", { is_voided: true })]),
    );
    render(<MaintenanceDemandsPage />);

    expect(await screen.findByText("已作废")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^恢\s*复$/ })).toBeNull();
  });

  it("「含已作废」开关触发 include_voided=true 的重新查询", async () => {
    render(<MaintenanceDemandsPage />);
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(1));
    expect(searchMaintenanceDemands.mock.calls[0][0]).not.toHaveProperty("include_voided");

    fireEvent.click(screen.getByRole("switch"));
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2));
    expect(lastArg(searchMaintenanceDemands)).toEqual({
      page: 1,
      page_size: 20,
      include_voided: true,
    });
  });

  it("较早的查询晚到时不能覆盖最新筛选结果", async () => {
    let resolveOld!: (value: unknown) => void;
    searchMaintenanceDemands
      .mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }))
      .mockResolvedValueOnce(demandPage([demandRow("RAW-NEW", "XQD-NEW")]));
    render(<MaintenanceDemandsPage />);

    fireEvent.click(screen.getByRole("switch"));
    expect(await screen.findByText("XQD-NEW")).toBeInTheDocument();
    await act(async () => {
      resolveOld(demandPage([demandRow("RAW-OLD", "XQD-OLD")]));
    });
    expect(screen.getByText("XQD-NEW")).toBeInTheDocument();
    expect(screen.queryByText("XQD-OLD")).toBeNull();
  });

  it("上传氚云快照成功后同时刷新差异清单与需求单列表", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    const { container } = render(<MaintenanceDemandsPage />);
    await waitFor(() => expect(getWbddMissing).toHaveBeenCalledTimes(1));

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, {
      target: {
        files: [new File(["xlsx"], "wbdd.xlsx", { type: "application/vnd.ms-excel" })],
      },
    });

    await waitFor(() => expect(uploadWbdd).toHaveBeenCalledTimes(1));
    expect(uploadWbdd.mock.calls[0][1]).toBeTruthy(); // 幂等键
    await waitFor(() => expect(getWbddMissing).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2));
  });

  it("只有缺失明细也在上传提示中告知，不要求同时存在缺失整单", async () => {

    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    uploadWbdd.mockResolvedValueOnce({ data: {
      batch_id: 8, import_mode: "upsert",
      snapshot_diff: { missing_orders: 0, missing_lines: 2, sample_order_nos: [], window: null },
    } });
    const { container } = render(<MaintenanceDemandsPage />);
    await screen.findByText("XQD-009");
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [new File(["xlsx"], "missing-lines.xlsx")] },
    });

    expect(await screen.findByText(/快照已同步（批次 #8）.*2 行缺失明细.*请核对/)).toBeInTheDocument();
    expect(screen.getByText("缺失明细 2 行")).toBeInTheDocument();
  });

  it("区分匹配、实际变更、无变化和保护；刷新失败仍保留本批回执", async () => {

    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    uploadWbdd.mockResolvedValueOnce({ data: {
      batch_id: 8, import_mode: "upsert", fact_rows_inserted: 1,
      fact_rows_updated: 5, fact_rows_skipped: 0,
      fact_rows_semantic_updated: 2, fact_rows_unchanged: 3,
      fact_rows_protected: 2, protected_field_counts: { qty: 2 },
      fact_rows_legacy_review: 1,
      snapshot_diff: { missing_orders: 0, missing_lines: 0, sample_order_nos: [], window: null },
    } });
    searchMaintenanceDemands
      .mockResolvedValueOnce(demandPage([demandRow("RAW-9", "XQD-009")]))
      .mockRejectedValueOnce(new Error("readback failed"));
    const { container } = render(<MaintenanceDemandsPage />);
    await screen.findByText("XQD-009");
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [new File(["xlsx"], "feedback.xlsx")] },
    });

    expect(await screen.findByText(/快照已同步（批次 #8）.*但页面刷新失败/)).toBeInTheDocument();
    for (const text of ["新增 1 行", "匹配已有 5 行", "实际变更 2 行", "无变化 3 行",
      "人工保护 2 行", "历史保护待核对 1 行", "需求数量 2 行"]) {
      expect(screen.getByText(text)).toBeInTheDocument();
    }
    expect(screen.getByText(/人工保护与实际变更或无变化可出现在同一行/)).toBeInTheDocument();
    expect(screen.queryByText("快照上传失败")).toBeNull();
    expect(uploadWbdd).toHaveBeenCalledTimes(1);
  });

  it("地址冲突显示单号和数据行，列表刷新失败也保留上传回执", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    const warning = "需求单 WBDD-合成001（数据行 1、2）：同单填写了不同的非空地址，该单原地址保留，其他合法字段照常处理";
    uploadWbdd.mockResolvedValueOnce({ data: {
      batch_id: 8,
      address_report: { mode: "upsert", set: 1, keep: 2, clear: 1, conflict: 1,
        warnings: [{ order_no: "WBDD-合成001", data_rows: [1, 2], message: warning }] },
    } });
    searchMaintenanceDemands
      .mockResolvedValueOnce(demandPage([demandRow("RAW-9", "XQD-009")]))
      .mockRejectedValueOnce(new Error("readback failed"));
    const { container } = render(<MaintenanceDemandsPage />);
    await screen.findByText("XQD-009");
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [new File(["xlsx"], "conflict.xlsx")] },
    });
    expect(await screen.findByText(warning)).toBeInTheDocument();
    expect(screen.getByText("地址处理：填写 1 张，未提供或保留 2 张，清空 1 张，冲突 1 张"))
      .toBeInTheDocument();
    expect(screen.getByText("数据行从表头后的第 1 行开始计数。"))
      .toBeInTheDocument();
    await screen.findByText(/快照已同步（批次 #8）.*但页面刷新失败/);
    expect(screen.getByText(warning)).toBeInTheDocument();
  });

  it("新上传失败时不把上一批地址回执显示为本次结果", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    uploadWbdd.mockResolvedValueOnce({ data: {
      batch_id: 8,
      address_report: { mode: "upsert", set: 1, keep: 0, clear: 0, conflict: 0, warnings: [] },
    } }).mockRejectedValueOnce(new Error("second upload failed"));
    const { container } = render(<MaintenanceDemandsPage />);
    await screen.findByText("XQD-009");
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [new File(["xlsx"], "first.xlsx")] },
    });
    expect(await screen.findByText(/地址处理：填写 1 张/)).toBeInTheDocument();
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2));
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [new File(["xlsx2"], "second.xlsx")] },
    });
    await screen.findByText("快照上传失败");
    expect(screen.getByText("快照上传失败").closest('[role="alert"]')).not.toBeNull();
    expect(screen.queryByText(/地址处理：填写 1 张/)).toBeNull();
  });

  it("快照已同步但需求单读回失败时清空旧列表，不误报上传失败", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    searchMaintenanceDemands
      .mockResolvedValueOnce(demandPage([demandRow("RAW-9", "XQD-009")]))
      .mockRejectedValueOnce(new Error("readback failed"));
    const { container } = render(<MaintenanceDemandsPage />);
    await screen.findByText("XQD-009");
    fireEvent.change(container.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [new File(["xlsx"], "wbdd.xlsx")] },
    });

    expect(await screen.findByText(/快照已同步（批次 #8）.*但页面刷新失败/))
      .toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("XQD-009")).toBeNull());
    expect(screen.queryByText("快照上传失败")).toBeNull();
  });

  it("上传期间切换筛选，成功后按最新筛选刷新", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    let resolveUpload!: (value: unknown) => void;
    uploadWbdd.mockImplementationOnce(() => new Promise((resolve) => { resolveUpload = resolve; }));
    const { container } = render(<MaintenanceDemandsPage />);
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(1));
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(["xlsx"], "wbdd.xlsx")] },
    });
    await waitFor(() => expect(uploadWbdd).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole("switch"));
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2));
    await act(async () => {
      resolveUpload({
        data: { batch_id: 8, snapshot_diff: { missing_orders: 0 } },
      });
    });

    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(3));
    expect(lastArg(searchMaintenanceDemands)).toMatchObject({
      page: 1,
      include_voided: true,
    });
  });

  it("重算忙后重传同一文件复用原幂等键，允许后端补跑成本", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    uploadWbdd
      .mockRejectedValueOnce({
        response: { data: { detail: { code: "recompute_busy", message: "成本重算进行中" } } },
      })
      .mockResolvedValueOnce({
        data: { batch_id: 8, replayed: true, snapshot_diff: { missing_orders: 0 } },
      });
    const { container } = render(<MaintenanceDemandsPage />);
    await waitFor(() => expect(getWbddMissing).toHaveBeenCalledTimes(1));
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["xlsx"], "wbdd.xlsx", {
      type: "application/vnd.ms-excel",
      lastModified: 1234,
    });

    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() => expect(uploadWbdd).toHaveBeenCalledTimes(1));
    const retryInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(retryInput, { target: { files: [file] } });
    await waitFor(() => expect(uploadWbdd).toHaveBeenCalledTimes(2));

    expect(uploadWbdd.mock.calls[1][1]).toBe(uploadWbdd.mock.calls[0][1]);
    await waitFor(() => expect(searchMaintenanceDemands).toHaveBeenCalledTimes(2));
  });

  it("浏览器缺少 crypto.randomUUID 时仍会上传 WBDD 并生成幂等键", async () => {
    localStorage.setItem("permissions", JSON.stringify(BOTH_PERMS));
    vi.stubGlobal("crypto", undefined);
    const { container } = render(<MaintenanceDemandsPage />);
    await waitFor(() => expect(getWbddMissing).toHaveBeenCalledTimes(1));

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, {
      target: {
        files: [new File(["xlsx"], "wbdd.xlsx", { type: "application/vnd.ms-excel" })],
      },
    });

    await waitFor(() => expect(uploadWbdd).toHaveBeenCalledTimes(1));
    expect(uploadWbdd.mock.calls[0][1]).toMatch(/^wbdd-upload-\d+-[0-9a-f]+$/);
  });

  it("无动作权限时隐藏上传与作废入口", async () => {
    render(<MaintenanceDemandsPage />);
    await screen.findByText("XQD-001");
    await screen.findByText("XQD-009");

    expect(screen.queryByRole("button", { name: /上传氚云需求单快照/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^确认同步/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^作\s*废$/ })).toBeNull();
    // 无作废权限时差异清单也不给勾选框
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
  });
});
