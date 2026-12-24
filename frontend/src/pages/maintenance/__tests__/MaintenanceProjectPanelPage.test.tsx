import { COLORS } from "../../../theme";
import { quantities } from "../../../test/maintenanceQuantities";
import { cleanupAntd, renderWithoutMotion as render } from "../../../test/antdRender";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MAINTENANCE_CHANGED_STORAGE_KEY } from "../../../utils/maintenanceRefresh";

const getQuantityReview = vi.fn();
const getProjectReturnSheet = vi.fn();
const getBoardProject = vi.fn();
const searchBoardProjects = vi.fn();
const getBoardProjectOrders = vi.fn();
const getBoardOrderLines = vi.fn();
const getMaintenanceProject = vi.fn();
const updateMaintenanceProject = vi.fn();
const listMaintenanceSourceOrders = vi.fn();
const assignMaintenanceSourceOrders = vi.fn();
const downloadProjectMaster = vi.fn();
const validateProjectMaster = vi.fn();
const applyProjectMaster = vi.fn();
const getCollectionPlan = vi.fn();
const listProjectExpenseRows = vi.fn();
const listProjectPartsRows = vi.fn();
const getMaintenanceProjectWorkspace = vi.fn();
const searchMaintenanceManagerAccounts = vi.fn();
const searchSiteIssues = vi.fn();
const searchMaintenanceReturnObligations = vi.fn();
const searchMaintenanceBadReturns = vi.fn();
const getProjectProcurement = vi.fn();

vi.mock("../../../api/maintenanceSourceCancelCascade", () => ({
  listSourceCancellations: async () => ({ data: { items: [], total: 0, page: 1, page_size: 10 } }),
  getSourceCancellation: vi.fn(),
  confirmSourceCancellation: vi.fn(),
}));

vi.mock("../../../api/maintenanceBossBoard", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "../../../api/maintenanceBossBoard",
  );
  return {
    ...actual,
    getProjectReturnSheet: (...a: unknown[]) => getProjectReturnSheet(...a),
    getQuantityReview: (...a: unknown[]) => getQuantityReview(...a),
    getBoardProject: (...a: unknown[]) => getBoardProject(...a),
    searchBoardProjects: (...a: unknown[]) => searchBoardProjects(...a),
    getBoardProjectOrders: (...a: unknown[]) => getBoardProjectOrders(...a),
    getBoardOrderLines: (...a: unknown[]) => getBoardOrderLines(...a),
  };
});
vi.mock("../../../api/maintenanceProjects", () => ({
  getMaintenanceProject: (...a: unknown[]) => getMaintenanceProject(...a),
  updateMaintenanceProject: (...a: unknown[]) => updateMaintenanceProject(...a),
}));
vi.mock("../../../api/maintenanceRowFilters", async () => ({
  ...await vi.importActual<Record<string, unknown>>("../../../api/maintenanceRowFilters"),
  getMaintenanceRowFields: vi.fn().mockResolvedValue({
    fields: [], amount_filter_allowed: false,
  }),
}));
vi.mock("../../../api/maintenanceSourceAssignments", () => ({
  listMaintenanceSourceOrders: (...a: unknown[]) => listMaintenanceSourceOrders(...a),
  assignMaintenanceSourceOrders: (...a: unknown[]) => assignMaintenanceSourceOrders(...a),
}));
vi.mock("../../../api/maintenanceWorkbooks", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "../../../api/maintenanceWorkbooks",
  );
  return {
    ...actual,
    downloadProjectMaster: (...a: unknown[]) => downloadProjectMaster(...a),
    getCollectionPlan: (...a: unknown[]) => getCollectionPlan(...a),
    listProjectExpenseRows: (...a: unknown[]) => listProjectExpenseRows(...a),
    listProjectPartsRows: (...a: unknown[]) => listProjectPartsRows(...a),
    validateProjectMaster: (...a: unknown[]) => validateProjectMaster(...a),
    applyProjectMaster: (...a: unknown[]) => applyProjectMaster(...a),
    saveBlob: vi.fn(),
  };
});
vi.mock("../../../api/maintenanceOperations", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "../../../api/maintenanceOperations",
  );
  return {
    ...actual,
    listMaintenancePartCategories: async () => ({ data: { categories: [] } }),
    getMaintenanceProjectWorkspace: (...a: unknown[]) => getMaintenanceProjectWorkspace(...a),
    searchMaintenanceManagerAccounts: (...a: unknown[]) =>
      searchMaintenanceManagerAccounts(...a),
    searchSiteIssues: (...a: unknown[]) => searchSiteIssues(...a),
    // v1.36 挂载的领用工作台（SiteIssueWorkflowPanel）拉取候选与适配器状态：空态
    searchSiteIssueCandidates: vi.fn().mockResolvedValue({
      data: {
        rows: [], total: 0, page: 1, page_size: 50,
        adapter: { key: "test", state: "synthetic_ready", production_ready: true },
      },
    }),
    searchMaintenanceReturnObligations: (...a: unknown[]) =>
      searchMaintenanceReturnObligations(...a),
    searchMaintenanceBadReturns: (...a: unknown[]) => searchMaintenanceBadReturns(...a),
    // 返还收货台账（2026-09-11）：面板挂载即拉汇总与列表，测试给空态即可
    getReturnReceiptDemands: (...a: unknown[]) => getBoardProjectOrders(...a),
    getReturnReceiptSummary: vi.fn().mockResolvedValue({
      data: { project_id: "p", project_total_qty: "0.000", unassigned_qty: "0.000", by_demand: [] },
    }),
    searchReturnReceipts: vi.fn().mockResolvedValue({
      data: { total: 0, page: 1, page_size: 50, items: [] },
    }),
    getReturnReceiptAudit: vi.fn().mockResolvedValue({ data: { receipt_id: "r", items: [] } }),
  };
});
vi.mock("../../../api/maintenanceProjectProcurement", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "../../../api/maintenanceProjectProcurement",
  );
  return {
    ...actual,
    getProjectProcurement: (...a: unknown[]) => getProjectProcurement(...a),
  };
});
vi.mock("../panel/MaintenanceProjectAnalyticsContext", () => ({
  default: ({ projectId, analyticsReturn }: { projectId: string; analyticsReturn: string | null }) => (
    <div data-testid="project-analytics-context" data-project-id={projectId}>
      {analyticsReturn ?? "无分析来源"}
    </div>
  ),
}));

import MaintenanceProjectPanelPage from "../MaintenanceProjectPanelPage";

const stat = <T,>(value: T) => ({ state: "ready" as const, value, as_of: null });
const notImported = () => ({ state: "not_imported" as const, value: null, as_of: null });

const projectRow = {
  project_id: "p1", project_code: "合成项目A", display_name: "合成项目A",
  lifecycle: "ongoing", is_archived: false,
  contract_nos: ["XSDD-1", "XSDD-2"], project_manager: "李经理",
  salesperson: "王销售",
  contract_amount_inc_tax: stat("1000.00"),
  known_apply_cost_ex_tax: stat("500.00"), procured_qty: stat("1.000"),
  collection_preview_inc_tax: stat("100.00"), cost_ratio_pct: stat("50.0"),
  card_status: "normal" as const, has_activity_in_window: true,
  pre_delivery_order_count: 0, orders_ytd: stat(1), lines_ytd: stat(1),
  known_apply_cost_inc_tax: stat({
    actual_amount: "565.00", estimated_amount: "0", known_amount: "565.00",
    missing_lines: 0, coverage_pct: 100, quality: "actual_only" as const,
  }),
  shipped_qty: notImported(), returned_good_qty: notImported(),
  returned_bad_qty: notImported(),
};

const orderRow = {
  source_order_id: "RAW-1", order_no: "WBDD-1", order_date: "2026-07-15",
  data_status: "已生效", project_raw: "合成项目A", is_pre_delivery: false,
  line_count: 2, known_apply_cost_inc_tax: projectRow.known_apply_cost_inc_tax,
  self_report: { head_demand_qty: "3", head_purchase_qty: "2",
                 head_shipped_qty: "2", head_returned_qty: "1" },
  facts: { shipped_qty: notImported(), returned_good_qty: notImported(),
           returned_bad_qty: notImported() },
  facts_scope: "project" as const,
};

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  getBoardProject.mockResolvedValue({ data: projectRow });
  searchBoardProjects.mockResolvedValue({ data: { rows: [], total: 0 } });
  // 与后端真实契约同形（MaintenanceProjectOverview = {project: {...}}）——旧 mock 的
  // 扁平形状曾掩盖「按 UUID 搜卡墙永远搜不到」的取数缺陷（2026-08-17 生产实发）。
  getMaintenanceProject.mockResolvedValue({
    data: {
      project: {
        project_id: "p1", project_code: "合成项目A", display_name: "合成项目A",
        project_manager_id: null, lifecycle_status: "ongoing",
        is_active: true, version: 1,
      },
    },
  });
  getBoardProjectOrders.mockResolvedValue({ data: { rows: [orderRow], total: 1 } });
  getBoardOrderLines.mockResolvedValue({ data: { rows: [], total: 0 } });
  listMaintenanceSourceOrders.mockResolvedValue({ data: { rows: [] } });
  searchMaintenanceManagerAccounts.mockResolvedValue({ data: { rows: [] } });
  updateMaintenanceProject.mockResolvedValue({ data: {} });
  listProjectExpenseRows.mockResolvedValue({ rows: [], total: 0 });
  listProjectPartsRows.mockResolvedValue({ rows: [], total: 0, sheet: "03_备件订单" });
  getProjectProcurement.mockResolvedValue({
    data: { project_id: "p1", purchases: [], total: 0, page: 1, page_size: 10 },
  });
  getCollectionPlan.mockResolvedValue({ rows: [], total: 0 });
  getMaintenanceProjectWorkspace.mockResolvedValue({
    data: {
      project: { metrics: {
        received_amount: 100,
        total_contract_amount: 1000,
        collection_progress_pct: 10,
      } },
      collection_snapshots: { rows: [], total: 0, page: 1, page_size: 100 },
    },
  });
  searchSiteIssues.mockResolvedValue({
    data: { project_id: "p1", rows: [], total: 0, page: 1, page_size: 100 },
  });
  searchMaintenanceReturnObligations.mockResolvedValue({
    data: { project_id: "p1", rows: [], total: 0, page: 1, page_size: 200 },
  });
  searchMaintenanceBadReturns.mockResolvedValue({
    data: { project_id: "p1", rows: [], total: 0, page: 1, page_size: 100 },
  });
  validateProjectMaster.mockResolvedValue({
    expense_updates: 1,
    will_void_rows: [],
    will_reassign_orders: [],
  });
  applyProjectMaster.mockResolvedValue({ expense_updates: 1 });
});

