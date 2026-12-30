import {
  mocks, httpError, busyMessage, busyError, capacityError, r1, r2, openUpdate, openVoid, setText, reasonArea, noteArea, qtyInput,
} from "./ReturnReceiptBatchMaintenance.fixtures";
import { describe, expect, it } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";

describe("批量维护遇到数据忙", () => {
  it.each(["修改", "作废"])("批量%s仅原样重试数据忙的行", async (action) => {
    const isUpdate = action === "修改";
    const command = isUpdate ? mocks.update : mocks.voidReceipt;
    command.mockReset();
    command.mockResolvedValueOnce({ data: r1 })
      .mockRejectedValueOnce(busyError)
      .mockRejectedValueOnce(busyError)
      .mockResolvedValueOnce({ data: r2 });
    const dialog = await (isUpdate ? openUpdate() : openVoid());
    if (isUpdate) {
      setText(noteArea(dialog, 0), "新备注A");
      setText(noteArea(dialog, 1), "新备注B");
    }
    const reason = isUpdate ? reasonArea(dialog) : within(dialog).getByPlaceholderText("如：批量重复登记 / 录入错误");
    setText(reason, "清点");
    fireEvent.click(within(dialog).getByRole("button", { name: `${action} 2 条` }));
    const busyRow = (await within(dialog).findByText(busyMessage)).closest("tr")!;
    const savedRow = within(dialog).getByText("PN-A").closest("tr")!;
    const retryName = "原样重试（原版本号）";
    expect(within(busyRow).getByText("未提交")).toBeInTheDocument();
    expect(within(savedRow).queryByRole("button", { name: retryName })).not.toBeInTheDocument();
    fireEvent.click(within(busyRow).getByRole("button", { name: retryName }));
    await waitFor(() => expect(command).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(within(busyRow).getByRole("button", { name: retryName })).toBeEnabled());
    expect(within(busyRow).getByText("未提交")).toBeInTheDocument();
    fireEvent.click(within(busyRow).getByRole("button", { name: retryName }));
    expect(await within(dialog).findByText("全部 2 条已提交")).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: retryName })).not.toBeInTheDocument();
    const frozen = ["r2", { version: 7, reason: "清点", ...(isUpdate ? { note: "新备注B" } : {}) }];
    expect(command.mock.calls.slice(1)).toEqual([frozen, frozen, frozen]);
  });

  it.each([
    ["容量拒绝", capacityError, "未提交", /需求单容量不足/],
    ["版本冲突", httpError(409, "版本已变更"), "版本冲突", /版本已变更/],
  ])("数据忙后遇到%s，不再允许原样重试", async (_reason, error, status, detail) => {
    mocks.update.mockReset();
    mocks.update.mockRejectedValueOnce(busyError).mockRejectedValueOnce(error);
    const dialog = await openUpdate([r1]);
    setText(noteArea(dialog), "新备注");
    setText(reasonArea(dialog), "清点");
    fireEvent.click(within(dialog).getByRole("button", { name: "修改 1 条" }));
    const retryName = "原样重试（原版本号）";
    fireEvent.click(await within(dialog).findByRole("button", { name: retryName }));
    expect(await within(dialog).findByText(detail)).toBeInTheDocument();
    expect(within(dialog).getByText(status)).toBeInTheDocument();
    expect(within(dialog).queryByText("结果未知")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: retryName })).not.toBeInTheDocument();
  });
});


describe("D-31 批量维护容量", () => {
  it("当前满额关联展示剩余，数量增加被预检拒绝，备注仍可提交", async () => {
    mocks.update.mockReset();
    mocks.update.mockResolvedValue({ data: {} });
    mocks.demands.mockResolvedValue({ data: { rows: [{ source_order_id: "d1", order_no: "WBDD-1", demand_qty: "10.000", received_qty: "12.000", remaining_qty: "0.000", max_qty: "2.000", basis_state: "complete", is_current: true }], total: 1 } });
    const dialog = await openUpdate([r1]);
    expect(await within(dialog).findByText(/剩余可录 0/)).toBeInTheDocument();
    expect(mocks.demands).toHaveBeenCalledWith("p1", expect.objectContaining({ receipt_id: "r1" }));
    setText(qtyInput(dialog, "2"), "3");
    setText(reasonArea(dialog), "清点核实");
    expect(await within(dialog).findByText(/本次最多可录入 2，当前提交 3/)).toBeInTheDocument();
    expect(mocks.update).not.toHaveBeenCalled();
    setText(qtyInput(dialog, "3"), "2");
    setText(noteArea(dialog), "仅修改备注");
    fireEvent.click(within(dialog).getByRole("button", { name: "修改 1 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({ note: "仅修改备注" })));
  });

  it.each([
    ["return_capacity_exceeded", "需求单 WBDD-1 下单量 10，已收 9，本次最多还能录入 1，当前提交 3"],
    ["return_capacity_unknown", "需求单容量待核对"],
  ])("%s 的 409 显示原文和未提交状态", async (code, message) => {
    mocks.update.mockReset();
    mocks.update.mockRejectedValue({ response: { status: 409, data: { detail: { code, message } } } });
    const dialog = await openUpdate([r1]);
    setText(noteArea(dialog), "触发服务器校验");
    setText(reasonArea(dialog), "清点");
    fireEvent.click(within(dialog).getByRole("button", { name: "修改 1 条" }));
    expect(await within(dialog).findByText(message)).toBeInTheDocument();
    expect(within(dialog).getByText("未提交")).toBeInTheDocument();
    expect(within(dialog).queryByText("版本冲突")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "原样重试（原版本号）" })).not.toBeInTheDocument();
  });
});
