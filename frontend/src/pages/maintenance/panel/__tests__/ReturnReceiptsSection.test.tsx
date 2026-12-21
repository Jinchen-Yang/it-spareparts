import { act, cleanup, fireEvent, render, screen, waitFor, within } from "../../../../test/antdRender";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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
import ReturnReceiptsSection from "../ReturnReceiptsSection";
import type { PanelRefresh, RegisterPanelRefresh } from "../panelUtils";
const receipt = { receipt_id: "r1", project_id: "p1", source: "manual", source_order_id: "d1", order_no: "WBDD-1", batch_id: null,
  head_no: "MANUAL-1", part_id: 12, pn: "PN-1", description: "旧描述", qty: "2.000", condition: "坏品", note: "旧备注", evidence_ref: "旧凭据",
  occurred_at: null, line_status: "active", version: 3, created_by: "实名用户", created_at: null, updated_by: null, updated_at: null, voided_by: null, voided_at: null, void_reason: null };
const summary = { project_id: "p1", project_total_qty: "2", unassigned_qty: "0", by_demand: [{ source_order_id: "d1", order_no: "WBDD-1", qty: "2" }] };
const busyMessage = "维保数据正在更新，请稍后重试";
const busyError = { response: { status: 409, data: { detail: { code: "return_receipt_data_busy", message: busyMessage } } } };
function deferred<T>() { let resolve!: (v: T) => void; const promise = new Promise<T>((r) => { resolve = r; }); return { promise, resolve }; }
beforeEach(() => {
  vi.clearAllMocks(); localStorage.clear(); localStorage.setItem("permissions", JSON.stringify({ action_maintenance_bad_return_manage: true }));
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

describe("返还台账的登记、更正和加载恢复", () => {
  it("从核对清单按稳定身份定位返还行并可清除筛选", async () => {
    const clear = vi.fn();
    const view = render(<ReturnReceiptsSection projectId="p1" focusReceiptId="r1" onClearFocus={clear} />);
    await screen.findByText("PN-1");
    expect(mocks.search).toHaveBeenCalledWith("p1", expect.objectContaining({ page: 1, receipt_id: "r1" }));
    expect(screen.queryByText("按需求单核对实收")).toBeNull();
    expect(screen.queryByPlaceholderText("搜索返件 PN、凭据或备注")).toBeNull();
    expect(screen.queryByRole("combobox", { name: "返还一级品类" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "查看全部返还" }));
    expect(clear).toHaveBeenCalledOnce();
    view.rerender(<ReturnReceiptsSection projectId="p1" />);
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith("p1", { page: 1, page_size: 20, line_status: "active" }));
    expect(screen.getAllByRole("button", { name: "查看明细" })).toHaveLength(2);
  });
  it("确认导入原小数时不提交修改数量，保留版本与原因", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, source: "rkd_import", qty: "0.500", review_required: true }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.click(dialog.getByRole("checkbox", { name: /确认原数量 0.5/ }));
    fireEvent.change(dialog.getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "原数正确" } });
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, source: "rkd_import", qty: "0.500", review_required: false, version: 4 }], total: 1 } });
    fireEvent.click(dialog.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({ confirm_qty: true, version: 3, reason: "原数正确" })));
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("qty");
    for (const key of ["pn", "part_id", "description"]) {
      expect(mocks.update.mock.calls[0][1]).not.toHaveProperty(key);
    }
    await waitFor(() => expect(screen.queryByText("待审")).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "修改" }));
    expect(screen.queryByRole("checkbox", { name: /确认原数量/ })).toBeNull();
    expect(screen.getByRole("spinbutton")).toHaveValue("0.5");
  });
  it("需求单号为空仍按稳定身份显示关联，原始凭据为空时可核对返还记录", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, order_no: "", head_no: "", evidence_ref: null }], total: 1 } });
    mocks.summary.mockResolvedValue({ data: { ...summary, by_demand: [{ ...summary.by_demand[0], order_no: "" }] } });
    render(<ReturnReceiptsSection projectId="p1" />);
    const row = (await screen.findByText("PN-1")).closest("tr")!;
    expect(within(row).getByText("无单号 · ID d1")).toBeInTheDocument();
    expect(within(row).getByText("返还记录 r1")).toBeInTheDocument();
    expect(within(row).queryByText("未关联")).toBeNull();
  });
  it("异常数量不参与小计，允许同单更正并由服务端重核容量", async () => {
    mocks.summary.mockResolvedValue({ data: { ...summary, project_total_qty: null, by_demand: [{ ...summary.by_demand[0], qty: null }] } });
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, qty: "NaN", review_required: true }], total: 1 } });
    mocks.demands.mockResolvedValue({ data: { rows: [{ source_order_id: "d1", order_no: "WBDD-1", basis_state: "incomplete", max_qty: null, is_current: true }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.queryByRole("checkbox", { name: /确认原数量/ })).toBeNull();
    expect(screen.queryByText(/NaN/)).toBeNull();
    fireEvent.change(dialog.getByRole("spinbutton"), { target: { value: "3" } });
    fireEvent.change(dialog.getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "清点" } });
    fireEvent.click(dialog.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({ qty: 3, source_order_id: "d1" })));
  });
  it("原关联失效时可转移项目并明确选择同号需求单", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, order_no: null, association_invalid: true,
      qty: "1.500", review_required: true, return_type: null }], total: 1 } });
    mocks.demands.mockImplementation(async (projectId: string) => ({ data: { rows: projectId === "p1" ? [] :
      ["d1", "d2"].map(source_order_id => ({ source_order_id, order_no: "WBDD-1", duplicate_order_no: true,
        receiver_address: source_order_id === "d1" ? "东区一号仓" : "西区二号仓",
        max_qty: "5", remaining_qty: "5", basis_state: "complete" })), total: projectId === "p1" ? 0 : 2 } }));
    render(<ReturnReceiptsSection projectId="p1" focusReceiptId="r1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByText(/原需求单关联已失效/)).toBeInTheDocument();
    fireEvent.mouseDown(dialog.getByLabelText(/项目（转移/));
    fireEvent.click(await screen.findByText("目标项目 · P2"));
    expect(mocks.demands).toHaveBeenCalledWith("p2", expect.objectContaining({ receipt_id: "r1", transfer_from_project_id: "p1" }));
    fireEvent.mouseDown(dialog.getByLabelText(/维保需求单（可选/));
    const second = await screen.findByText(/WBDD-1.*d2/, { selector: ".ant-select-item-option-content" });
    expect(second).toHaveTextContent("西区二号仓");
    fireEvent.click(second);
    expect(await dialog.findByText(/西区二号仓/)).toBeInTheDocument();
    expect(dialog.queryByText(/东区一号仓/)).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.click(dialog.getByRole("checkbox", { name: /确认原数量/ }));
    fireEvent.change(dialog.getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "调整归属" } });
    fireEvent.click(dialog.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({
      project_id: "p2", wbdd_no: "WBDD-1", source_order_id: "d2", return_type: "unused", confirm_qty: true, version: receipt.version,
    })));
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("receiver_address");
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("qty");
  });
  it("转移时按服务端本行上限拦截增加，不把目标项目剩余额度当成本行上限", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, order_no: null, association_invalid: true }], total: 1 } });
    mocks.demands.mockImplementation(async (projectId: string) => ({ data: { rows: projectId === "p1" ? [] :
      [{ source_order_id: "d1", order_no: "WBDD-1", max_qty: "2", remaining_qty: "5", basis_state: "complete" }], total: projectId === "p1" ? 0 : 1 } }));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.mouseDown(dialog.getByLabelText(/项目（转移/));
    fireEvent.click(await screen.findByText("目标项目 · P2"));
    fireEvent.mouseDown(dialog.getByLabelText(/维保需求单（可选/));
    fireEvent.click(await screen.findByText(/WBDD-1/, { selector: ".ant-select-item-option-content" }));
    expect(await dialog.findByText(/本行最多可填 2/)).toBeInTheDocument();
    fireEvent.change(dialog.getByRole("spinbutton"), { target: { value: "3" } });
    fireEvent.change(dialog.getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "调整归属" } });
    fireEvent.click(dialog.getByRole("button", { name: "保存修改" }));
    expect(await dialog.findByText(/本次最多可录入 2/)).toBeInTheDocument();
    expect(mocks.update).not.toHaveBeenCalled();
  });
  it("登记返还必须明确选择返还类型，件况可独立留空", async () => {
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.click(dialog.getByText("选择测试返件"));
    fireEvent.change(dialog.getByRole("spinbutton"), { target: { value: "2" } });
    const submit = dialog.getByRole("button", { name: /^登\s*记$/ });
    fireEvent.click(submit);
    expect(await dialog.findByText("请选择返还类型")).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.click(submit);
    await waitFor(() => expect(mocks.create).toHaveBeenCalledWith("p1", expect.objectContaining({
      return_type: "unused", condition: null, qty: 2,
    })));
  });
  it("品类筛选回第一页并清除选择，父级读回保留已执行品类和未提交文字", async () => {
    let refresh!: PanelRefresh;
    mocks.search.mockResolvedValue({ data: { items: [receipt], total: 25 } });
    render(<ReturnReceiptsSection projectId="p1" registerRefresh={(_key, reader) => { if (reader) refresh = reader; }} />);
    await screen.findByText("PN-1");
    fireEvent.click(screen.getByTitle("Next Page"));
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith("p1", expect.objectContaining({ page: 2 })));
    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    expect(screen.getByRole("button", { name: "批量修改" })).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "返还一级品类" }));
    fireEvent.click(await screen.findByText("硬盘", { selector: ".ant-select-item-option-content" }));
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith("p1", expect.objectContaining({ category_major: "硬盘", page: 1 })));
    expect(screen.queryByRole("button", { name: "批量修改" })).not.toBeInTheDocument();
    const search = screen.getByPlaceholderText("搜索返件 PN、凭据或备注");
    fireEvent.change(search, { target: { value: "未提交文本" } });
    await act(async () => { await refresh(); });
    expect(mocks.search).toHaveBeenLastCalledWith("p1", expect.objectContaining({ category_major: "硬盘", page: 1 }));
    expect(mocks.search.mock.calls[mocks.search.mock.calls.length - 1]?.[1]).not.toHaveProperty("q");
    expect(search).toHaveValue("未提交文本");
  });
  it("收到时间按北京时间跨午夜换日", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, occurred_at: "2026-10-01T16:05:00Z" }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    expect(await screen.findByText("2026-10-02 00:05")).toBeInTheDocument();
  });
  it("登记动作置顶，返还记录先于需求单核对汇总", async () => {
    render(<ReturnReceiptsSection projectId="p1" />);
    const register = await screen.findByRole("button", { name: "登记返还" });
    const total = screen.getByText("项目累计实收（全部类型）");
    const receiptRow = screen.getByText("PN-1");
    const demandSummary = screen.getByText("按需求单核对实收");
    expect(register.compareDocumentPosition(total) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(receiptRow.compareDocumentPosition(demandSummary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("父级读回保留当前分页、已作废开关、搜索条件以及未提交的更正输入", async () => {
    let refresh!: PanelRefresh;
    const registerRefresh: RegisterPanelRefresh = (_key, read) => { if (read) refresh = read; };
    mocks.search.mockResolvedValue({ data: { items: [receipt], total: 25 } });
    render(<ReturnReceiptsSection projectId="p1" registerRefresh={registerRefresh} />);
    await screen.findByText("PN-1");
    fireEvent.click(screen.getByRole("button", { name: "只看有效" }));
    const search = screen.getByPlaceholderText("搜索返件 PN、凭据或备注");
    fireEvent.change(search, { target: { value: "已搜索凭据" } });
    fireEvent.keyDown(search, { key: "Enter", code: "Enter", charCode: 13 });
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith("p1", expect.objectContaining({ q: "已搜索凭据" })));
    fireEvent.click(screen.getByTitle("Next Page"));
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith("p1", expect.objectContaining({ page: 2 })));
    fireEvent.click(screen.getByRole("button", { name: "修改" }));
    const note = within(screen.getByRole("dialog")).getByLabelText("备注（可选）");
    fireEvent.change(note, { target: { value: "尚未保存的输入" } });
    await act(async () => { expect(await refresh()).toBe(true); });
    expect(mocks.search).toHaveBeenLastCalledWith("p1", { page: 2, page_size: 20, line_status: "all", q: "已搜索凭据" });
    expect(note).toHaveValue("尚未保存的输入");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it.each([
    ["响应丢失", new Error("network"), /登记失败，可原样重试/],
    ["数据忙", busyError, busyMessage],
  ])("%s后同一登记表单重试保持输入和幂等键", async (_failure, error, message) => {
    mocks.create.mockRejectedValueOnce(error);
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件")); fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.click(screen.getByRole("button", { name: /^登\s*记$/ }));
    expect(await screen.findByText(message)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^登\s*记$/ }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(2));
    expect(mocks.create.mock.calls[1]).toEqual(mocks.create.mock.calls[0]);
    expect(mocks.create.mock.calls[1][1].idempotency_key).toEqual(expect.any(String));
    expect(mocks.create.mock.calls[1][1]).toMatchObject({ qty: 3, pn: "RETURN-PN", condition: null, wbdd_no: null, return_type: "unused" });
  });
  it("单条修改遇到数据忙，保留原因、修改内容和版本供重试", async () => {
    mocks.update.mockRejectedValueOnce(busyError);
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = await screen.findByRole("dialog");
    const note = within(dialog).getByLabelText("备注（可选）");
    const reason = within(dialog).getByLabelText("修改原因（必填，留痕审计）");
    fireEvent.change(note, { target: { value: "新备注" } });
    fireEvent.change(reason, { target: { value: "核对后更正" } });
    const save = within(dialog).getByRole("button", { name: "保存修改" });
    fireEvent.click(save);
    expect(await within(dialog).findByText(busyMessage)).toBeInTheDocument();
    expect(note).toHaveValue("新备注");
    expect(reason).toHaveValue("核对后更正");
    fireEvent.click(save);
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(2));
    const original = ["r1", expect.objectContaining({ version: 3, note: "新备注", reason: "核对后更正" })];
    expect(mocks.update.mock.calls[0]).toEqual(original);
    expect(mocks.update.mock.calls[1]).toEqual(mocks.update.mock.calls[0]);
  });
  it("单条作废遇到数据忙，保留原因和版本供重试", async () => {
    mocks.voidReceipt.mockRejectedValueOnce(busyError);
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: /^作\s*废$/ }));
    const dialog = await screen.findByRole("dialog");
    const reason = within(dialog).getByPlaceholderText(/作废原因/);
    fireEvent.change(reason, { target: { value: "重复登记" } });
    const confirm = within(dialog).getByRole("button", { name: "确认作废" });
    fireEvent.click(confirm);
    expect(await screen.findByText(busyMessage)).toBeInTheDocument();
    expect(reason).toHaveValue("重复登记");
    fireEvent.click(confirm);
    await waitFor(() => expect(mocks.voidReceipt).toHaveBeenCalledTimes(2));
    const frozen = ["r1", { version: 3, reason: "重复登记" }];
    expect(mocks.voidReceipt.mock.calls).toEqual([frozen, frozen]);
  });
  it("清空可选字段发送显式 null，修改型号同时提交描述", async () => {
    render(<ReturnReceiptsSection projectId="p1" />); fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("备注（可选）"), { target: { value: "" } });
    fireEvent.change(within(dialog).getByLabelText("来源单号/凭据（可选）"), { target: { value: "" } });
    for (const clear of dialog.querySelectorAll(".ant-select-clear")) fireEvent.mouseDown(clear);
    fireEvent.click(within(dialog).getByText("选择测试返件"));
    fireEvent.change(within(dialog).getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "核对后更正" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalled());
    expect(mocks.update.mock.calls[0]).toEqual(["r1", expect.objectContaining({ version: 3, note: null, evidence_ref: null, wbdd_no: null, condition: null, pn: "RETURN-PN", description: "返件型号" })]);
  });
  it("转移项目清空原需求单并重新加载目标候选", async () => {
    render(<ReturnReceiptsSection projectId="p1" />); fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = screen.getByRole("dialog"); await waitFor(() => expect(mocks.projects).toHaveBeenCalled());
    fireEvent.mouseDown(within(dialog).getByLabelText(/项目（转移/)); fireEvent.click(await screen.findByText("目标项目 · P2"));
    fireEvent.change(within(dialog).getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "项目归属修正" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({ project_id: "p2", wbdd_no: null })));
    expect(mocks.demands).toHaveBeenCalledWith("p2", expect.anything());
  });
  it("需求单候选超过10页仍继续，失败有重试提示", async () => {
    mocks.demands.mockImplementation((_id, { page }: { page: number }) => Promise.resolve({ data: { rows: [{ order_no: `WBDD-${page}` }], total: 11 } }));
    render(<ReturnReceiptsSection projectId="p1" />);
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { page: 11, page_size: 100 }));
    mocks.demands.mockRejectedValue(new Error("down")); fireEvent.click(screen.getByRole("button", { name: "登记返还" }));
    expect(await screen.findByRole("button", { name: "重试加载需求单" })).toBeInTheDocument();
  });
  it("旧项目慢响应不会覆盖当前项目列表", async () => {
    const old = deferred<{ data: { items: typeof receipt[]; total: number } }>();
    mocks.search.mockImplementation((id) => id === "p1" ? old.promise : Promise.resolve({ data: { items: [{ ...receipt, pn: "NEW-PROJECT" }], total: 1 } }));
    const { rerender } = render(<ReturnReceiptsSection projectId="p1" />); rerender(<ReturnReceiptsSection projectId="p2" />);
    expect(await screen.findByText("NEW-PROJECT")).toBeInTheDocument();
    await act(async () => old.resolve({ data: { items: [receipt], total: 1 } })); expect(screen.queryByText("PN-1")).not.toBeInTheDocument();
  });
  it("加载失败不伪装空态，未关联汇总可筛选明细", async () => {
    mocks.search.mockRejectedValueOnce(new Error("down")); render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "重新加载" })); await screen.findByText("PN-1");
    const row = screen.getByText("未关联需求单", { selector: "td" }).closest("tr")!;
    fireEvent.click(within(row).getByRole("button", { name: "查看明细" }));
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith("p1", expect.objectContaining({ unassigned: true })));
  });
  it("历史失败可重试并展示数量以外的完整字段", async () => {
    mocks.audit.mockRejectedValueOnce(new Error("down")).mockResolvedValueOnce({ data: { items: [{ id: 1, project_id: "p1", action: "update", operated_by: "审计人员", operated_at: null, reason: "更换型号", before_json: { pn: "OLD-PN", note: "旧说明", project_id: "p0" }, after_json: { pn: "NEW-PN", note: null, project_id: "p1" } }] } });
    render(<ReturnReceiptsSection projectId="p1" />); fireEvent.click(await screen.findByRole("button", { name: "历史" }));
    fireEvent.click(await screen.findByRole("button", { name: "重新加载历史" }));
    expect(await screen.findByText("OLD-PN")).toBeInTheDocument(); expect(screen.getByText("NEW-PN")).toBeInTheDocument();
    expect(screen.getByText("旧说明")).toBeInTheDocument(); expect(screen.getByText("已清空 / 未填写")).toBeInTheDocument();
  });
  it("切换历史记录后旧请求不能覆盖新记录审计", async () => {
    const first = deferred<{ data: { items: unknown[] } }>();
    mocks.search.mockResolvedValue({ data: { items: [receipt, { ...receipt, receipt_id: "r2", pn: "PN-2" }], total: 2 } });
    mocks.audit.mockImplementation((id) => id === "r1" ? first.promise : Promise.resolve({ data: { items: [{ id: 2, project_id: "p1", action: "create", operated_by: "新记录操作人", reason: "新记录原因", before_json: null, after_json: null }] } }));
    render(<ReturnReceiptsSection projectId="p1" />);
    const history = await screen.findAllByRole("button", { name: "历史" });
    fireEvent.click(history[0]); fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(history[1]); expect(await screen.findByText("新记录原因")).toBeInTheDocument();
    await act(async () => first.resolve({ data: { items: [{ id: 1, project_id: "p1", action: "create", operated_by: "旧记录操作人", reason: "旧记录原因", before_json: null, after_json: null }] } }));
    expect(screen.queryByText("旧记录原因")).not.toBeInTheDocument(); expect(screen.getByText("新记录原因")).toBeInTheDocument();
  });
  it("需求单小数汇总保持源精度，不显示浮点尾差", async () => {
    mocks.summary.mockResolvedValue({ data: { ...summary, project_total_qty: "0.300", by_demand: [
      { source_order_id: "d1", order_no: "WBDD-1", qty: "0.100" },
      { source_order_id: "d2", order_no: "WBDD-2", qty: "0.200" },
    ] } });
    render(<ReturnReceiptsSection projectId="p1" />);
    await screen.findByText("PN-1");
    expect(screen.getAllByText("0.3")).toHaveLength(2);
    expect(screen.queryByText("0.30000000000000004")).not.toBeInTheDocument();
  });
  it("手工小数不会被静默取整或提交", async () => {
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "1.5" } });
    fireEvent.click(screen.getByRole("button", { name: /^登\s*记$/ }));
    expect(await screen.findByText("数量须为正整数，且不超过 99999999999")).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
    expect(screen.getByRole("spinbutton")).toHaveValue("1.5");
  });
  it("导入小数保留待审数量，无主数据原PN可修改其他字段", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, source: "rkd_import", qty: "0.500", part_id: null, condition: "其他来料件况", review_required: true }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    expect(screen.getByText("保留原返件 PN：PN-1")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "补充说明" } });
    fireEvent.click(screen.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalled());
    expect(mocks.update.mock.calls[0][1]).toMatchObject({ pn: "PN-1", part_id: null });
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("confirm_qty");
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("qty");
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("condition");
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("return_type");
  });
  it.each([
    [null, "待核对"],
    ["unused", "未使用备件退回"],
  ])("导入记录可补充或更正返还类型（原值 %s），不改件况和数量", async (returnType, label) => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, source: "rkd_import", return_type: returnType }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    expect(screen.getByRole("cell", { name: label })).toBeInTheDocument();
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("radio", { name: "未使用备件退回" })).toHaveProperty("checked", !!returnType);
    expect(dialog.getByRole("radio", { name: "换下来的旧件返还" })).not.toBeChecked();
    fireEvent.click(dialog.getByRole("radio", { name: "换下来的旧件返还" }));
    fireEvent.change(dialog.getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "实物核对" } });
    fireEvent.click(dialog.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({
      return_type: "replaced", version: 3, reason: "实物核对",
    })));
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("condition");
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("qty");
  });
  it("整机附属明细展开可查，原始数量不加进台账汇总", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, qty: "1.000", receipt_kind: "machine", components: [
      { row_id: "component-1", pn: "CHILD-PN", description: "附属内存", qty: "6.000", condition: "成品" },
    ] }], total: 1 } });
    mocks.summary.mockResolvedValue({ data: { ...summary, project_total_qty: "1.000", unassigned_qty: "1.000", by_demand: [] } });
    const { container } = render(<ReturnReceiptsSection projectId="p1" />);
    await screen.findByText("PN-1"); fireEvent.click(container.querySelector(".ant-table-row-expand-icon")!);
    expect(screen.getByText("整机附属明细（仅展示，不计入已返还数量）")).toBeInTheDocument();
    expect(screen.getByText("CHILD-PN")).toBeInTheDocument(); expect(screen.getByText("附属内存")).toBeInTheDocument();
    expect(screen.queryByText("7")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "修改" }));
    expect(screen.getByRole("spinbutton")).toBeDisabled();
    expect(screen.getByText("整机固定计 1 台，附属明细不累计")).toBeInTheDocument();
  });
  it("无管理权限仍可查看历史，但无登记、修改、作废或导入入口", async () => {
    localStorage.setItem("permissions", "{}"); render(<ReturnReceiptsSection projectId="p1" canImport />);
    expect(await screen.findByRole("button", { name: "历史" })).toBeInTheDocument();
    for (const name of ["登记返还", "修改", "作废", "导入入库单"]) expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  });
});