describe("免返标注", () => {
  const allowEdit = () => localStorage.setItem("permissions", JSON.stringify({
    page_maintenance: true, data_profit: true, action_maintenance_project_manage: true,
  }));
  const noteProject = (note: string | null = "原提醒", id = "p1") => ({ data: { project: {
    project_id: id, project_code: id, display_name: id,
    is_active: true, version: 2, no_return_note: note,
  } } });
  it("在基础信息显示多行纯文本，并从该区域打开同一个编辑弹窗", async () => {
    localStorage.setItem("permissions", JSON.stringify({
      page_maintenance: true, data_profit: true, action_maintenance_project_manage: true,
    }));
    getMaintenanceProject.mockResolvedValue({ data: { project: {
      project_id: "p1", project_code: "合成项目A", display_name: "合成项目A",
      is_active: true, version: 2, no_return_note: "硬盘免返\n<b>其他按合同</b>",
    } } });
    renderPanel();
    expect(await screen.findByText("硬盘免返 <b>其他按合同</b>")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "编辑免返标注" }));
    const dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    expect(within(dialog).getByRole("textbox", { name: "免返标注" }))
      .toHaveValue("硬盘免返\n<b>其他按合同</b>");
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
  });

  it("保存后读回纯文本，清空显式提交null；未触碰不提交标注", async () => {
    allowEdit();
    let note: string | null = "原提醒";
    getMaintenanceProject.mockImplementation(async () => noteProject(note));
    updateMaintenanceProject.mockImplementation(async (_, body) => {
      if (Object.prototype.hasOwnProperty.call(body, "no_return_note")) note = body.no_return_note;
      return { data: {} };
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑免返标注" }));
    let dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "免返标注" }), {
      target: { value: "硬盘免返\n<img src=x onerror=alert(1)>" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByText("硬盘免返 <img src=x onerror=alert(1)>")).toBeVisible();
    expect(screen.getByText("硬盘免返 <img src=x onerror=alert(1)>").querySelector("img")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "编辑免返标注" }));
    dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "免返标注" }), { target: { value: "  " } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenLastCalledWith("p1", expect.objectContaining({ no_return_note: null })));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByText("未标注")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "编辑免返标注" }));
    dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "免返标注" }), { target: { value: "未保存草稿" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /取 消|Cancel/i }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "编辑免返标注" }));
    dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("textbox", { name: "免返标注" })).toHaveValue("");
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(updateMaintenanceProject.mock.calls[2][1]).not.toHaveProperty("no_return_note");
  });

  it.each(["page_maintenance", "data_profit", "action_maintenance_project_manage"])(
    "缺少%s时只读标注", async (missing) => {
      localStorage.setItem("permissions", JSON.stringify({
        page_maintenance: true, data_profit: true, action_maintenance_project_manage: true, [missing]: false,
      }));
      getMaintenanceProject.mockResolvedValue(noteProject());
      renderPanel();
      expect(await screen.findByText("原提醒")).toBeVisible();
      expect(screen.queryByRole("button", { name: "编辑免返标注" })).toBeNull();
      expect(screen.getByRole("button", { name: /编辑基本信息/ })).toBeDisabled();
    },
  );

  it("中文组合输入保留原文，2001字符拒绝且2000个emoji可提交", async () => {
    allowEdit();
    getMaintenanceProject.mockResolvedValue(noteProject());
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑免返标注" }));
    const dialog = await screen.findByRole("dialog");
    const input = within(dialog).getByRole("textbox", { name: "免返标注" });
    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: "硬盘按合同免返" } });
    fireEvent.compositionEnd(input);
    expect(input).toHaveValue("硬盘按合同免返");
    fireEvent.change(input, { target: { value: "中".repeat(2001) } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    expect(await within(dialog).findByText("免返标注最多 2000 个字符")).toBeVisible();
    expect(updateMaintenanceProject).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "😀".repeat(2000) } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledWith("p1", expect.objectContaining({ no_return_note: "😀".repeat(2000) })));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it.each([403, 409])("保存遇%s保留草稿且不报告成功", async (status) => {
    allowEdit();
    getMaintenanceProject.mockResolvedValue(noteProject());
    updateMaintenanceProject.mockRejectedValue({ response: { status, data: { detail: "请刷新权限或版本后重试" } } });

    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑免返标注" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "免返标注" }), { target: { value: "冲突草稿" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    expect(await screen.findByText("请刷新权限或版本后重试")).toBeVisible();
    expect(within(dialog).getByRole("textbox", { name: "免返标注" })).toHaveValue("冲突草稿");
    expect(document.querySelector(".ant-message-success")).toBeNull();
  });

  it("保存已写入但回读失败时提示刷新失败并失效旧标注", async () => {
    allowEdit();
    getMaintenanceProject.mockResolvedValue(noteProject());
    updateMaintenanceProject.mockImplementation(async () => {
      getMaintenanceProject.mockRejectedValue(new Error("读回失败"));
      return { data: {} };
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑免返标注" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "免返标注" }), { target: { value: "新提醒" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    expect(await screen.findByText("已保存，但页面刷新失败，请重试。")).toBeVisible();
    expect(screen.queryByText("原提醒")).toBeNull();
  });

  it("PATCH成功后刷新回调拒绝仍报告已保存，不能误报保存失败", async () => {
    allowEdit();
    getMaintenanceProject.mockResolvedValue(noteProject());
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑免返标注" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "免返标注" }), { target: { value: "已提交提醒" } });
    const originalDispatch = window.dispatchEvent.bind(window);
    const notify = vi.spyOn(window, "dispatchEvent").mockImplementation((event) => {
      if (event.type === "maintenance-data-changed") throw new Error("合成刷新通知故障");
      return originalDispatch(event);
    });
    try {
      fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
      expect(await screen.findByText("已保存，但页面刷新失败，请重试。")).toBeVisible();
      expect(updateMaintenanceProject).toHaveBeenCalledTimes(1);
      expect(screen.queryByText("保存失败")).toBeNull();
    } finally {
      notify.mockRestore();
    }
  });

  it("切换项目后编辑弹窗的旧响应不能串入新项目", async () => {
    allowEdit();
    let resolveOld!: (value: ReturnType<typeof noteProject>) => void;
    getMaintenanceProject.mockImplementation(async (id) => noteProject(id === "p1" ? "甲提醒" : "乙提醒", id));
    renderPanel(true);
    expect(await screen.findByText("甲提醒")).toBeVisible();
    getMaintenanceProject.mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
    fireEvent.click(screen.getByRole("button", { name: "编辑免返标注" }));
    fireEvent.click(screen.getByRole("link", { name: "切到项目B" }));
    expect(await screen.findByText("乙提醒")).toBeVisible();
    await act(async () => resolveOld(noteProject("旧甲草稿")));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("旧甲草稿")).toBeNull();
  });
});

