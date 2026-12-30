import {
  mocks, receipt, summary, busyError, deferred,
} from "./ReturnReceiptsSection.fixtures";
import { act, fireEvent, render, screen, waitFor, within } from "../../../../test/antdRender";
import { describe, expect, it } from "vitest";
import ReturnReceiptsSection from "../ReturnReceiptsSection";
import type { PanelRefresh } from "../panelUtils";

describe("返还台账的项目权限与请求失效", () => {
  it.each(["候选", "保存"])("转移%s被拒先隐藏原项目，原项目也被拒后不能恢复台账或编辑", async (step) => {
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByText("修改"));
    const dialog = within(screen.getByRole("dialog"));
    const source = deferred<unknown>();
    mocks.summary.mockReturnValue(source.promise);
    const error = { response: { status: step === "候选" ? 404 : 403 } };
    if (step === "候选") mocks.demands.mockRejectedValueOnce(error);
    else mocks.update.mockRejectedValueOnce(error);
    fireEvent.mouseDown(dialog.getByLabelText(/项目（转移/));
    fireEvent.click(await screen.findByText("目标项目 · P2"));
    if (step === "保存") {
      fireEvent.change(dialog.getByLabelText(/修改原因/), { target: { value: "转移" } });
      fireEvent.click(dialog.getByText("保存修改"));
      await waitFor(() => expect(mocks.update).toHaveBeenCalledOnce());
    }
    await waitFor(() => expect(mocks.summary).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("PN-1")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText("登记返还")).toBeNull();
    expect(mocks.summary.mock.calls.map(([id]) => id)).toEqual(["p1", "p1"]);
    await act(async () => { source.reject({ response: { status: 403 } }); });
    expect(screen.queryByText("PN-1")).toBeNull();
    expect(screen.queryByText("旧备注")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
    mocks.summary.mockResolvedValue({ data: summary });
    fireEvent.click(screen.getByText("重新加载"));
    await screen.findByText("PN-1");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it.each(["换账号", "读取异常"])("转移被拒后原项目复核期间%s，不恢复原表单", async (step) => {
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByText("修改"));
    const source = deferred<unknown>();
    mocks.summary.mockReturnValue(source.promise);
    mocks.demands.mockRejectedValueOnce({ response: { status: 403 } });
    fireEvent.mouseDown(screen.getByLabelText(/项目（转移/));
    fireEvent.click(await screen.findByText("目标项目 · P2"));
    await waitFor(() => expect(mocks.summary).toHaveBeenCalledTimes(2));
    if (step === "换账号") localStorage.setItem("token", "changed");
    await act(async () => {
      if (step === "换账号") source.resolve({ data: summary });
      else source.reject(new Error("down"));
    });
    expect(screen.queryByText("PN-1")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it.each(["满额", "余量不足", "明确拒绝"])("登记重试时原需求单%s，仅允许结果未知的原载荷按原键核实", async (scenario) => {
    let rejectMatch!: (reason: unknown) => void;
    mocks.create.mockRejectedValueOnce(scenario === "明确拒绝" ? busyError : new Error("timeout"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByText("登记返还"));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.mouseDown(dialog.getByLabelText(/维保需求单（可选/));
    fireEvent.click(await screen.findByText(/WBDD-1.*剩余可录/));
    mocks.demands.mockReturnValueOnce(new Promise((_resolve, reject) => { rejectMatch = reject; }));
    fireEvent.click(dialog.getByText("选择测试返件"));
    fireEvent.change(dialog.getByRole("spinbutton"), { target: { value: "18" } });
    fireEvent.click(dialog.getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.click(dialog.getByRole("button", { name: /^登\s*记$/ }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledOnce());
    await act(async () => { rejectMatch({ response: { status: 403 } }); });
    const rows = scenario === "余量不足" ? [{ source_order_id: "d1", order_no: "WBDD-1", remaining_qty: "1", max_qty: "1", basis_state: "complete" }] : [];
    mocks.demands.mockResolvedValue({ data: { rows, total: rows.length } });
    fireEvent.click(screen.getByText("重试加载需求单"));
    const resumed = within(await screen.findByRole("dialog"));
    const submit = resumed.getByRole("button", { name: /^登\s*记$/ });
    const note = resumed.getByPlaceholderText("现场说明");
    fireEvent.change(note, { target: { value: "不同载荷" } });
    fireEvent.click(submit);
    expect(await resumed.findByText(/容量暂不可核对|本次最多可录入 1/)).toBeInTheDocument();
    expect(mocks.create).toHaveBeenCalledOnce();
    fireEvent.change(note, { target: { value: "" } });
    await act(async () => { fireEvent.click(submit); });
    if (scenario === "明确拒绝") {
      expect(mocks.create).toHaveBeenCalledOnce();
    } else {
      expect(mocks.create).toHaveBeenCalledTimes(2);
      expect(mocks.create.mock.calls[1]).toEqual(mocks.create.mock.calls[0]);
      expect(mocks.create.mock.calls[1][1]).toMatchObject({ source_order_id: "d1", wbdd_no: "WBDD-1" });
    }
  });

  it.each([["登记返还", 403], ["批量录入", 404]] as const)("%s 的候选拒绝后立即撤回台账，不能被迟到的刷新或审计恢复", async (entry, status) => {
    let refresh!: PanelRefresh;
    const lateList = deferred<unknown>();
    const lateAudit = deferred<unknown>();
    mocks.audit.mockReturnValueOnce(lateAudit.promise);
    mocks.demands.mockRejectedValueOnce({ response: { status } });
    render(<ReturnReceiptsSection projectId="p1" registerRefresh={(_key, reader) => { if (reader) refresh = reader; }} />);
    await screen.findByText("PN-1");
    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    expect(screen.getByText("批量修改")).toBeInTheDocument();
    mocks.search.mockReturnValueOnce(lateList.promise);
    await act(async () => { void refresh(); });
    fireEvent.click(screen.getByRole("button", { name: "历史" }));
    await act(async () => { fireEvent.click(screen.getByText(entry)); });
    expect(screen.queryByText("PN-1")).toBeNull();
    expect(screen.queryByText("项目累计实收（全部类型）")).toBeNull();
    expect(screen.queryByText("批量修改")).toBeNull();
    expect(screen.queryByText("登记返还")).toBeNull();
    expect(screen.queryAllByRole("dialog")).toHaveLength(0);
    await act(async () => {
      lateList.resolve({ data: { items: [receipt], total: 1 } });
      lateAudit.resolve({ data: { items: [{ action: "create", reason: "旧审计" }] } });
    });
    expect(screen.queryByText("旧审计")).toBeNull();
    expect(screen.queryByText("PN-1")).toBeNull();
    mocks.search.mockResolvedValueOnce({ data: { items: [{ ...receipt, pn: "PN-RELOADED" }], total: 1 } });
    await act(async () => { await refresh(); });
    expect(await screen.findByText("PN-RELOADED")).toBeInTheDocument();
    expect(screen.queryByText("批量修改")).toBeNull();
  });

  it("刷新时即使列表未回包，汇总被拒也马上撤下旧台账", async () => {
    let refresh!: PanelRefresh;
    render(<ReturnReceiptsSection projectId="p1" registerRefresh={(_key, reader) => { if (reader) refresh = reader; }} />);
    await screen.findByText("PN-1");
    mocks.search.mockReturnValueOnce(deferred<unknown>().promise);
    mocks.summary.mockRejectedValueOnce({ response: { status: 403 } });
    await act(async () => { void refresh(); });
    expect(screen.queryByText("PN-1")).toBeNull();
    expect(screen.queryByText("只看有效")).toBeNull();
  });

  it("切换项目后新列表未返回时，不显示旧项目，也不接受原页面的刷新回调", async () => {
    let oldRefresh!: PanelRefresh;
    const { rerender } = render(<ReturnReceiptsSection projectId="p1"
      registerRefresh={(_key, reader) => { if (reader) oldRefresh = reader; }} />);
    await screen.findByText("PN-1");
    mocks.search.mockReturnValueOnce(deferred<unknown>().promise);
    rerender(<ReturnReceiptsSection projectId="p2" />);
    expect(screen.queryByText("PN-1")).toBeNull();
    await act(async () => { await oldRefresh(); });
    expect(mocks.search).toHaveBeenCalledTimes(2);
  });

  it("单条登记响应丢失后候选被拒，再授权后保留原关联和幂等键", async () => {
    let rejectMatch!: (reason: unknown) => void;
    mocks.create.mockRejectedValueOnce(new Error("timeout"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByText("登记返还"));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.mouseDown(dialog.getByLabelText(/维保需求单（可选/));
    fireEvent.click(await screen.findByText(/WBDD-1.*剩余可录/));
    mocks.demands.mockReturnValueOnce(new Promise((_resolve, reject) => { rejectMatch = reject; }));
    fireEvent.click(dialog.getByText("选择测试返件"));
    fireEvent.change(dialog.getByRole("spinbutton"), { target: { value: "3" } });
    fireEvent.click(dialog.getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.click(dialog.getByRole("button", { name: /^登\s*记$/ }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledOnce());
    await act(async () => { rejectMatch({ response: { status: 403 } }); });
    fireEvent.click(screen.getByText("重试加载需求单"));
    const resumed = within(await screen.findByRole("dialog"));
    await resumed.findByText(/已收 2/);
    fireEvent.click(resumed.getByRole("button", { name: /^登\s*记$/ }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(2));
    expect(mocks.create.mock.calls[1]).toEqual(mocks.create.mock.calls[0]);
    expect(mocks.create.mock.calls[0][1].source_order_id).toBe("d1");
  });

  it("批量拒绝撤下台账，重新授权后原键重试仅发送未知和未完成行", async () => {
    mocks.create.mockResolvedValueOnce({ data: { receipt_id: "confirmed" } })
      .mockRejectedValueOnce(new Error("timeout"))
      .mockRejectedValueOnce({ response: { status: 403 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    await screen.findByText("PN-1");
    fireEvent.click(screen.getByText("批量录入"));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.change(dialog.getByRole("textbox"), { target: { value: "PN-OK,qty:1\nPN-UNKNOWN,qty:1\nPN-DENIED,qty:1" } });
    fireEvent.click(dialog.getByText("解析预览"));
    fireEvent.click(dialog.getByText("全部设为未使用备件退回"));
    fireEvent.click(dialog.getByText("登记 3 条"));
    fireEvent.click(await screen.findByText("重新加载"));
    fireEvent.click(await screen.findByText("批量录入"));
    expect(screen.getByRole("button", { name: "新批次" })).toBeDisabled();
    expect(mocks.create).toHaveBeenCalledTimes(3);
    fireEvent.click(screen.getByText("重试 2 条"));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(5));
    expect(mocks.create.mock.calls.slice(3)).toEqual(mocks.create.mock.calls.slice(1, 3));
  });

  it("转移目标被拒后改回原项目，保留原关联", async () => {
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByText("修改"));
    const initial = within(screen.getByRole("dialog"));
    mocks.demands.mockRejectedValueOnce({ response: { status: 404 } });
    fireEvent.mouseDown(initial.getByLabelText(/项目（转移/));
    fireEvent.click(await screen.findByText("目标项目 · P2"));
    await screen.findByText("重试加载需求单");
    const dialog = within(screen.getByRole("dialog"));
    await dialog.findByText("重试加载需求单");
    fireEvent.mouseDown(dialog.getByLabelText(/项目（转移/));
    fireEvent.click(await screen.findByText("原项目 · P1", { selector: ".ant-select-item-option-content" }));
    fireEvent.change(dialog.getByLabelText(/修改原因/), { target: { value: "核对" } });
    fireEvent.click(dialog.getByText("保存修改"));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledOnce());
    expect(mocks.update.mock.calls[0][1].source_order_id).toBe("d1");
  });

  it.each(["修改", "作废"])("单笔%s被拒后撤下台账并使表单失效", async (action) => {
    const api = action === "修改" ? mocks.update : mocks.voidReceipt;
    api.mockRejectedValueOnce({ response: { status: 404 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: action }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.change(action === "修改" ? dialog.getByLabelText(/修改原因/) : dialog.getByPlaceholderText(/作废原因/), { target: { value: "核对" } });
    fireEvent.click(dialog.getByRole("button", { name: action === "修改" ? "保存修改" : "确认作废" }));
    await waitFor(() => expect(api).toHaveBeenCalledOnce());
    expect(screen.queryByText("PN-1")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it.each(["修改", "作废"])("单笔%s提交前权限已变，未收到 storage 事件也不能发送", async (action) => {
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: action }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.change(action === "修改" ? dialog.getByLabelText(/修改原因/) : dialog.getByPlaceholderText(/作废原因/), { target: { value: "核对" } });
    localStorage.setItem("permissions", "{}");
    await act(async () => { fireEvent.click(dialog.getByRole("button", { name: action === "修改" ? "保存修改" : "确认作废" })); });
    expect(screen.queryByText("PN-1")).toBeNull();
    expect(mocks.update).not.toHaveBeenCalled();
    expect(mocks.voidReceipt).not.toHaveBeenCalled();
  });

  it("转移目标不可见不清除原项目，重试后需明确确认不关联", async () => {
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const initial = within(screen.getByRole("dialog"));
    mocks.demands.mockRejectedValueOnce({ response: { status: 403 } });
    fireEvent.mouseDown(initial.getByLabelText(/项目（转移/));
    fireEvent.click(await screen.findByText("目标项目 · P2"));
    await screen.findByText("重试加载需求单");
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.click(await dialog.findByText("重试加载需求单"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledTimes(4));
    expect(screen.getByText("PN-1")).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "保存修改" })).toBeDisabled();
    fireEvent.click(dialog.getByText("确认不关联"));
    expect(dialog.getByRole("button", { name: "保存修改" })).toBeEnabled();
  });

  it("单条登记校验过程中切号，旧表单不得以新会话发出", async () => {
    localStorage.setItem("token", "original");
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("radio", { name: "未使用备件退回" }));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /^登\s*记$/ }));
      localStorage.setItem("token", "other");
    });
    expect(mocks.create).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