describe("返还台账姓名与 SN 展示", () => {
  it("显示账号姓名并优先展示逐件 SN，保留原凭据和备注", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, created_by: "13800000001", created_by_name: "合成登记人", serial_numbers: ["000007", "000008"], source_serial_number: "OLD-SN" }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    const name = await screen.findByText("合成登记人");
    const row = name.closest("tr")!;
    expect(within(row).queryByText("13800000001")).toBeNull();
    const serials = within(row).getByText(/000007\s+000008/);
    const cell = serials.closest("td")!;
    expect(cell.textContent).toContain("SN（2 个）000007\n000008");
    expect(cell.textContent!.indexOf("000007")).toBeLessThan(cell.textContent!.indexOf("旧凭据"));
    expect(within(cell).queryByText("OLD-SN")).toBeNull();
    expect(within(row).getByText("旧备注")).toBeTruthy();
  });

  it("导入记录展示来源 SN，未填姓名的数字账号不显示手机号", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, created_by: "13800000001", created_by_name: null, serial_numbers: [], source_serial_number: "000009" }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    expect(await screen.findByText("000009")).toBeTruthy();
    expect(screen.getByText("未填写姓名")).toBeTruthy();
    expect(screen.queryByText("13800000001")).toBeNull();
  });

  it("没有 SN 时回退凭据，再回退单号，旧姓名仍可显示", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, receipt_id: "evidence", pn: "PN-EVIDENCE" }, { ...receipt, receipt_id: "head", pn: "PN-HEAD", evidence_ref: null, head_no: "RKD-FALLBACK" }], total: 2 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    expect(await screen.findByText("RKD-FALLBACK")).toBeTruthy();
    expect(screen.getByText("旧凭据")).toBeTruthy();
    expect(screen.getAllByText("实名用户")).toHaveLength(2);
  });
});