describe("项目备注", () => {
  const allowEdit = () => localStorage.setItem("permissions", JSON.stringify({
    page_maintenance: true, data_profit: true, action_maintenance_project_manage: true,
  }));
  const noteProject = (note: string | null = "原项目备注", id = "p1") => ({ data: { project: {
    project_id: id, project_code: id, display_name: id,
    is_active: true, version: 3, project_note: note, no_return_note: "独立免返提醒",
  } } });

  it("与免返标注分别显示多行纯文本，编辑后只提交项目备注", async () => {
    allowEdit();
    let note: string | null = "项目经历\n<b>只作标记</b>";
    getMaintenanceProject.mockImplementation(async () => noteProject(note));
    updateMaintenanceProject.mockImplementation(async (_, body) => {
      if (Object.prototype.hasOwnProperty.call(body, "project_note")) note = body.project_note;
      return { data: {} };
    });
    renderPanel();
    expect(await screen.findByText("项目经历 <b>只作标记</b>")).toBeVisible();
    expect(screen.getByText("独立免返提醒")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "编辑项目备注" }));
    const dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    const input = within(dialog).getByRole("textbox", { name: "项目备注" });
    expect(input).toHaveValue("项目经历\n<b>只作标记</b>");
    fireEvent.change(input, { target: { value: "自由备注\n<img src=x onerror=alert(1)>" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(updateMaintenanceProject).toHaveBeenCalledWith("p1", expect.objectContaining({
      version: 3, project_note: "自由备注\n<img src=x onerror=alert(1)>",
    }));
    expect(updateMaintenanceProject.mock.calls[0][1]).not.toHaveProperty("no_return_note");
    const rendered = await screen.findByText("自由备注 <img src=x onerror=alert(1)>");
    expect(rendered.querySelector("img")).toBeNull();
    expect(screen.getByText("独立免返提醒")).toBeVisible();
  });

  it("清空项目备注提交null；只编辑免返标注不提交项目备注且仍允许2000字符", async () => {
    allowEdit();
    getMaintenanceProject.mockResolvedValue(noteProject());
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑项目备注" }));
    let dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "项目备注" }), { target: { value: " \n " } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledWith("p1", expect.objectContaining({ project_note: null })));
    expect(updateMaintenanceProject.mock.calls[0][1]).not.toHaveProperty("no_return_note");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "编辑免返标注" }));
    dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "免返标注" }), { target: { value: "免".repeat(2000) } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledTimes(2));
    expect(updateMaintenanceProject.mock.calls[1][1]).toHaveProperty("no_return_note", "免".repeat(2000));
    expect(updateMaintenanceProject.mock.calls[1][1]).not.toHaveProperty("project_note");
  });

  it("中文组合输入不截断，501字符拒绝且500个emoji可提交", async () => {
    allowEdit();
    getMaintenanceProject.mockResolvedValue(noteProject());
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑项目备注" }));
    const dialog = await screen.findByRole("dialog");
    const input = within(dialog).getByRole("textbox", { name: "项目备注" });
    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: "项目曾经更换联系人" } });
    fireEvent.compositionEnd(input);
    expect(input).toHaveValue("项目曾经更换联系人");
    fireEvent.change(input, { target: { value: "中".repeat(501) } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(within(dialog).getByText("项目备注最多 500 个字符")).toBeVisible());
    expect(input).toHaveValue("中".repeat(501));
    expect(updateMaintenanceProject).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "😀".repeat(500) } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledWith("p1", expect.objectContaining({ project_note: "😀".repeat(500) })));
  });

  it.each([401, 403, 409])("保存遇%s保留项目备注草稿，不报告成功", async (status) => {
    allowEdit();
    getMaintenanceProject.mockResolvedValue(noteProject());
    updateMaintenanceProject.mockRejectedValue({ response: { status, data: { detail: "项目备注未保存，请核对权限或版本" } } });

    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑项目备注" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "项目备注" }), { target: { value: "冲突后保留的备注" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    expect(await screen.findByText("项目备注未保存，请核对权限或版本")).toBeVisible();
    expect(within(dialog).getByRole("textbox", { name: "项目备注" })).toHaveValue("冲突后保留的备注");
    expect(document.querySelector(".ant-message-success")).toBeNull();
  });

  it.each(["page_maintenance", "data_profit", "action_maintenance_project_manage"])(
    "缺少%s时只读项目备注", async (missing) => {
      localStorage.setItem("permissions", JSON.stringify({
        page_maintenance: true, data_profit: true, action_maintenance_project_manage: true, [missing]: false,
      }));
      getMaintenanceProject.mockResolvedValue(noteProject());
      renderPanel();
      expect(await screen.findByText("原项目备注")).toBeVisible();
      expect(screen.queryByRole("button", { name: "编辑项目备注" })).toBeNull();
      expect(screen.getByRole("button", { name: /编辑基本信息/ })).toBeDisabled();
    },
  );

  it("取消后重开从数据库读回项目备注，不沿用未保存草稿", async () => {
    allowEdit();
    getMaintenanceProject.mockResolvedValue(noteProject());
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑项目备注" }));
    let dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "项目备注" }), { target: { value: "已取消草稿" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /取 消|Cancel/i }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "编辑项目备注" }));
    dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("textbox", { name: "项目备注" })).toHaveValue("原项目备注");
    expect(updateMaintenanceProject).not.toHaveBeenCalled();
  });

  it("项目备注已写入但刷新失败时失效旧快照", async () => {
    allowEdit();
    getMaintenanceProject.mockResolvedValue(noteProject());
    updateMaintenanceProject.mockImplementation(async () => {
      getMaintenanceProject.mockRejectedValue(new Error("读回失败"));
      return { data: {} };
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "编辑项目备注" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "项目备注" }), { target: { value: "新的项目备注" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    expect(await screen.findByText("已保存，但页面刷新失败，请重试。")).toBeVisible();
    expect(screen.queryByText("原项目备注")).toBeNull();
  });

  it("切换项目后旧项目备注的晚到编辑响应不能进入新项目", async () => {
    allowEdit();
    let resolveOld!: (value: ReturnType<typeof noteProject>) => void;
    getMaintenanceProject.mockImplementation(async (id) => noteProject(id === "p1" ? "甲项目备注" : "乙项目备注", id));
    renderPanel(true);
    expect(await screen.findByText("甲项目备注")).toBeVisible();
    getMaintenanceProject.mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
    fireEvent.click(screen.getByRole("button", { name: "编辑项目备注" }));
    fireEvent.click(screen.getByRole("link", { name: "切到项目B" }));
    expect(await screen.findByText("乙项目备注")).toBeVisible();
    await act(async () => resolveOld(noteProject("旧甲项目草稿")));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("旧甲项目草稿")).toBeNull();
  });
});

afterEach(async () => {
  await cleanupAntd();
  vi.restoreAllMocks();
});

