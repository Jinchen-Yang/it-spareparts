import { act, cleanup, fireEvent, render, screen, waitFor } from "../../../../test/antdRender";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const mocks = vi.hoisted(() => ({ search: vi.fn(), categories: vi.fn(), pendingCategories: vi.fn(), resolveCategory: vi.fn(), demands: vi.fn(), review: vi.fn() }));
vi.mock("../../../../api/maintenanceOperations", async () => ({
  ...await vi.importActual<typeof import("../../../../api/maintenanceOperations")>("../../../../api/maintenanceOperations"),
  searchSiteIssues: mocks.search,
  listMaintenancePartCategories: mocks.categories,
  listSiteIssueReturnCategories: mocks.pendingCategories,
  resolveSiteIssueReturnCategory: mocks.resolveCategory,
  getSiteIssueDemandCandidates: mocks.demands,
  reviewSiteIssueDelivery: mocks.review,
}));
vi.mock("../../../../components/maintenance/WorkbookRoundTrip", () => ({ default: () => <button>Excel 批量维护</button> }));
vi.mock("../../../../components/maintenance/SiteIssueWorkflowPanel", () => ({ default: () => <div>领用工作台内容</div> }));
vi.mock("../ReturnReceiptsSection", () => ({ default: () => <div>返还台账内容</div> }));
import SiteReturnTab from "../SiteReturnTab";
beforeEach(() => {
  vi.clearAllMocks(); localStorage.clear();
  mocks.categories.mockResolvedValue({ data: { categories: [{ major: "硬盘", minors: ["SAS"] }] } });
});
afterEach(cleanup);
describe("领用行要求以服务端快照为准", () => {
  it("展示最新需求、跨单累计、负差量与待核对原因，不把空值显示为零", async () => {
    mocks.search.mockResolvedValue({ data: { total: 1, rows: [{
      issue_id: "issue-diff", issue_no: "ISSUE-DIFF", workflow_status: "confirmed", lines: [
        { issue_line_id: "diff", pn: "PN-DIFF", quantity: "2.000", demand_comparison: {
          status: "matched", match_basis: "wbdd_line", demand_order_no: "WBDD-SYN", demand_quantity: "3.000", issued_quantity: "5.000", difference: "-2.000",
        } },
        { issue_line_id: "anchor", pn: "PN-DIFF", quantity: "3.000", demand_comparison: {
          status: "matched", match_basis: "order_and_part", demand_order_no: "WBDD-SYN", demand_quantity: "3.000", issued_quantity: "5.000", difference: "-2.000",
        } },
        { issue_line_id: "void", pn: "PN-VOID", quantity: "1.000", demand_comparison: {
          status: "order_voided", demand_order_no: "WBDD-VOID", demand_quantity: "4.000", issued_quantity: "1.000", difference: null,
        } },
        { issue_line_id: "partial", pn: "PN-PARTIAL", quantity: "3.000", demand_comparison: {
          status: "group_has_unresolved_issues", match_basis: "order_and_part", demand_order_no: "WBDD-PARTIAL", demand_quantity: "10.000", issued_quantity: "3.000", difference: null,
        } },
        { issue_line_id: "missing", pn: "PN-MISSING", quantity: "1.000", demand_comparison: {
          status: "missing_order_reference", match_basis: null, demand_order_no: null, demand_quantity: null, issued_quantity: null, difference: null,
        } },
      ],
    }] } });
    render(<SiteReturnTab projectId="p1" exportBase="项目" canUpload={false} onChanged={vi.fn()} registerRefresh={vi.fn()} />);
    expect(await screen.findByText("同单同型号汇总 · 已校验原始明细")).toBeInTheDocument();
    expect(screen.getAllByText("同单同型号汇总 · 按需求单关联").length).toBeGreaterThan(0);
    expect(screen.getAllByText("最新需求 3.000 · 已关联累计已领 5.000")).toHaveLength(2);
    expect(screen.getAllByText("差量 -2.000（超领）")).toHaveLength(2);
    expect(screen.getByText("待核对：需求单已作废或取消")).toBeInTheDocument();
    expect(screen.getByText("待核对：同组有领用关联待确认，已领数量不完整，暂不计算差量")).toBeInTheDocument();
    expect(screen.getByText("已关联累计已领 3.000")).toBeInTheDocument();
    expect(screen.queryByText(/最新需求 10\.000/)).not.toBeInTheDocument();
    expect(screen.getByText("待核对：缺少可验证的原需求单头或单号")).toBeInTheDocument();
    expect(screen.queryByText(/^差量 0/)).not.toBeInTheDocument();
  });
  it("整单作废时间按北京时间跨午夜换日", async () => {
    mocks.search.mockResolvedValue({ data: { total: 1, rows: [{ issue_id: "voided", issue_no: "VOID-1", workflow_status: "void", voided_at: "2026-10-01T16:05:00Z", lines: [] }] } });
    render(<SiteReturnTab projectId="p1" exportBase="项目" canUpload={false} onChanged={vi.fn()} registerRefresh={vi.fn()} />);
    expect(await screen.findByText("作废于 2026-10-02 00:05")).toBeInTheDocument();
  });
  it("第3页切换品类后回到第1页，父级读回仍保留当前可见页", async () => {
    mocks.search.mockImplementation(async (input) => ({ data: { total: 1, rows: [{
      issue_id: "i1", issue_no: "ISSUE-1", workflow_status: "confirmed", lines: Array.from({ length: 40 }, (_, index) => ({
        issue_line_id: `l${index}`, pn: `${input.category_major ? "NEW" : "OLD"}-PN-${index}`, quantity: "1", no_return: null,
      })),
    }] } }));
    let refresh!: () => Promise<boolean>;
    render(<SiteReturnTab projectId="p1" exportBase="项目" canUpload={false} onChanged={vi.fn()}
      registerRefresh={(_key, reader) => { if (reader) refresh = reader; }} />);
    await screen.findByText("OLD-PN-0");
    fireEvent.click(screen.getByTitle("3"));
    expect(await screen.findByText("OLD-PN-20")).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "领用一级品类" }));
    fireEvent.click(await screen.findByText("硬盘", { selector: ".ant-select-item-option-content" }));
    expect(await screen.findByText("NEW-PN-0")).toBeInTheDocument();
    fireEvent.click(screen.getByTitle("3"));
    await screen.findByText("NEW-PN-20");
    await act(async () => { await refresh(); });
    expect(screen.getByText("NEW-PN-20")).toBeInTheDocument();
    expect(screen.queryByText("NEW-PN-0")).not.toBeInTheDocument();
  });
  it("旧筛选请求迟到不覆盖新筛选，也不继续读取旧条件下一页", async () => {
    let resolveOld!: (value: unknown) => void;
    const old = new Promise((resolve) => { resolveOld = resolve; });
    mocks.search.mockImplementation((input) => input.category_major ? Promise.resolve({ data: { total: 1, rows: [{ issue_id: "new", issue_no: "NEW-FILTER", workflow_status: "confirmed", lines: [{ issue_line_id: "new-line", pn: "NEW-PN", quantity: "1", no_return: null }] }] } }) : old);
    render(<SiteReturnTab projectId="p1" exportBase="项目" canUpload={false} onChanged={vi.fn()} registerRefresh={vi.fn()} />);
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "领用一级品类" }));
    fireEvent.click(await screen.findByText("硬盘", { selector: ".ant-select-item-option-content" }));
    await screen.findByText("NEW-PN");
    await act(async () => resolveOld({ data: { total: 2, rows: [{ issue_id: "old", issue_no: "OLD-FILTER", lines: [{ issue_line_id: "old-line", pn: "OLD-PN" }] }] } }));
    expect(screen.queryByText("OLD-PN")).not.toBeInTheDocument();
    expect(mocks.search).toHaveBeenCalledTimes(2);
  });
  it("按品类请求服务端并保留刷新条件，整单作废显示完整行数", async () => {
    localStorage.setItem("permissions", JSON.stringify({ action_maintenance_site_issue_manage: true, data_purchase_cost: true }));
    mocks.search.mockResolvedValue({ data: { total: 1, rows: [{ issue_id: "i1", issue_no: "ISSUE-1", project_id: "p1", version: 1, total_line_count: 4, workflow_status: "confirmed", lines: [
      { issue_line_id: "l1", pn: "PN-1", quantity: "1", no_return: null },
    ] }] } });
    let refresh!: () => Promise<boolean>;
    render(<SiteReturnTab projectId="p1" exportBase="项目" canUpload={false} onChanged={vi.fn()}
      registerRefresh={(_key, reader) => { if (reader) refresh = reader; }} />);
    await screen.findByText("PN-1");
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "领用一级品类" }));
    fireEvent.click(await screen.findByText("硬盘", { exact: true, selector: ".ant-select-item-option-content" }));
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith(expect.objectContaining({ category_major: "硬盘", page: 1 })));
    await act(async () => { await refresh(); });
    expect(mocks.search).toHaveBeenLastCalledWith(expect.objectContaining({ category_major: "硬盘" }));
    fireEvent.click(screen.getByRole("button", { name: /^作\s*废$/ }));
    expect(await screen.findByText("作废领用单 ISSUE-1（共 4 行）")).toBeInTheDocument();
  });
  it("按返还操作、领用登记、领用明细和 Excel 批量维护的顺序展示", async () => {
    mocks.search.mockResolvedValue({ data: { total: 0, rows: [] } });
    render(<SiteReturnTab projectId="p1" exportBase="项目" canUpload={false} onChanged={vi.fn()} registerRefresh={vi.fn()} />);
    const returnSection = screen.getByRole("heading", { name: "返还登记与台账" });
    const issueSection = screen.getByRole("heading", { name: "领用登记与单据" });
    const detailsSection = screen.getByRole("heading", { name: "领用明细与批量维护" });
    const excel = screen.getByRole("button", { name: "Excel 批量维护" });
    expect(returnSection.compareDocumentPosition(issueSection) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(issueSection.compareDocumentPosition(detailsSection) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(detailsSection.compareDocumentPosition(excel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it.each([
    { no_return: true, status: "required", expected: "应返", absent: "免返" },
    { no_return: false, status: "exempt", expected: "免返", absent: "应返" },
    { no_return: false, status: "pending_category", expected: "待确认品类", absent: "应返" },
    { no_return: null, status: "required", expected: "按规则判断（应返）", absent: "按规则判断（待确认品类）" },
  ])("当前no_return=$no_return、快照$status时显示$expected", async ({ no_return, status, expected, absent }) => {
    mocks.search.mockResolvedValue({ data: { total: 1, rows: [{ issue_id: "issue-1", issue_no: "ISSUE-1", issue_date: "2026-09-12", workflow_status: "confirmed", lines: [
      { issue_line_id: "line-1", pn: "PN-1", quantity: "1", no_return, delivery_line_id: "delivery-1", return_requirement: { requirement_status: status } },
    ] }] } });
    render(<SiteReturnTab projectId="p1" exportBase="项目" canUpload={false} onChanged={vi.fn()} registerRefresh={vi.fn()} />);
    expect(await screen.findByText(expected)).toBeInTheDocument();
    expect(screen.queryByText(absent)).not.toBeInTheDocument();
  });
});

it.each([false, true])("管理员补判仓库品类，补建历史义务 %s，成功后刷新并可退出定位", async (legacy) => {
  localStorage.setItem("role", "admin");
  localStorage.setItem("permissions", JSON.stringify({ action_maintenance_site_issue_manage: true, data_purchase_cost: true }));
  mocks.search.mockResolvedValue({ data: { total: 1, rows: [{
    issue_id: "i1", issue_no: "LY-1", source: "site_issue_v2", workflow_status: "confirmed", project_id: "p1", version: 2,
    lines: [{ issue_line_id: "l1", version: 1, quantity: "2", pn: "PN-2", no_return: legacy ? null : false, delivery_line_id: "d1",
      ...(legacy ? { needs_obligation_projection: true } : { pending_obligation: { obligation_id: "pending", version: 6 } }),
      return_requirement: { requirement_status: "pending_category" } }],
  }] } });
  mocks.pendingCategories.mockResolvedValue({ data: { categories: [{ category_id: 5, category_major: "服务器", category_minor: "电源" }] } });
  mocks.resolveCategory.mockResolvedValue({ data: { classification: "required" } });
  const onChanged = vi.fn().mockResolvedValue(true);
  const clear = vi.fn();
  render(<SiteReturnTab projectId="p1" exportBase="项目" canUpload={false} focusIssueLineId="l1"
    onClearFocus={clear} onChanged={onChanged} registerRefresh={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: "补判品类" }));
  expect(screen.queryByRole("button", { name: "编辑领用行" })).not.toBeInTheDocument();
  fireEvent.mouseDown(await screen.findByRole("combobox", { name: "标准品类" }));
  fireEvent.click(await screen.findByText("服务器 / 电源", { selector: ".ant-select-item-option-content" }));
  fireEvent.change(screen.getByRole("textbox", { name: "补判原因" }), { target: { value: "核对实物" } });
  fireEvent.click(screen.getByRole("button", { name: "确认补判" }));
  if (legacy) {
    await waitFor(() => expect(mocks.review).toHaveBeenCalledWith("i1", "l1", {
      project_id: "p1", action: "project_category", expected_issue_version: 2, expected_line_version: 1,
      category_id: 5, reason: "核对实物", idempotency_key: expect.any(String),
    }));
  } else {
    await waitFor(() => expect(mocks.resolveCategory).toHaveBeenCalledWith("pending", {
      project_id: "p1", version: 6, category_id: 5, reason: "核对实物", idempotency_key: expect.any(String),
    }));
  }
  expect(onChanged).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "查看全部领用" }));
  expect(clear).toHaveBeenCalledTimes(1);
});