describe("登记返还按 PN 建议需求单", () => {
  // 全量候选 3 张；「含此 PN」建议命中 WBDD-MATCH（stubDemands 控制 part_id 请求返回）
  const fullList = [
    { source_order_id: "d1", order_no: "WBDD-1", order_date: null },
    { source_order_id: "d2", order_no: "WBDD-2", order_date: "2026-08-01" },
    { source_order_id: "dm1", order_no: "WBDD-MATCH", order_date: "2026-09-01" },
  ].map((row) => ({ ...row, demand_qty: "20.000", received_qty: "2.000", remaining_qty: "18.000", max_qty: "18.000", basis_state: "complete", is_current: false }));
  const stubDemands = (matched: typeof fullList) => {
    mocks.demands.mockImplementation((_id: string, input: { part_id?: number } = {}) =>
      input.part_id
        ? Promise.resolve({ data: { rows: matched, total: matched.length, page: 1, page_size: 50 } })
        : Promise.resolve({ data: { rows: fullList, total: fullList.length, page: 1, page_size: 100 } }));
  };
  const openDemandSelect = (dialog: HTMLElement) => fireEvent.mouseDown(within(dialog).getByLabelText(/维保需求单（可选/));

  it("按单显示收货地址，切换到无地址的需求单后不保留上一单地址", async () => {
    const address = "合成市测试路 18 号 2 栋 301 室";
    const rows = [
      { ...fullList[0], receiver_address: address },
      { ...fullList[1], receiver_address: null },
    ];
    mocks.demands.mockResolvedValue({ data: { rows, total: rows.length } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    openDemandSelect(dialog);
    const first = await screen.findByText("WBDD-1 · 剩余可录 18", { selector: ".ant-select-item-option-content" });
    expect(first).toHaveTextContent(address);
    fireEvent.click(first);
    expect(await within(dialog).findByText(/合成市测试路/)).toHaveTextContent(address);
    openDemandSelect(dialog);
    const second = await screen.findByText(/WBDD-2.*剩余可录 18/, { selector: ".ant-select-item-option-content" });
    expect(second).not.toHaveTextContent("收货地址");
    fireEvent.click(second);
    await waitFor(() => expect(within(dialog).queryByText(/合成市测试路/)).not.toBeInTheDocument());
  });

  it("历史关联与新单同号时，编辑回显不借用新单地址", async () => {
    const rows = [
      { ...fullList[0], is_current: true, receiver_address: null, basis_state: "inactive" },
      { ...fullList[0], source_order_id: "new", receiver_address: "新单测试路 2 号" },
    ];
    mocks.demands.mockResolvedValue({ data: { rows, total: rows.length } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = screen.getByRole("dialog");
    expect(await within(dialog).findByText(/已收 2 \/ 下单 20/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/新单测试路/)).not.toBeInTheDocument();
  });

  it("转移项目时，等待新 PN 建议期间不显示原项目地址", async () => {
    const pending = deferred<{ data: { rows: unknown[]; total: number } }>();
    const previous = { ...fullList[0], receiver_address: "原项目测试路 1 号" };
    mocks.demands.mockImplementation((id, input) => {
      if (id === "p2" && input.part_id) return pending.promise;
      return Promise.resolve({ data: { rows: [id === "p1" ? previous : fullList[1]], total: 1 } });
    });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", expect.objectContaining({ part_id: 12 })));
    fireEvent.mouseDown(within(dialog).getByLabelText(/项目（转移/));
    fireEvent.click(await screen.findByText("目标项目 · P2"));
    openDemandSelect(dialog);
    expect(await screen.findByText(/WBDD-2.*剩余可录 18/)).toBeInTheDocument();
    expect(screen.queryByText(/原项目测试路/)).not.toBeInTheDocument();
    await act(async () => pending.resolve({ data: { rows: [], total: 0 } }));
  });

  it("选 PN 后按 part_id 拉建议，下拉出现「含此 PN」与「其他需求单」分组", async () => {
    stubDemands(fullList.filter((row) => row.order_no === "WBDD-MATCH"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { part_id: 12, page_size: 50 }));
    openDemandSelect(screen.getByRole("dialog"));
    expect(await screen.findByText("含此 PN", { selector: ".ant-select-item-group" })).toBeInTheDocument();
    expect(screen.getByText("其他需求单", { selector: ".ant-select-item-group" })).toBeInTheDocument();
    expect(screen.getByText("WBDD-MATCH（2026-09-01） · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    expect(screen.getByText("WBDD-1 · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    expect(screen.getByText("WBDD-2（2026-08-01） · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
  });

  it("按 PN 只命中一张同号单时展示稳定身份且不自动选单", async () => {
    const match = { ...fullList[0], duplicate_order_no: true };
    stubDemands([match]);
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { part_id: 12, page_size: 50 }));
    const dialog = screen.getByRole("dialog");
    openDemandSelect(dialog);
    expect(await screen.findByText("WBDD-1 · ID d1 · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    expect(within(dialog).queryByText(/WBDD-1/, { selector: ".ant-select-selection-item" })).toBeNull();
  });

  it("唯一匹配且需求单为空时预选该单，提交值即建议单", async () => {
    stubDemands(fullList.filter((row) => row.order_no === "WBDD-MATCH"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(within(dialog).getByText("WBDD-MATCH（2026-09-01） · 剩余可录 18", { selector: ".ant-select-selection-item" })).toBeInTheDocument());
    fireEvent.click(within(dialog).getByRole("radio", { name: "换下来的旧件返还" }));
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^登\s*记$/ }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));
    expect(mocks.create.mock.calls[0][1]).toMatchObject({ pn: "RETURN-PN", wbdd_no: "WBDD-MATCH", return_type: "replaced" });
  });

  it("用户已选其他需求单时 PN 建议绝不覆盖", async () => {
    stubDemands(fullList.filter((row) => row.order_no === "WBDD-MATCH"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    openDemandSelect(dialog);
    fireEvent.click(await screen.findByText("WBDD-2（2026-08-01） · 剩余可录 18", { selector: ".ant-select-item-option-content" }));
    await waitFor(() => expect(within(dialog).getByText("WBDD-2（2026-08-01） · 剩余可录 18", { selector: ".ant-select-selection-item" })).toBeInTheDocument());
    fireEvent.click(screen.getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { part_id: 12, page_size: 50 }));
    expect(within(dialog).queryByText("WBDD-MATCH（2026-09-01） · 剩余可录 18", { selector: ".ant-select-selection-item" })).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "1" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^登\s*记$/ }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));
    expect(mocks.create.mock.calls[0][1]).toMatchObject({ wbdd_no: "WBDD-2", source_order_id: "d2" });
  });

  it("选定 PN 但无匹配时在「含此 PN」分组下显示禁用提示项", async () => {
    stubDemands([]);
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { part_id: 12, page_size: 50 }));
    openDemandSelect(screen.getByRole("dialog"));
    expect(await screen.findByText("含此 PN", { selector: ".ant-select-item-group" })).toBeInTheDocument();
    const hint = screen.getByText("本项目无含此 PN 的需求单");
    expect(hint.closest(".ant-select-item-option")).toHaveClass("ant-select-item-option-disabled");
    expect(screen.getByText("其他需求单", { selector: ".ant-select-item-group" })).toBeInTheDocument();
  });

  it("未选 PN 时不带 part_id 请求，下拉维持全量单列表", async () => {
    stubDemands(fullList.filter((row) => row.order_no === "WBDD-MATCH"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalled());
    for (const call of mocks.demands.mock.calls) expect(call[1] ?? {}).not.toHaveProperty("part_id");
    openDemandSelect(screen.getByRole("dialog"));
    expect(await screen.findByText("WBDD-MATCH（2026-09-01） · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    expect(screen.queryByText("含此 PN", { selector: ".ant-select-item-group" })).not.toBeInTheDocument();
    expect(screen.queryByText("其他需求单", { selector: ".ant-select-item-group" })).not.toBeInTheDocument();
  });
});


describe("D-31 需求单容量候选", () => {
  const candidate = (order_no: string, received_qty: string, remaining_qty: string) => ({
    source_order_id: order_no, order_no, order_date: null, demand_qty: "10.000",
    received_qty, remaining_qty, max_qty: remaining_qty, basis_state: "complete", is_current: false,
  });

  it("新增下拉过滤满额与超额，展示剩余且超量不会发送登记", async () => {
    const rows = [candidate("WBDD-AVAILABLE", "9.000", "1.000"), candidate("WBDD-FULL", "10.000", "0.000"), candidate("WBDD-OVER", "12.000", "0.000")];
    mocks.demands.mockResolvedValue({ data: { rows, total: rows.length } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.mouseDown(within(dialog).getByLabelText(/维保需求单（可选/));
    const available = await screen.findByText(/WBDD-AVAILABLE.*剩余可录 1/, { selector: ".ant-select-item-option-content" });
    expect(screen.queryByText(/WBDD-FULL/, { selector: ".ant-select-item-option-content" })).not.toBeInTheDocument();
    expect(screen.queryByText(/WBDD-OVER/, { selector: ".ant-select-item-option-content" })).not.toBeInTheDocument();
    fireEvent.click(available);
    fireEvent.click(within(dialog).getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.click(within(dialog).getByText("选择测试返件"));
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^登\s*记$/ }));
    expect(await within(dialog).findByText(/本次最多可录入 1，当前提交 2/)).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });
  it("编辑保留当前满额单并传 receipt_id，排除自身后超量被拦，减量可提交", async () => {
    mocks.demands.mockImplementation((_project: string, input: { receipt_id?: string }) => Promise.resolve({ data: {
      rows: input.receipt_id ? [{ ...candidate("WBDD-1", "12.000", "0.000"), source_order_id: "d1", is_current: true, max_qty: "2.000" }] : [], total: input.receipt_id ? 1 : 0,
    } }));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", expect.objectContaining({ receipt_id: "r1" })));
    fireEvent.mouseDown(within(dialog).getByLabelText(/维保需求单（可选/));
    expect(await screen.findByText(/WBDD-1.*剩余可录 0.*当前关联/, { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "清点" } });
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "3" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存修改" }));
    expect(await within(dialog).findByText(/本次最多可录入 2，当前提交 3/)).toBeInTheDocument();
    expect(mocks.update).not.toHaveBeenCalled();
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "1" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({ qty: 1, wbdd_no: "WBDD-1" })));
  });

  it("服务端容量 409 中文原文在表单中明确显示", async () => {
    const message = "需求单 WBDD-1 下单量 10，已收 9，本次最多还能录入 1，当前提交 2";
    mocks.demands.mockResolvedValue({ data: { rows: [candidate("WBDD-1", "5.000", "5.000")], total: 1 } });
    mocks.create.mockRejectedValue({ response: { status: 409, data: { detail: { code: "return_capacity_exceeded", message } } } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.click(within(dialog).getByText("选择测试返件"));
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^登\s*记$/ }));
    expect(await within(dialog).findByText(message)).toBeInTheDocument();
  });

});