function renderPanel(withProjectSwitcher = false) {
  return render(
    <MemoryRouter initialEntries={["/maintenance/projects/p1"]}>
      {withProjectSwitcher ? (
        <Link to="/maintenance/projects/p2">切到项目B</Link>
      ) : null}
      <Routes>
        <Route path="/maintenance/projects/:projectId"
               element={<MaintenanceProjectPanelPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("项目面板", () => {
  it("未入展示板的停用稳定项目不盲调单卡接口，仍展示稳定详情", async () => {
    getMaintenanceProject.mockResolvedValue({ data: { project: {
      project_id: "p1", project_code: "合成项目A", display_name: "合成项目A",
      lifecycle_status: "ended", is_active: false, version: 1,
    } } });
    getBoardProject.mockRejectedValue({ response: { status: 404 } });
    renderPanel();
    expect(await screen.findByRole("heading", { name: "合成项目A" })).toBeInTheDocument();
    expect(searchBoardProjects).toHaveBeenCalledWith({
      q: "合成项目A", page: 1, page_size: 200, lifecycle: "all", business_type: "all",
    });
    expect(getBoardProject).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("停用且仍带单的项目遍历候选分页并严格匹配稳定 ID，保留聚合财务", async () => {
    getMaintenanceProject.mockResolvedValue({ data: { project: {
      project_id: "p1", project_code: "合成项目A", display_name: "合成项目A",
      lifecycle_status: "ended", is_active: false, version: 1,
    } } });
    const other = { ...projectRow, project_id: "other", contract_amount_inc_tax: stat("999.00") };
    searchBoardProjects
      .mockResolvedValueOnce({ data: { rows: Array(200).fill(other), total: 201 } })
      .mockResolvedValueOnce({ data: { rows: [{ ...projectRow, is_archived: true }], total: 201 } });
    renderPanel();
    await waitFor(() => expect(screen.getByTestId("panel-health-band").textContent?.replace(/,/g, ""))
      .toContain("1000.00"));
    expect(searchBoardProjects).toHaveBeenNthCalledWith(2, {
      q: "合成项目A", page: 2, page_size: 200, lifecycle: "all", business_type: "all",
    });
    expect(getBoardProject).not.toHaveBeenCalled();
    expect(screen.getByText("已归档")).toBeInTheDocument();
    expect(screen.getByTestId("panel-health-band").textContent).not.toContain("999.00");
  });

  it("切换项目后停用项目的旧搜索响应不能继续翻页或回写", async () => {
    let resolveSearch!: (value: unknown) => void;
    searchBoardProjects.mockImplementationOnce(() => new Promise((resolve) => { resolveSearch = resolve; }));
    getMaintenanceProject.mockImplementation((id: string) => Promise.resolve({ data: { project: {
      project_id: id, project_code: id, display_name: id,
      is_active: id !== "p1", version: 1,
    } } }));
    getBoardProject.mockResolvedValue({ data: { ...projectRow, project_id: "p2", display_name: "p2" } });
    renderPanel(true);
    await waitFor(() => expect(searchBoardProjects).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("link", { name: "切到项目B" }));
    expect(await screen.findByRole("heading", { name: "p2" })).toBeInTheDocument();
    await act(async () => resolveSearch({ data: { rows: [{ ...projectRow, project_id: "other" }], total: 201 } }));
    expect(searchBoardProjects).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("heading", { name: "p2" })).toBeInTheDocument();
  });

  it("项目详情读取失败可原地重试，恢复后清除错误", async () => {
    getMaintenanceProject.mockRejectedValueOnce(new Error("network failed"));
    renderPanel();
    const alert = await screen.findByRole("alert");
    fireEvent.click(within(alert).getByRole("button", { name: /重\s*试/ }));
    expect(await screen.findByRole("heading", { name: "合成项目A" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(getMaintenanceProject).toHaveBeenCalledTimes(2);
  });

  it("回款状态读取失败显示可重试错误，恢复后更新健康带", async () => {
    getMaintenanceProjectWorkspace.mockRejectedValueOnce(new Error("network failed"));
    renderPanel();
    const alert = await screen.findByRole("alert");
    fireEvent.click(within(alert).getByRole("button", { name: /重\s*试/ }));
    await waitFor(() => expect(screen.getByTestId("panel-health-band").textContent)
      .toContain("¥100.00"));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(getMaintenanceProjectWorkspace).toHaveBeenCalledTimes(2);
  });

  it("切换项目后旧项目的晚到响应不会回写新项目", async () => {
    let resolveOldSearch!: (value: unknown) => void;
    const oldSearch = new Promise((resolve) => { resolveOldSearch = resolve; });
    const projectB = {
      ...projectRow,
      project_id: "p2",
      project_code: "合成项目B",
      display_name: "合成项目B",
      contract_nos: ["XSDD-B"],
    };
    getMaintenanceProject.mockImplementation((id: string) => Promise.resolve({
      data: {
        project: {
          project_id: id,
          project_code: id === "p1" ? "合成项目A" : "合成项目B",
          display_name: id === "p1" ? "合成项目A" : "合成项目B",
          project_manager_id: null,
          lifecycle_status: "ongoing",
          is_active: true,
          version: 1,
        },
      },
    }));
    getBoardProject.mockImplementation((id: string) =>
      id === "p1"
        ? oldSearch
        : Promise.resolve({ data: projectB }));

    renderPanel(true);
    expect(await screen.findByRole("heading", { name: "合成项目A" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "切到项目B" }));
    expect(await screen.findByRole("heading", { name: "合成项目B" })).toBeInTheDocument();

    resolveOldSearch({ data: projectRow });
    await waitFor(() => {
      expect(screen.queryByRole("heading", { name: "合成项目A" })).toBeNull();
      expect(screen.getByRole("heading", { name: "合成项目B" })).toBeInTheDocument();
    });
  });

  it("页头展示项目名、状态 Tag 和总表下载（主操作提到页头）", async () => {
    renderPanel();
    expect(await screen.findByRole("heading", { name: "合成项目A" })).toBeInTheDocument();
    // 页头生命周期 Tag（概览 tab 的 Descriptions 也有一项，故不校验唯一性）
    expect(screen.getAllByText("进行中").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: /下载本项目总表/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /返回项目墙/ })).toBeInTheDocument();
  });

  it("点击待审数量，定位到对应返还行，不能把别的记录一起带出", async () => {
    getBoardProject.mockResolvedValue({ data: { ...projectRow, quantity_summary: {
      ...quantities, needs_review: true, review_required_count: 1,
    } } });
    getQuantityReview.mockResolvedValue({ data: { rows: [
      { kind: "receipt", id: "r1", reasons: ["quantity"], number: "RKD-1", qty: "1.250", pn: "RAM1" },
      { kind: "issue", id: "i2", reasons: ["requirement"], number: "LY-2", qty: "2", pn: "RAM2" },
    ] } });
    renderPanel();
    fireEvent.click(await screen.findByText("实收数量待审 1 条"));
    expect(await screen.findByText("RKD-1")).toBeVisible();
    expect(screen.queryByText("LY-2")).toBeNull();
    expect(screen.getByRole("link", { name: "查看返还" })).toHaveAttribute("href", expect.stringContaining("receipt=r1"));
  });

  it("归属冲突和需求基数同时异常时保留两个入口，仓库行提示管理员核对", async () => {
    getBoardProject.mockResolvedValue({ data: { ...projectRow, quantity_summary: {
      ...quantities, needs_review: true, ownership_conflicts: 1, requirement_mismatch_count: 1,
    } } });
    getQuantityReview.mockResolvedValue({ data: { can_view_demands: true, rows: [
      { kind: "demand", id: "o1", order_id: "o1", reasons: ["ownership", "demand_basis"], number: "WBDD-1", order_no: "WBDD-1", duplicate_order_no: true },
      { kind: "issue", id: "i1", warehouse: true, reasons: ["requirement_mismatch"], number: "LY-1" },
    ] } });
    renderPanel();
    fireEvent.click(await screen.findByText("查看全部待核对记录"));
    expect(await screen.findByText("由同时有两边权限的人员更正原实收归属")).toBeVisible();
    expect(screen.getByText("需求单 ID o1")).toBeVisible();
    expect(screen.getByRole("button", { name: /需求明细/ })).toBeVisible();
    expect(screen.getByRole("link", { name: "需求单与同步" })).toHaveAttribute("href", "/maintenance/demands#wbdd-sync");
    expect(screen.getByText("请由管理员核对发货行")).toBeVisible();
  });

  it("项目顶部展示累计领用和旧件实收，和成本金额分开", async () => {
    getBoardProject.mockResolvedValue({ data: { ...projectRow, quantity_summary: quantities } });
    renderPanel();
    const band = within(await screen.findByTestId("panel-health-band"));
    expect(await band.findByText("已领用 6")).toBeVisible();
    expect(band.getByText(/已领用即实际消耗/)).toBeVisible();
    expect(band.getByText("未使用退回 1.5")).toBeVisible();
    expect(band.getByText("应返旧件 5")).toBeVisible();
    expect(band.getByText("待返旧件 3")).toBeVisible();
    expect(band.getByText("已领用成本")).toBeVisible();
  });

  it("健康带四格：合同额、累计已回款、回款进度、成本率", async () => {
    renderPanel();
    const band = await screen.findByTestId("panel-health-band");
    // antd Statistic 会把带小数的值拆成整数/小数两个 span 并加千分位，按 textContent 断言
    const bandText = () => (band.textContent ?? "").replace(/,/g, "");
    await waitFor(() => expect(bandText()).toContain("1000.00"));
    expect(bandText()).toContain("合同总额（含税）");
    expect(bandText()).toContain("累计已回款");
    expect(bandText()).toContain("¥100.00");
    expect(bandText()).toContain("回款进度");
    expect(bandText()).toContain("10%");
    expect(bandText()).toContain("成本率");
    expect(bandText()).toContain("50.0%");
    expect(within(band).getByText("50.0%").closest(".ant-statistic-content"))
      .toHaveStyle({ color: COLORS.success });
  });

  it("健康带成本使用蓝、琥珀、中性灰、绿区分四种金额", async () => {
    renderPanel();
    const band = await screen.findByTestId("panel-health-band");
    for (const [label, color] of [
      ["备件成本", COLORS.accent],
      ["报销成本", COLORS.warning],
      ["已领用成本", COLORS.text2],
      ["返还成本", COLORS.success],
    ]) {
      const row = within(band).getByText(label).closest(".ant-row")!;
      expect(row.querySelector(".ant-col-18 .ant-typography")).toHaveStyle({ color });
    }
  });

  it("健康带把 partial 合同额明确标为已知小计而非完整总额", async () => {
    getBoardProject.mockResolvedValue({
      data: {
        ...projectRow,
        contract_amount_inc_tax: {
          state: "partial",
          value: "800.00",
          as_of: null,
        },
      },
    });
    renderPanel();
    const band = await screen.findByTestId("panel-health-band");
    await waitFor(() => expect((band.textContent ?? "").replace(/,/g, ""))
      .toContain("800.00（已知小计，合同事实不完整）"));
  });

  it("部分缺价时健康带把备件成本与成本率标成已知下限", async () => {
    getBoardProject.mockResolvedValue({
      data: {
        ...projectRow,
        cost_ratio_pct: stat("85.0"),
        known_apply_cost_inc_tax: {
          state: "partial",
          value: {
            actual_amount: "850.00",
            estimated_amount: "0.00",
            known_amount: "850.00",
            missing_lines: 1,
            coverage_pct: 80,
            quality: "incomplete",
          },
          as_of: null,
        },
      },
    });
    renderPanel();
    const band = await screen.findByTestId("panel-health-band");
    await waitFor(() =>
      expect((band.textContent ?? "").replace(/,/g, ""))
        .toContain("¥850.00（已知下限）"));
    expect(band.textContent).toContain("85.0%（已知下限）");
  });

  it("聚合读取失败保留基础信息与重试入口，恢复后补齐健康带", async () => {
    getBoardProject.mockRejectedValueOnce(new Error("aggregate unavailable"));
    renderPanel();
    const band = await screen.findByTestId("panel-health-band");
    await waitFor(() =>
      expect(within(band).getAllByText("聚合数据暂缺").length).toBeGreaterThan(0));
    expect(await screen.findByRole("heading", { name: "合成项目A" })).toBeInTheDocument();
    const alert = await screen.findByRole("alert");
    fireEvent.click(within(alert).getByRole("button", { name: /重\s*试/ }));
    await waitFor(() => expect((band.textContent ?? "").replace(/,/g, "")).toContain("1000.00"));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(getBoardProject).toHaveBeenCalledTimes(2);
  });

  it("五个同级 tab 重排：概览 / 备件与需求单 / 报销 / 回款 / 领用与返还", async () => {
    renderPanel();
    for (const label of ["概览", "备件与需求单", "报销", "回款", "领用与返还"]) {
      expect(await screen.findByRole("tab", { name: label })).toBeInTheDocument();
    }
  });

  it("只有展示板权限的账号直达领用退回表时回到概览，不请求明细", async () => {
    localStorage.setItem("permissions", JSON.stringify({ page_maintenance_boss: true }));
    render(<MemoryRouter initialEntries={["/maintenance/projects/p1?tab=return-sheet"]}>
      <Routes><Route path="/maintenance/projects/:projectId" element={<MaintenanceProjectPanelPage />} /></Routes>
    </MemoryRouter>);
    expect(await screen.findByRole("tab", { name: "概览" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("tab", { name: "领用退回表" })).toBeNull();
    expect(getProjectReturnSheet).not.toHaveBeenCalled();
  });

  it("有维保菜单但不能核对该项目时不展示领用退回表", async () => {
    localStorage.setItem("permissions", JSON.stringify({ page_maintenance: true }));
    getBoardProject.mockResolvedValueOnce({ data: { ...projectRow, can_review_quantities: false } });
    renderPanel();
    await waitFor(() => expect(getBoardProject).toHaveBeenCalledWith("p1"));
    expect(screen.queryByRole("tab", { name: "领用退回表" })).toBeNull();
    expect(getProjectReturnSheet).not.toHaveBeenCalled();
  });

  it("按维保单和 PN 展示领用退回，核对时只查看选中的原单", async () => {
    localStorage.setItem("permissions", JSON.stringify({ page_maintenance: true }));
    getProjectReturnSheet.mockResolvedValue({ data: {
      rows: [{
        order_id: "o1", order_no: "WBDD-01", duplicate_order_no: true,
        part_id: 15, pn: "SHEET-PN", matched_demand: true, can_review_order: true,
        demand_qty: "10.000", issued_qty: "6", returned_qty: "5", unused_qty: "2", replaced_qty: "3",
        required_qty: "4", pending_return_qty: "1", status: "review", status_label: "待核对",
        review_reason: "返还要求待判定",
      }],
      total: 1, counts: { all: 1, pending: 1, complete: 0, review: 1 }, page: 1, page_size: 20,
    } });
    getQuantityReview.mockResolvedValue({ data: { rows: ["o1", "o2"].map(id => ({
      kind: "receipt", id, order_id: id, order_no: "WBDD-01", duplicate_order_no: true,
      reasons: ["classification"], number: "RKD-" + id, qty: "1",
    })) } });
    renderPanel();
    expect(getProjectReturnSheet).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("tab", { name: "领用退回表" }));
    const pn = await screen.findByText("SHEET-PN", {}, { timeout: 5000 });
    expect(getProjectReturnSheet).toHaveBeenCalledWith("p1", { q: "", status: "all", page: 1, page_size: 20 });
    const row = within(pn.closest("tr")!);
    for (const value of ["10", "6", "5", "2", "3", "4", "1", "待核对"]) {
      expect(row.getByText(value)).toBeVisible();
    }
    fireEvent.click(row.getByRole("button", { name: "核对原单" }));
    expect(await screen.findByText("RKD-o1")).toBeVisible();
    expect(screen.queryByText("RKD-o2")).toBeNull();
    expect(downloadProjectMaster).not.toHaveBeenCalled();
  });

  it("出库明细并入「备件与需求单」tab：需求单列表 + 点击单号钻取行级明细", async () => {
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "备件与需求单" }));
    // 首次 lazy chunk 还需转译，等待用户可见结果，不把模块加载计入默认 1 秒期限。
    expect(await screen.findByText("WBDD-1", {}, { timeout: 10_000 })).toBeInTheDocument();
    // 首屏不再被出库明细大表占据：概览是默认 tab，需求单表不在这里
  });

  it("概览 tab 只读：没有 01 表下载/上传，全页上传入口只有页头总表", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ action_maintenance_expense_collection_upload: true }));
    renderPanel();
    await screen.findByTestId("panel-health-band");
    expect(screen.queryByRole("button", { name: /下载基础信息表/ })).toBeNull();
    expect(screen.getAllByRole("button", { name: /上传覆盖/ })).toHaveLength(1);
  });

  it("回款 tab 只留快照表：累计/进度已上健康带，不再重复", async () => {
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "回款" }));
    expect(await screen.findByText("本项目暂无回款记录")).toBeInTheDocument();
    expect(screen.getAllByText("回款进度")).toHaveLength(1);
    expect(screen.getAllByText("累计已回款")).toHaveLength(1);
  });

  it("回款 tab 展示每条回款状态", async () => {
    getMaintenanceProjectWorkspace.mockResolvedValue({
      data: {
        project: { metrics: {
          received_amount: 600,
          total_contract_amount: 1000,
          collection_progress_pct: 60,
        } },
        collection_snapshots: {
          rows: [{
            collection_id: "COL-1",
            project_contract_id: "PC-1",
            contract_no: "XSDD-1",
            report_month: "2026-08-01",
            cumulative_amount: 600,
            receipt_reference: "REC-1",
            status: "confirmed",
            remark: "已到账",
            version: 1,
          }],
          total: 1,
          page: 1,
          page_size: 100,
        },
      },
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "回款" }));
    expect(await screen.findByText("回款状态")).toBeInTheDocument();
    expect(screen.getByText("已确认")).toBeInTheDocument();
    expect(screen.getByText("REC-1")).toBeInTheDocument();
    // 进度在健康带（页面顶部），不在 tab 内
    const band = screen.getByTestId("panel-health-band");
    expect(within(band).getByText("60%")).toBeInTheDocument();
  });

  it("workspace 回款按 total 拉取后续页", async () => {
    const snapshot = (id: string, reference: string) => ({
      collection_id: id,
      project_contract_id: "PC-1",
      contract_no: "XSDD-1",
      report_month: "2026-08-01",
      cumulative_amount: 600,
      receipt_reference: reference,
      status: "confirmed",
      remark: null,
      version: 1,
    });
    getMaintenanceProjectWorkspace.mockImplementation((_id: string, params: { collection_page?: number }) =>
      Promise.resolve({
        data: {
          project: { metrics: {
            received_amount: 600,
            total_contract_amount: 1000,
            collection_progress_pct: 60,
          } },
          collection_snapshots: {
            rows: params.collection_page === 2
              ? [snapshot("COL-2", "REC-PAGE-2")]
              : [snapshot("COL-1", "REC-PAGE-1")],
            total: 2,
            page: params.collection_page ?? 1,
            page_size: 100,
          },
        },
      }));

    renderPanel();
    await waitFor(() => expect(getMaintenanceProjectWorkspace).toHaveBeenCalledWith(
      "p1",
      expect.objectContaining({ collection_page: 2, collection_page_size: 100 }),
    ));
    fireEvent.click(await screen.findByRole("tab", { name: "回款" }));
    expect(await screen.findByText("REC-PAGE-1")).toBeInTheDocument();
    expect(screen.getByText("REC-PAGE-2")).toBeInTheDocument();
  });

  it("领用与返还 tab 展示领用信息与应返要求，返件汇总独立展示", async () => {
    searchSiteIssues.mockResolvedValue({
      data: {
        project_id: "p1",
        rows: [{
          issue_id: "ISSUE-1",
          project_id: "p1",
          issue_no: "CKD-1",
          issue_date: "2026-08-18",
          workflow_status: "confirmed",
          lines: [{
            issue_line_id: "LINE-1",
            part_id: 9,
            pn: "PN-001",
            serial_number: "SN-001",
            quantity: "2",
            no_return: false,
            description: "当前服务器描述", remark: "现场更换备注", brand: "合成品牌", unit: "块",
          }],
        }],
        total: 1,
        page: 1,
        page_size: 100,
      },
    });
    searchMaintenanceReturnObligations.mockResolvedValue({
      data: {
        project_id: "p1",
        rows: [{
          obligation_id: "OB-1",
          issue_line_id: "LINE-1",
          classification: "required",
          required_quantity: "2",
          registered_quantity: "2",
          warehouse_confirmed_quantity: "2",
          remaining_quantity: "0",
        }],
        total: 1,
        page: 1,
        page_size: 200,
      },
    });
    searchMaintenanceBadReturns.mockResolvedValue({
      data: {
        project_id: "p1",
        rows: [{
          return_id: "RET-1",
          return_no: "HJFH-1",
          status: "warehouse_confirmed",
          lines: [{ obligation_id: "OB-1" }],
        }],
        total: 1,
        page: 1,
        page_size: 100,
      },
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "领用与返还" }));
    // 首次 lazy chunk 还需转译，等待真实领用行出现；单用例总超时仍为 20 秒。
    expect(await screen.findByText("CKD-1", {}, { timeout: 10_000 })).toBeInTheDocument();
    expect(screen.getByText("PN-001")).toBeInTheDocument();
    expect(screen.getByText("应返")).toBeInTheDocument();
    expect(screen.getByText("当前服务器描述")).toBeInTheDocument();
    expect(screen.getByText("现场更换备注")).toBeInTheDocument();
    expect(screen.queryByText("仓库已确认返还")).not.toBeInTheDocument();
    expect(searchMaintenanceBadReturns).not.toHaveBeenCalled();
  });

  it("领用按 total 拉取后续页，不依赖旧返还工作流", async () => {
    const issue = (index: number) => ({
      issue_id: `ISSUE-${index}`,
      project_id: "p1",
      issue_no: `CKD-PAGE-${index}`,
      issue_date: "2026-08-18",
      workflow_status: "confirmed",
      lines: [{
        issue_line_id: `LINE-${index}`,
        part_id: index,
        pn: `PN-${index}`,
        serial_number: null,
        quantity: "1",
        no_return: false,
      }],
    });
    const obligation = (index: number) => ({
      obligation_id: `OB-${index}`,
      issue_line_id: `LINE-${index}`,
      classification: "required",
      required_quantity: "1",
      registered_quantity: "1",
      warehouse_confirmed_quantity: "1",
      remaining_quantity: "0",
    });
    const returned = (index: number) => ({
      return_id: `RET-${index}`,
      return_no: `HJFH-PAGE-${index}`,
      status: "warehouse_confirmed",
      lines: [{ obligation_id: `OB-${index}` }],
    });
    searchSiteIssues.mockImplementation((input: { page: number }) => Promise.resolve({
      data: { rows: [issue(input.page)], total: 2, page: input.page, page_size: 100 },
    }));
    searchMaintenanceReturnObligations.mockImplementation((input: { page: number }) => Promise.resolve({
      data: { rows: [obligation(input.page)], total: 2, page: input.page, page_size: 200 },
    }));
    searchMaintenanceBadReturns.mockImplementation((input: { page: number }) => Promise.resolve({
      data: { rows: [returned(input.page)], total: 2, page: input.page, page_size: 100 },
    }));

    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "领用与返还" }));
    expect(await screen.findByText("CKD-PAGE-2")).toBeInTheDocument();
    expect(screen.getByText("PN-2")).toBeInTheDocument();
    expect(searchSiteIssues).toHaveBeenCalledWith(expect.objectContaining({ page_size: 100 }));
    expect(searchSiteIssues).toHaveBeenCalledWith(expect.objectContaining({ page: 2 }));
    expect(searchMaintenanceReturnObligations).not.toHaveBeenCalled();
    expect(searchMaintenanceBadReturns).not.toHaveBeenCalled();
  });

  it("多合同项目在「备件与需求单」tab 给出合同筛选（#39）", async () => {
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "备件与需求单" }));
    expect(await screen.findByText("全部合同")).toBeInTheDocument();
  });

  it("总表下载包含 03 页的回填结果且不传 sheets 参数", async () => {
    downloadProjectMaster.mockResolvedValue(new Blob(["x"]));
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /下载本项目总表/ }));
    expect(screen.getByText(/新版「03_备件明细」.*需求数量.*回填.*领用数量.*退回数量.*只读/)).toBeVisible();
    await waitFor(() => expect(downloadProjectMaster).toHaveBeenCalledWith("p1"));
  });

  it("备件成本可单独下载回填结果，沿用原有单页参数", async () => {
    downloadProjectMaster.mockResolvedValue(new Blob(["x"]));
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "备件与需求单" }));
    fireEvent.click(await screen.findByRole("button", { name: /下载备件成本/ }, { timeout: 10_000 }));
    expect(screen.getByText(/下载备件成本.*新版「03_备件明细」.*需求数量.*回填.*领用数量.*退回数量.*只读/)).toBeVisible();
    await waitFor(() =>
      expect(downloadProjectMaster).toHaveBeenCalledWith("p1", ["03_备件订单"]));
  });

  it("无上传动作键时 tab 内没有上传入口", async () => {
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "报销" }));
    await screen.findByRole("button", { name: /下载报销/ });
    expect(screen.queryByRole("button", { name: /上传覆盖/ })).toBeNull();
  });

  it("无项目管理动作键时不显示归属挂靠与编辑入口", async () => {
    renderPanel();
    await screen.findByTestId("panel-health-band");
    expect(screen.queryByText(/归属挂靠/)).toBeNull();
    expect(screen.getByRole("button", { name: /编辑基本信息/ })).toBeDisabled();
  });

  it("有项目管理动作键时概览给出归属挂靠（#45 判定依据＝XSDD）", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    listMaintenanceSourceOrders.mockResolvedValue({
      data: { rows: [{ raw_order_id: "RAW-9", order_no: "WBDD-9",
                       order_date: "2026-07-20", project_raw: "某项目",
                       matches_project_xsdd: true }] },
    });
    renderPanel();
    expect(await screen.findByText(/归属挂靠（判定依据＝XSDD 销售订单）/))
      .toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: /确认挂靠到本项目/ }));
    await waitFor(() => expect(assignMaintenanceSourceOrders).toHaveBeenCalled());
    expect(assignMaintenanceSourceOrders.mock.calls[0][0]).toMatchObject({
      project_id: "p1",
      items: [{ source_order_id: "RAW-9" }],
    });
    await waitFor(() => expect(getMaintenanceProjectWorkspace.mock.calls.length).toBeGreaterThan(1));
  });

  it("初次打开项目不发变更通知，成功修改后才通知其他分析页", async () => {
    localStorage.setItem("permissions", JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    const storage = vi.spyOn(Storage.prototype, "setItem");
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /编辑基本信息/ }));
    const dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    expect(storage.mock.calls.filter(([key]) => key === MAINTENANCE_CHANGED_STORAGE_KEY)).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(storage).toHaveBeenCalledWith(MAINTENANCE_CHANGED_STORAGE_KEY, expect.stringMatching(/^\d+$/)));
  });

  it("基础信息不再把来源负责人原文伪装成账号改派", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /编辑基本信息/ }));
    const dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    expect(within(dialog).queryByLabelText("维保负责人")).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledTimes(1));
    expect(updateMaintenanceProject.mock.calls[0][1]).not.toHaveProperty("project_manager_id");
    expect(updateMaintenanceProject.mock.calls[0][1]).not.toHaveProperty("business_type");
  });

  it.each(["整体维保", "备件维保", "算力运维", "拆改配服务", "非维保", "未标注"])("基本信息可将业务类型改成 %s，携带版本和审计原因", async (label) => {
    localStorage.setItem("permissions", JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    getMaintenanceProject.mockResolvedValue({ data: { project: {
      project_id: "p1", project_code: "合成项目A", display_name: "合成项目A",
      business_type: label === "未标注" ? "整体维保" : null,
      version: 7, is_active: true, period_from: null, period_to: null,
    } } });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /编辑基本信息/ }));
    const dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    await waitFor(() => expect(within(dialog).getByText(label === "未标注" ? "整体维保" : "未标注")).toBeVisible());
    fireEvent.mouseDown(within(dialog).getByRole("combobox", { name: "业务类型" }));
    const option = await screen.findByTitle(label);
    fireEvent.click(option);
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledWith("p1", expect.objectContaining({
      business_type: label === "未标注" ? "" : label,
      version: 7, reason: "面板编辑基本信息",
    })));
  });

  it("未修改的历史自由文本类型保留，取消后再次打开不会提交上次未保存的选择", async () => {
    localStorage.setItem("permissions", JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    getMaintenanceProject.mockResolvedValue({ data: { project: {
      project_id: "p1", project_code: "合成项目A", display_name: "合成项目A",
      business_type: "历史特殊类型", version: 3, is_active: true,
    } } });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /编辑基本信息/ }));
    let dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    await waitFor(() => expect(within(dialog).getByText("历史特殊类型")).toBeVisible());
    fireEvent.mouseDown(within(dialog).getByRole("combobox", { name: "业务类型" }));
    fireEvent.click(await screen.findByTitle("算力运维"));
    fireEvent.click(within(dialog).getByRole("button", { name: /取 消|Cancel/i }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /编辑基本信息/ }));
    dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    await waitFor(() => expect(within(dialog).getByText("历史特殊类型")).toBeVisible());
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledTimes(1));
    expect(updateMaintenanceProject.mock.calls[0][1]).not.toHaveProperty("business_type");
  });

  it("历史销售为空时仅修改项目名称不会提交 salesperson", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    getMaintenanceProject.mockResolvedValue({
      data: {
        project: {
          project_id: "p1",
          project_code: "合成项目A",
          display_name: "合成项目A",
          salesperson: null,
          project_manager_id: null,
          period_from: null,
          period_to: null,
          lifecycle_status: "ongoing",
          is_active: true,
          version: 3,
          visible_usernames: [],
        },
      },
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /编辑基本信息/ }));
    const dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    fireEvent.change(within(dialog).getByRole("textbox", { name: "项目名称" }), {
      target: { value: "合成项目A（更名）" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));

    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledTimes(1));
    expect(updateMaintenanceProject.mock.calls[0][1]).toEqual(expect.objectContaining({
      version: 3,
      display_name: "合成项目A（更名）",
    }));
    expect(updateMaintenanceProject.mock.calls[0][1]).not.toHaveProperty("salesperson");
  });

  it("基础信息回显并提交可手工编辑的销售人员", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    getMaintenanceProject.mockResolvedValue({
      data: {
        project: {
          project_id: "p1",
          project_code: "合成项目A",
          display_name: "合成项目A",
          salesperson: "王销售",
          project_manager_id: "来源负责人原文",
          period_from: null,
          period_to: null,
          lifecycle_status: "ongoing",
          is_active: true,
          version: 4,
          visible_usernames: [],
        },
      },
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /编辑基本信息/ }));
    const dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    const salesperson = within(dialog).getByRole("textbox", { name: "销售人员" });
    expect(salesperson).toHaveValue("王销售");

    fireEvent.change(salesperson, { target: { value: "赵销售" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));

    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledWith(
      "p1",
      expect.objectContaining({
        version: 4,
        salesperson: "赵销售",
        reason: "面板编辑基本信息",
      }),
    ));
  });

  it("基础信息允许清空销售人员并显式提交 null", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    getMaintenanceProject.mockResolvedValue({
      data: {
        project: {
          project_id: "p1",
          project_code: "合成项目A",
          display_name: "合成项目A",
          salesperson: "待清空销售",
          project_manager_id: null,
          period_from: null,
          period_to: null,
          lifecycle_status: "ongoing",
          is_active: true,
          version: 5,
          visible_usernames: [],
        },
      },
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /编辑基本信息/ }));
    const dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    const salesperson = within(dialog).getByRole("textbox", { name: "销售人员" });

    fireEvent.change(salesperson, { target: { value: "" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));

    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledWith(
      "p1",
      expect.objectContaining({ version: 5, salesperson: null }),
    ));
  });

  it("重新打开基础信息不会沿用上一次销售编辑标记", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    getMaintenanceProject.mockResolvedValue({
      data: {
        project: {
          project_id: "p1",
          project_code: "合成项目A",
          display_name: "合成项目A",
          salesperson: "王销售",
          project_manager_id: null,
          period_from: null,
          period_to: null,
          lifecycle_status: "ongoing",
          is_active: true,
          version: 6,
          visible_usernames: [],
        },
      },
    });
    renderPanel();

    fireEvent.click(await screen.findByRole("button", { name: /编辑基本信息/ }));
    let dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    fireEvent.change(within(dialog).getByRole("textbox", { name: "销售人员" }), {
      target: { value: "赵销售" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));
    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledTimes(1));
    expect(updateMaintenanceProject.mock.calls[0][1]).toEqual(expect.objectContaining({
      salesperson: "赵销售",
    }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: "编辑项目基本信息" })).toBeNull();
    });

    fireEvent.click(screen.getByRole("button", { name: /编辑基本信息/ }));
    dialog = await screen.findByRole("dialog", { name: "编辑项目基本信息" });
    fireEvent.change(within(dialog).getByRole("textbox", { name: "项目名称" }), {
      target: { value: "第二次只改名称" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: /确 定|OK/i }));

    await waitFor(() => expect(updateMaintenanceProject).toHaveBeenCalledTimes(2));
    expect(updateMaintenanceProject.mock.calls[1][1]).toEqual(expect.objectContaining({
      display_name: "第二次只改名称",
    }));
    expect(updateMaintenanceProject.mock.calls[1][1]).not.toHaveProperty("salesperson");
  });

  it("只有实名 admin 且有管理动作键时显示真实负责人 OCC 控件", async () => {
    localStorage.setItem("role", "admin");
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    getMaintenanceProjectWorkspace.mockResolvedValue({
      data: {
        project: {
          project_id: "p1",
          project_code: "合成项目A",
          display_name: "合成项目A",
          project_manager_id: "来源负责人原文",
          manager_assignment: {
            assignment_id: "MA-1",
            project_id: "p1",
            responsibility_type: "primary_manager",
            user_id: 8,
            username: "manager-a",
            display_name: "真实负责人",
            account_status: "active",
            source_manager_text: "来源负责人原文",
            version: 3,
            assigned_at: "2026-08-27T00:00:00Z",
            archived_at: null,
          },
          metrics: {
            received_amount: 100,
            total_contract_amount: 1000,
            collection_progress_pct: 10,
          },
        },
        collection_snapshots: { rows: [], total: 0, page: 1, page_size: 100 },
      },
    });
    renderPanel();
    expect(await screen.findByRole("button", { name: "管理负责人" })).toBeInTheDocument();
    expect(await screen.findByText("真实负责人")).toBeInTheDocument();
    expect(screen.getAllByText("来源负责人原文").length).toBeGreaterThanOrEqual(2);
  });

  it("非 admin 即使拥有项目管理动作键也不显示负责人账号改派", async () => {
    localStorage.setItem("role", "maintenance_manager");
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    getMaintenanceProjectWorkspace.mockResolvedValue({
      data: {
        project: {
          project_id: "p1",
          project_manager_id: "来源负责人原文",
          manager_assignment: null,
          metrics: {
            received_amount: 100,
            total_contract_amount: 1000,
            collection_progress_pct: 10,
          },
        },
        collection_snapshots: { rows: [], total: 0, page: 1, page_size: 100 },
      },
    });
    renderPanel();
    await screen.findByTestId("panel-health-band");
    expect(screen.queryByRole("button", { name: "映射负责人" })).toBeNull();
  });

  it("明细 PN 为主：全量直出、PN+描述主列、单价两档、成本来源四分类配色（2026-08-20）", async () => {
    listProjectPartsRows.mockResolvedValue({
      total: 3,
      sheet: "03_备件订单",
      rows: [
        { line_id: 1, pn_std: "PN-1", order_no: "WBDD-1",
          description: "系统关联行", qty: "2", return_qty: "0",
          returned_qty: "98765", pending_return_qty: "76543",
          unit_cost_ex_tax: "88.50", unit_cost_inc_tax: "100.00",
          cost_amount_inc_tax: "200.00",
          cost_source: "direct", confidence: "high" },
        { line_id: 2, pn_std: "PN-2", order_no: "WBDD-2",
          description: "人工回填行", qty: "1", return_qty: "0",
          unit_cost_ex_tax: "50.00", unit_cost_inc_tax: "56.50",
          cost_amount_inc_tax: "56.50",
          cost_source: "manual", confidence: "none" },
        { line_id: 3, pn_std: "PN-3", order_no: "WBDD-3",
          description: "缺失行", qty: "2", return_qty: "0",
          unit_cost_ex_tax: null, unit_cost_inc_tax: null,
          cost_amount_inc_tax: null,
          cost_source: "none", confidence: "none" },
      ],
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "备件与需求单" }));
    // 配色图例
    expect(await screen.findByText("系统关联")).toBeInTheDocument();
    expect(screen.getAllByText("人工回填").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("缺失")).toBeInTheDocument();
    expect(screen.getByText("估算")).toBeInTheDocument();
    // PN 主列：加粗 PN + 描述副行
    expect(screen.getByText("PN-1")).toBeInTheDocument();
    expect(screen.getByText("系统关联行")).toBeInTheDocument();
    expect(screen.queryByRole("columnheader", { name: "已返数量" })).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "待返数量" })).toBeNull();
    const firstLine = screen.getByText("PN-1").closest("tr");
    expect(firstLine).not.toBeNull();
    expect(within(firstLine!).getByText("2")).toBeInTheDocument();
    expect(within(firstLine!).getByText("0")).toBeInTheDocument();
    expect(firstLine).not.toHaveTextContent(/98765|76543/);
    expect(screen.getByText(/未使用退回.*整单/)).toBeInTheDocument();
    // 单价两档渲染
    expect(screen.getByText("88.50")).toBeInTheDocument();
    // 分类彩标：direct=绿标、manual=紫标、none=红标
    const directTag = screen.getByText("直接采购价").closest(".ant-tag");
    expect(directTag?.className).toContain("green");
    // 图例与成本来源列各有一个「人工回填」Tag，两个都应为紫色
    const manualTags = screen.getAllByText("人工回填").map((n) => n.closest(".ant-tag"));
    expect(manualTags.length).toBeGreaterThanOrEqual(2);
    expect(manualTags.every((t) => t?.className.includes("purple"))).toBe(true);
    const noneTag = screen.getByText("暂无成本").closest(".ant-tag");
    expect(noneTag?.className).toContain("red");
  });
});

