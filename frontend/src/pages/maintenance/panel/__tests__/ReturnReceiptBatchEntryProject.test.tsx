import {
  mocks, networkError, deferred, previewAndSetReturnType, deferredCall,
} from "./ReturnReceiptBatchEntry.fixtures";
import { renderWithoutMotion as render } from "../../../../test/antdRender";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import ReturnReceiptBatchEntry from "../ReturnReceiptBatchEntry";

describe("ReturnReceiptBatchEntry 项目切换与卸载", () => {
  beforeEach(() => {
    mocks.createReturnReceipt.mockReset();
  });

  it("提交在途时切换项目：旧回调作废不发后续行；P2 开始在途后 P1 迟到 resolve，P2 仍锁定无污染", async () => {
    // P1 两行：第一行挂起（在途），第二行不该发出
    const p1d = deferredCall();
    const { rerender } = render(<ReturnReceiptBatchEntry projectId="p-1" onDone={vi.fn()} />);
    fireEvent.click(screen.getAllByRole("button", { name: /批\s*量\s*录\s*入/ })[0]);
    fireEvent.change(await screen.findByRole("textbox"), {
      target: { value: "PN-1,SN-A\nPN-1,SN-B" },
    });
    previewAndSetReturnType();
    await waitFor(() => expect(screen.getByText("共 2 行，合计 2 件")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "登记 2 条" }));
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(1));
    expect(mocks.createReturnReceipt.mock.calls[0][0]).toBe("p-1");

    // 切到 P2：弹窗关闭、在途 P1 会话作废（迟到也不许写状态）
    rerender(<ReturnReceiptBatchEntry projectId="p-2" onDone={vi.fn()} />);
    await waitFor(() => expect(screen.queryByText("提交中…")).toBeNull());

    // P2 开始自己的提交（busy 锁必须可用，不被 P1 的存在卡死）
    mocks.createReturnReceipt.mockImplementationOnce(() => new Promise(() => {})); // P2 永远在途
    fireEvent.click(screen.getAllByRole("button", { name: /批\s*量\s*录\s*入/ })[0]);
    fireEvent.change(await screen.findByRole("textbox"), {
      target: { value: "PN-2,SN-C" },
    });
    previewAndSetReturnType();
    await waitFor(() => expect(screen.getByText("共 1 行，合计 1 件")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "登记 1 条" }));
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(2));
    expect(mocks.createReturnReceipt.mock.calls[1][0]).toBe("p-2");

    // P1 的迟到响应此刻才回来：不许清 P2 的锁、不许写 P2 状态、不许发 P1 第二行
    await act(async () => { p1d.resolve({ data: { replayed: false, receipt_id: "r-1" } }); });
    expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(2);
    expect(screen.getByText("提交中…")).toBeTruthy(); // P2 仍在提交中被锁定

    // P2 在途时点关闭无效（busy 锁属于 P2 自己）
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByText("提交中…")).toBeTruthy();
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("unmount 后旧 Promise resolve 不继续第二行、不写状态", async () => {
    const d = deferredCall();
    const { unmount } = render(<ReturnReceiptBatchEntry projectId="p-1" onDone={vi.fn()} />);
    fireEvent.click(screen.getAllByRole("button", { name: /批\s*量\s*录\s*入/ })[0]);
    fireEvent.change(await screen.findByRole("textbox"), {
      target: { value: "PN-1,SN-A\nPN-1,SN-B" },
    });
    previewAndSetReturnType();
    await waitFor(() => expect(screen.getByText("共 2 行，合计 2 件")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "登记 2 条" }));
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(1));

    unmount();
    await act(async () => { d.resolve({ data: { replayed: false, receipt_id: "r-1" } }); });
    // 第二行绝不再发
    expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(1);
  });

  it("结果未知时切换项目：旧会话与结果清空，新项目新批次同内容行拿全新 key", async () => {
    mocks.createReturnReceipt.mockRejectedValueOnce(networkError());
    const { rerender } = render(<ReturnReceiptBatchEntry projectId="p-1" onDone={vi.fn()} />);
    fireEvent.click(screen.getAllByRole("button", { name: /批\s*量\s*录\s*入/ })[0]);
    fireEvent.change(await screen.findByRole("textbox"), {
      target: { value: "PN-1,SN-A" },
    });
    previewAndSetReturnType();
    await waitFor(() => expect(screen.getByText("共 1 行，合计 1 件")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "登记 1 条" }));
    await waitFor(() => expect(screen.getByText("结果未知")).toBeTruthy());
    const oldKey = mocks.createReturnReceipt.mock.calls[0][1].idempotency_key;

    rerender(<ReturnReceiptBatchEntry projectId="p-2" onDone={vi.fn()} />);
    await waitFor(() => expect(screen.queryByText("结果未知")).toBeNull());

    mocks.createReturnReceipt.mockResolvedValueOnce({ data: { replayed: false, receipt_id: "r-2" } });
    fireEvent.click(screen.getAllByRole("button", { name: /批\s*量\s*录\s*入/ })[0]);
    fireEvent.change(await screen.findByRole("textbox"), {
      target: { value: "PN-1,SN-A" },
    });
    previewAndSetReturnType();
    await waitFor(() => expect(screen.getByText("共 1 行，合计 1 件")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "登记 1 条" }));
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(2));
    expect(mocks.createReturnReceipt.mock.calls[1][0]).toBe("p-2");
    expect(mocks.createReturnReceipt.mock.calls[1][1].idempotency_key).not.toBe(oldKey);
    await waitFor(() => expect(screen.getByText("已登记")).toBeTruthy());
  });
});