it.each(["link", "sync_quantity"])("仓库核对 %s 只提交本次操作，保留发货来源", async (action) => {
  localStorage.setItem("role", "admin");
  localStorage.setItem("permissions", JSON.stringify({ action_maintenance_site_issue_manage: true, data_purchase_cost: true }));
  mocks.search.mockResolvedValue({ data: { total: 1, rows: [{
    issue_id: "i1", issue_no: "LY-1", source: "site_issue_v2", version: 7, workflow_status: "confirmed", project_id: "p1",
    lines: [{ issue_line_id: "l1", version: 3, quantity: "2", pn: "PN-2", delivery_line_id: "d1", source_order_id: "original",
      obligation_mismatch: { version: 5, source_quantity: "4" }, return_requirement: { requirement_status: "required" } }],
  }] } });
  mocks.demands.mockResolvedValue({ data: { rows: [{ source_order_id: "verified", order_no: "WBDD-A" }] } });
  mocks.review.mockResolvedValue({ data: { changed: true } });
  const onChanged = vi.fn().mockResolvedValue(true);
  render(<SiteReturnTab projectId="p1" exportBase="项目" canUpload={false}
    onChanged={onChanged} registerRefresh={vi.fn()} />);
  fireEvent.click(await screen.findByRole("button", { name: action === "link" ? "核对需求单" : "同步冻结数量" }));
  if (action === "link") {
    fireEvent.mouseDown(await screen.findByRole("combobox", { name: "核对后关联需求单" }));
    fireEvent.click(await screen.findByText("WBDD-A", { selector: ".ant-select-item-option-content" }));
  }
  fireEvent.change(screen.getByRole("textbox", { name: "仓库核对原因" }), { target: { value: "核对仓单" } });
  fireEvent.click(screen.getByRole("button", { name: "确认核对" }));
  await waitFor(() => expect(mocks.review).toHaveBeenCalledWith("i1", "l1", {
    project_id: "p1", expected_issue_version: 7, expected_line_version: 3, action,
    ...(action === "link" ? { demand_order_id: "verified", demand_order_no: "WBDD-A" }
      : { expected_obligation_version: 5 }), reason: "核对仓单", idempotency_key: expect.any(String),
  }));
  expect(onChanged).toHaveBeenCalledTimes(1);
});