describe("归属挂靠候选按 XSDD 预筛（#48）", () => {
  it("把本项目 id 交给后端排序，而不是前端筛（前端只拿一页会漏选）", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    renderPanel();
    await waitFor(() => expect(listMaintenanceSourceOrders).toHaveBeenCalled());
    expect(listMaintenanceSourceOrders.mock.calls[0][0]).toMatchObject({
      assignment_status: "unassigned",
      xsdd_project_id: "p1",
    });
  });

  it("命中本项目 XSDD 的候选打「同 XSDD」标", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ page_maintenance: true, data_profit: true, action_maintenance_project_manage: true }));
    listMaintenanceSourceOrders.mockResolvedValue({
      data: { rows: [
        { raw_order_id: "RAW-A", order_no: "WBDD-A", order_date: "2026-07-20",
          project_raw: "本项目", matches_project_xsdd: true },
        { raw_order_id: "RAW-B", order_no: "WBDD-B", order_date: "2026-07-21",
          project_raw: "别的", matches_project_xsdd: false },
      ] },
    });
    renderPanel();
    expect(await screen.findByText("同 XSDD")).toBeInTheDocument();
    // 不命中的单仍在列表里——这是排序不是过滤
    expect(screen.getByText("WBDD-B")).toBeInTheDocument();
  });
});