describe("D-31 批量录入容量", () => {
  beforeEach(() => { mocks.createReturnReceipt.mockReset(); });
  it("首批后按需查全量标签，后页失败可重试，草稿重开按身份重核容量", async () => {
    const candidate = (id: string, max = "3") => ({
      source_order_id: id, order_no: `WBDD-${id}`, basis_state: "complete",
      remaining_qty: max, max_qty: max, demand_qty: "3", received_qty: "0",
    });
    const secondPage = deferred<unknown>();
    mocks.demands.mockClear()
      .mockResolvedValueOnce({ data: { rows: [candidate("first")], total: 2 } })
      .mockReturnValueOnce(secondPage.promise)
      .mockResolvedValueOnce({ data: { rows: [{ ...candidate("target"), order_date: "2026-12-01" }], total: 2 } })
      .mockResolvedValueOnce({ data: { rows: [candidate("first")], total: 2 } })
      .mockResolvedValueOnce({ data: { rows: [candidate("target", "1")], total: 1 } });
    render(<ReturnReceiptBatchEntry projectId="p-1" onDone={vi.fn()} />);
    const open = () => fireEvent.click(screen.getByRole("button", { name: /批\s*量\s*录\s*入/ }));
    open();
    const picker = await screen.findByRole("combobox", { name: "本批需求单（可选）" });
    fireEvent.mouseDown(picker);
    expect(await screen.findByText("WBDD-first · 剩余可录 3")).toBeInTheDocument();
    expect(mocks.demands).toHaveBeenCalledTimes(1);
    fireEvent.change(picker, { target: { value: "2026-12" } });
    expect(await screen.findByText(/已加载 1 \/ 2/)).toBeInTheDocument();
    await act(async () => secondPage.reject(new Error("down")));
    fireEvent.click(await screen.findByRole("button", { name: "重新加载需求单" }));
    fireEvent.click(await screen.findByText("WBDD-target（2026-12-01） · 剩余可录 3"));
    expect(mocks.demands.mock.calls.map(([, input]) => input.page)).toEqual([1, 2, 2]);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "PN-A,qty:2" } });
    fireEvent.click(screen.getByRole("button", { name: /取\s*消/ }));
    open();
    expect(await screen.findByText(/本次最多可录入 1，当前提交 2/)).toBeInTheDocument();
    expect(mocks.demands).toHaveBeenCalledWith("p-1", expect.objectContaining({ q: "target" }));
  });
  it("本批关联下拉显示剩余、过滤满额，并按批内累计预检", async () => {
    mocks.demands.mockResolvedValue({ data: { rows: [
      { source_order_id: "d1", order_no: "WBDD-OPEN", order_date: null, demand_qty: "10.000", received_qty: "9.000", remaining_qty: "1.000", max_qty: "1.000", basis_state: "complete", is_current: false },
      { source_order_id: "d2", order_no: "WBDD-FULL", order_date: null, demand_qty: "10.000", received_qty: "10.000", remaining_qty: "0.000", max_qty: "0.000", basis_state: "complete", is_current: false },
    ], total: 2 } });
    render(<ReturnReceiptBatchEntry projectId="p-1" onDone={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /批\s*量\s*录\s*入/ }));
    fireEvent.mouseDown(await screen.findByRole("combobox", { name: "本批需求单（可选）" }));
    fireEvent.click(await screen.findByText("WBDD-OPEN · 剩余可录 1", { selector: ".ant-select-item-option-content" }));
    expect(screen.queryByText(/WBDD-FULL/, { selector: ".ant-select-item-option-content" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "PN-A,qty:1\nPN-B,qty:1" } });
    previewAndSetReturnType();
    expect(await screen.findByText(/本次最多可录入 1，当前提交 2/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "登记 2 条" })).toBeDisabled();
    expect(mocks.createReturnReceipt).not.toHaveBeenCalled();
  });
  it.each([
    ["return_capacity_exceeded", "需求单 WBDD-OPEN 下单量 10，已收 10，本次最多还能录入 0，当前提交 1"],
    ["return_receipt_data_busy", "维保数据正在更新，请稍后重试"],
  ])("%s 后批量登记原样重试，保留幂等键和需求单", async (code, message) => {
    mocks.createReturnReceipt.mockReset();
    mocks.demands.mockResolvedValue({ data: { rows: [{ source_order_id: "d1", order_no: "WBDD-OPEN", order_date: null, demand_qty: "10.000", received_qty: "9.000", remaining_qty: "1.000", max_qty: "1.000", basis_state: "complete", is_current: false }], total: 1 } });
    mocks.createReturnReceipt.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code, message } } } })
      .mockResolvedValueOnce({ data: { replayed: false, receipt_id: "r1" } });
    render(<ReturnReceiptBatchEntry projectId="p-1" onDone={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /批\s*量\s*录\s*入/ }));
    fireEvent.mouseDown(await screen.findByRole("combobox", { name: "本批需求单（可选）" }));
    fireEvent.click(await screen.findByText("WBDD-OPEN · 剩余可录 1", { selector: ".ant-select-item-option-content" }));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "PN-A,qty:1" } });
    previewAndSetReturnType();
    fireEvent.click(screen.getByRole("button", { name: "登记 1 条" }));
    expect(await screen.findByText(message)).toBeInTheDocument();
    const original = mocks.createReturnReceipt.mock.calls[0][1];
    expect(original.wbdd_no).toBe("WBDD-OPEN");
    expect(original.source_order_id).toBe("d1");
    fireEvent.click(screen.getByRole("button", { name: "重试 1 条" }));
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(2));
    expect(mocks.createReturnReceipt.mock.calls[1][1]).toEqual(original);
  });

});
