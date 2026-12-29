import {
  mocks, receipt, summary, busyMessage, busyError,
} from "./ReturnReceiptsSection.fixtures";
import { act, fireEvent, render, screen, waitFor, within } from "../../../../test/antdRender";
import { describe, expect, it, vi } from "vitest";
import ReturnReceiptsSection from "../ReturnReceiptsSection";
import type { PanelRefresh, RegisterPanelRefresh } from "../panelUtils";

describe("返还台账的登记、更正与筛选", () => {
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
});