describe("报销 tab 展示备注（#47）", () => {
  it("列出报销行并显示备注列", async () => {
    listProjectExpenseRows.mockResolvedValue({
      rows: [{
        raw_line_id: "BXD-1#1", bxd_no: "BXD-20260101-1",
        expense_date: "2026-07-01", person: "张三", expense_type: "差旅",
        fee_category: "交通", reason: "现场维保", contract_no: "XSDD-1",
        amount_ex_tax: "100.00", amount_inc_tax: "113.00",
        data_status: "已结束", remark: "客户确认可报",
      }],
      total: 1,
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "报销" }));
    expect(await screen.findByText("客户确认可报")).toBeInTheDocument();
    expect(screen.getByText("BXD-20260101-1")).toBeInTheDocument();
  });

  it("没有备注时显示「—」，不显示空白也不显示 0", async () => {
    listProjectExpenseRows.mockResolvedValue({
      rows: [{
        raw_line_id: "BXD-2#1", bxd_no: "BXD-2", expense_date: null,
        person: null, expense_type: null, fee_category: null, reason: null,
        contract_no: null, amount_ex_tax: null, amount_inc_tax: null,
        data_status: null, remark: null,
      }],
      total: 1,
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "报销" }));
    await screen.findByText("BXD-2");
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
  });

  it("页头总表必须等当前报销 tab 读回完成后才报刷新成功", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ action_maintenance_expense_collection_upload: true }));
    let resolveReadback!: (value: { rows: never[]; total: number }) => void;
    const { container } = renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "报销" }));
    await waitFor(() => expect(listProjectExpenseRows).toHaveBeenCalledTimes(1));
    listProjectExpenseRows.mockImplementationOnce(() =>
      new Promise((resolve) => { resolveReadback = resolve; }));

    const inputs = container.querySelectorAll<HTMLInputElement>('input[type="file"]');
    // rc-upload 的 beforeUpload 经 Promise 链调用；先提交即时 mock 校验结果，
    // 再查找确认按钮，避免负载下 1s 轮询先于上传预览渲染结束。
    await act(async () => {
      fireEvent.change(inputs[0], {
        target: { files: [new File(["xlsx"], "项目总表.xlsx")] },
      });
    });
    fireEvent.click(await screen.findByRole("button", { name: /确认回传/ }));

    await waitFor(() => expect(applyProjectMaster).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(listProjectExpenseRows).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(/已覆盖并刷新/)).toBeNull();

    await act(async () => resolveReadback({ rows: [], total: 0 }));
    expect(await screen.findByText(/已覆盖并刷新：报销更新 1 行/)).toBeInTheDocument();
  });

  it("页头总表落库后报销读回失败会清空旧行并明确提示刷新失败", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ action_maintenance_expense_collection_upload: true }));
    listProjectExpenseRows
      .mockResolvedValueOnce({
        rows: [{
          raw_line_id: "BXD-OLD#1",
          bxd_no: "BXD-OLD",
          expense_date: null,
          person: null,
          expense_type: null,
          fee_category: null,
          reason: null,
          contract_no: null,
          amount_ex_tax: "100.00",
          amount_inc_tax: "113.00",
          data_status: "已结束",
          remark: "旧快照",
        }],
        total: 1,
      })
      .mockRejectedValueOnce(new Error("readback failed"));
    const { container } = renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "报销" }));
    await screen.findByText("BXD-OLD");

    const inputs = container.querySelectorAll<HTMLInputElement>('input[type="file"]');
    // rc-upload 的 beforeUpload 经 Promise 链调用；先提交即时 mock 校验结果，
    // 再查找确认按钮，避免负载下 1s 轮询先于上传预览渲染结束。
    await act(async () => {
      fireEvent.change(inputs[0], {
        target: { files: [new File(["xlsx"], "项目总表.xlsx")] },
      });
    });
    fireEvent.click(await screen.findByRole("button", { name: /确认回传/ }));

    expect(await screen.findByText(/数据已写入，但页面刷新失败/)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("BXD-OLD")).toBeNull());
    expect(screen.queryByText(/已覆盖并刷新/)).toBeNull();
  });

  it("项目负责人无上传动作键时按服务端 can_edit_master_workbook 给上传入口（D-03）", async () => {
    // 后端上传门早已放行本人项目的负责人/销售；入口显示只信服务端下发的判定，
    // 不看本地权限图（负责人账号通常没有 action_maintenance_expense_collection_upload）
    getBoardProject.mockResolvedValue({
      data: { ...projectRow, can_edit_master_workbook: true },
    });
    renderPanel();
    expect(await screen.findByRole("button", { name: /上传覆盖/ })).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("tab", { name: "报销" }));
    await screen.findByRole("button", { name: /下载报销/ });
    expect(screen.getAllByRole("button", { name: /上传覆盖/ })).toHaveLength(2);
  });

  it("服务端 can_edit_master_workbook 为 false 且无动作键时仍无上传入口", async () => {
    getBoardProject.mockResolvedValue({
      data: { ...projectRow, can_edit_master_workbook: false },
    });
    renderPanel();
    await screen.findByRole("button", { name: /下载本项目总表/ });
    fireEvent.click(await screen.findByRole("tab", { name: "报销" }));
    await screen.findByRole("button", { name: /下载报销/ });
    expect(screen.queryByRole("button", { name: /上传覆盖/ })).toBeNull();
  });
});

describe("D-03 上传入口兜底与领用作废可核对（void-d03）", () => {
  it("展示板单卡 404 时按稳定详情 project 上的 can_edit_master_workbook 给上传入口", async () => {
    // 无挂靠的停用项目 / 展示板开关关闭 → 单卡 404，row 为 null；面板总是先取
    // 稳定详情，flag 挂在 project 上兜底，负责人不丢上传入口（同一服务端判定）。
    getBoardProject.mockRejectedValue(new Error("404 项目不存在或无权查看"));
    getMaintenanceProject.mockResolvedValue({
      data: {
        project: {
          project_id: "p1", project_code: "合成项目A", display_name: "合成项目A",
          project_manager_id: null, lifecycle_status: "ongoing",
          is_active: true, version: 1, can_edit_master_workbook: true,
        },
      },
    });
    renderPanel();
    expect(await screen.findByRole("button", { name: /上传覆盖/ })).toBeInTheDocument();
  });

  it("展示板单卡 404 且稳定详情 flag 为 false、无动作键时仍无上传入口", async () => {
    getBoardProject.mockRejectedValue(new Error("404 项目不存在或无权查看"));
    getMaintenanceProject.mockResolvedValue({
      data: {
        project: {
          project_id: "p1", project_code: "合成项目A", display_name: "合成项目A",
          project_manager_id: null, lifecycle_status: "ongoing",
          is_active: true, version: 1, can_edit_master_workbook: false,
        },
      },
    });
    renderPanel();
    await screen.findByRole("button", { name: /下载本项目总表/ });
    expect(screen.queryByRole("button", { name: /上传覆盖/ })).toBeNull();
  });

  it("面板作废后明细为空的领用单以「已作废」摘要行显示，可核对且没有作废按钮", async () => {
    localStorage.setItem("permissions", JSON.stringify({
      action_maintenance_site_issue_manage: true,
      data_purchase_cost: true,
    }));
    searchSiteIssues.mockResolvedValue({
      data: {
        project_id: "p1",
        rows: [
          {
            issue_id: "ISSUE-VOID",
            project_id: "p1",
            issue_no: "CKD-VOID-1",
            issue_date: "2026-09-01",
            workflow_status: "void",
            voided_at: "2026-09-06T02:03:04+00:00",
            version: 2,
            lines: [],
          },
          {
            issue_id: "ISSUE-LIVE",
            project_id: "p1",
            issue_no: "CKD-LIVE-1",
            issue_date: "2026-09-02",
            workflow_status: "confirmed",
            version: 1,
            lines: [{
              issue_line_id: "LINE-LIVE", part_id: 9, pn: "PN-LIVE",
              serial_number: "SN-LIVE", quantity: "1", no_return: false,
            }],
          },
        ],
        total: 2,
        page: 1,
        page_size: 100,
      },
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("tab", { name: "领用与返还" }));
    expect(await screen.findByText("CKD-VOID-1")).toBeInTheDocument();
    // v1.36 起该 tab 同时挂载领用工作台（SiteIssueWorkflowPanel），
    // 活单单号会同时出现在工作台列表与下方领用记录表——不再唯一
    expect(screen.getAllByText("CKD-LIVE-1").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/作废于/)).toBeInTheDocument();
    // 领用状态列 + 返还状态列都是「领用已作废」
    expect(screen.getAllByText("领用已作废")).toHaveLength(2);
    // 操作列：作废单是「已作废」标签（工作台列表同样渲染，不再唯一），只有活单有作废按钮
    // v1.36 工作台对活单也提供作废入口 → 按钮数 >= 1（工作台 + 领用记录表）
    expect(screen.getAllByText("已作废").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByRole("button", { name: /^作\s?废$/ }).length).toBeGreaterThanOrEqual(1);
    // 作废摘要行不是明细：作废活单时弹窗按活行数计
    // v1.36：工作台（先渲染）与领用记录表都有作废按钮；此测试针对领用记录表的弹窗（第 2 个）
    fireEvent.click(screen.getAllByRole("button", { name: /^作\s?废$/ })[1]);
    expect(await screen.findByText(/作废领用单 CKD-LIVE-1（共 1 行）/)).toBeInTheDocument();
  });

  it("预检回执列出落在已作废行上的改动未生效（D-02 作废优先），其余照常回传", async () => {
    localStorage.setItem("permissions",
      JSON.stringify({ action_maintenance_expense_collection_upload: true }));
    validateProjectMaster.mockResolvedValue({
      site_creates: 1,
      will_void_rows: [],
      will_reassign_orders: [],
      voided_rows: [{
        sheet: "06_领用返还", row: "CKD-20260901-0001", row_no: 5,
        entity_id: "manual-site:abc", field: "（整行）", old: "", new: "",
        reason: "row_voided", voided_by: "张三", voided_at: "2026-09-06T02:03:04+00:00",
        message: "06_领用返还第 5 行：领用单 CKD-20260901-0001 已被 张三 于 2026-09-06 10:03 作废，修改未生效；作废行不复活，如需重新领用请换单号重录",
      }],
    });
    const { container } = renderPanel();
    await screen.findByRole("button", { name: /上传覆盖/ });
    const inputs = container.querySelectorAll<HTMLInputElement>('input[type="file"]');
    // rc-upload 的 beforeUpload 经 Promise 链调用；先提交即时 mock 校验结果，
    // 再查找确认按钮，避免负载下 1s 轮询先于上传预览渲染结束。
    await act(async () => {
      fireEvent.change(inputs[0], {
        target: { files: [new File(["xlsx"], "项目总表.xlsx")] },
      });
    });
    expect(await screen.findByText(/已作废行改动未生效 1 行/)).toBeInTheDocument();
    expect(screen.getByText(/已被 张三 于 2026-09-06 10:03 作废，修改未生效/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /确认回传/ }));
    await waitFor(() => expect(applyProjectMaster).toHaveBeenCalledTimes(1));
  });
});

describe("返回项目墙（v1.35：URL 化后的返回保持）", () => {
  function LocationProbe() {
    const location = useLocation();
    return <output data-testid="panel-location">{location.pathname + location.search}</output>;
  }

  function renderPanelWithWall(initialEntries: string[]) {
    return render(
      <MemoryRouter initialEntries={initialEntries}>
        <Routes>
          <Route path="/maintenance" element={<div data-testid="wall-stub">项目墙</div>} />
          <Route path="/maintenance/analytics" element={<div data-testid="analytics-stub">分析页</div>} />
          <Route path="/maintenance/projects/:projectId"
                 element={<MaintenanceProjectPanelPage />} />
        </Routes>
        <LocationProbe />
      </MemoryRouter>,
    );
  }

  afterEach(() => {
    // window.history.state 与路由无关（MemoryRouter 不碰它），但本组测试用它模拟
    // 浏览器历史深度：清掉避免渗到后续测试。
    window.history.replaceState(null, "");
  });

  it("从筛选后的墙进入面板：返回按钮 navigate(-1) 回到带筛选的墙 URL", async () => {
    window.history.replaceState({ idx: 1 }, "");
    renderPanelWithWall(["/maintenance?business_type=computing", "/maintenance/projects/p1"]);
    expect(await screen.findByRole("heading", { name: "合成项目A" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: /返回项目墙/ }));
    await waitFor(() => expect(screen.getByTestId("panel-location").textContent)
      .toBe("/maintenance?business_type=computing"));
  });

  it("直达面板无历史：返回退化为默认墙 /maintenance", async () => {
    window.history.replaceState(null, "");
    renderPanelWithWall(["/maintenance/projects/p1"]);
    expect(await screen.findByRole("heading", { name: "合成项目A" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: /返回项目墙/ }));
    await waitFor(() => expect(screen.getByTestId("panel-location").textContent)
      .toBe("/maintenance"));
  });

  it("无成本权限也可直达分析定位，刷新后的返回保留布局、PN、筛选和页码", async () => {
    localStorage.setItem("permissions", JSON.stringify({
      page_maintenance: true, data_purchase_cost: false,
    }));
    const returnPath = "/maintenance/analytics?layout=matrix&focus=part%3A23&range=custom&from=2026-01-01&to=2026-09-30&page=3";
    const params = new URLSearchParams({ tab: "analytics", return: returnPath });
    // A single history entry represents a refreshed URL or a newly opened tab.
    renderPanelWithWall([`/maintenance/projects/p1?${params}`]);
    expect(await screen.findByRole("tab", { name: "分析定位" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByTestId("project-analytics-context")).toHaveAttribute("data-project-id", "p1");
    expect(screen.getByTestId("project-analytics-context")).toHaveTextContent(returnPath);
    await waitFor(() => expect(getMaintenanceProject).toHaveBeenCalledWith("p1"));
    expect(searchSiteIssues).not.toHaveBeenCalled();
    expect(getBoardProjectOrders).not.toHaveBeenCalled();
    const back = screen.getByRole("link", { name: /返回分析/ });
    expect(back).toHaveAttribute("href", returnPath);
    fireEvent.click(back);
    await waitFor(() => expect(screen.getByTestId("panel-location")).toHaveTextContent(returnPath));
    expect(screen.getByTestId("analytics-stub")).toBeInTheDocument();
  });

  it("切换原有页签更新 URL，保留分析来路，回到分析页签才挂载定位组件", async () => {
    const returnPath = "/maintenance/analytics?layout=pareto&focus=part%3A42&metric=issued";
    const params = new URLSearchParams({ tab: "analytics", return: returnPath });
    renderPanelWithWall([`/maintenance/projects/p1?${params}`]);
    expect(await screen.findByTestId("project-analytics-context")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "备件与需求单" }));
    expect(await screen.findByText("WBDD-1")).toBeInTheDocument();
    const location = new URL(screen.getByTestId("panel-location").textContent!, "https://maintenance.invalid");
    expect(location.searchParams.get("tab")).toBe("parts-orders");
    expect(location.searchParams.get("return")).toBe(returnPath);
    expect(screen.queryByTestId("project-analytics-context")).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "分析定位" }));
    expect(await screen.findByTestId("project-analytics-context")).toHaveTextContent(returnPath);
    expect(searchSiteIssues).not.toHaveBeenCalled();
  });

  it("非法页签不挂载业务明细，外部返回链接不进入 href 或分析组件", async () => {
    const params = new URLSearchParams({ tab: "unknown", return: "https://example.com/maintenance/analytics" });
    renderPanelWithWall([`/maintenance/projects/p1?${params}`]);
    expect(await screen.findByRole("tab", { name: "概览" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("link", { name: /返回项目墙/ })).toHaveAttribute("href", "/maintenance");
    expect(searchSiteIssues).not.toHaveBeenCalled();
    expect(screen.queryByTestId("project-analytics-context")).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "分析定位" }));
    expect(await screen.findByTestId("project-analytics-context")).toHaveTextContent("无分析来源");
  });
});
