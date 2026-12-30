import {
  mocks, mkReceipt, deferred, httpError, busyError, r1, r2, openUpdate, openVoid, setText, reasonArea, noteArea, evidenceArea, qtyInput,
} from "./ReturnReceiptBatchMaintenance.fixtures";
import { renderWithoutMotion as render } from "../../../../test/antdRender";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import ReturnReceiptBatchMaintenance from "../ReturnReceiptBatchMaintenance";
import type { ReturnReceipt } from "../../../../api/maintenanceOperations";

describe("ReturnReceiptBatchMaintenance 批量修改", () => {
  beforeEach(() => { mocks.update.mockReset(); mocks.voidReceipt.mockReset(); });

  it.each([false, true])("批量修改中保留待审的 0.500，聚焦后只提交备注（改后还原 %s）", async (restore) => {
    const receipt = mkReceipt({ source: "rkd_import", qty: "0.500", review_required: true });
    mocks.update.mockResolvedValue({ data: receipt });
    const dialog = await openUpdate([receipt]);
    const input = qtyInput(dialog, "0.5");
    fireEvent.focus(input);
    if (restore) {
      setText(input, "0.75");
      expect(await within(dialog).findByText(/数量须为正整数/)).toBeInTheDocument();
      setText(input, "0.5");
    }
    fireEvent.blur(input);
    expect(input).toHaveValue("0.5");
    setText(noteArea(dialog), "仅修改备注");
    setText(reasonArea(dialog), "补充说明");
    fireEvent.click(within(dialog).getByRole("button", { name: "修改 1 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", {
      version: 3, reason: "补充说明", note: "仅修改备注",
    }));
  });

  it("批量修改可单独补录导入行的返还类型，不覆盖其余记录", async () => {
    mocks.update.mockResolvedValue({ data: r1 });
    const dialog = await openUpdate([{ ...r1, source: "rkd_import", return_type: null }, { ...r2, return_type: "replaced" }]);
    expect(within(dialog).getByText("待核对")).toBeInTheDocument();
    expect(within(dialog).getByText("换下来的旧件返还")).toBeInTheDocument();
    fireEvent.mouseDown(within(dialog).getByRole("combobox", { name: "第 1 行返还类型" }));
    fireEvent.click(await screen.findByText("未使用备件退回", { selector: ".ant-select-item-option-content" }));
    setText(reasonArea(dialog), "复核历史返件");
    fireEvent.click(screen.getByRole("button", { name: "修改 1 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", {
      version: 3, reason: "复核历史返件", return_type: "unused",
    }));
    expect(mocks.update).toHaveBeenCalledTimes(1);
  });

  it("两行各自改动带各自 version 和共同 reason；未改行不发", async () => {
    mocks.update.mockResolvedValue({ data: r1 });
    const dialog = await openUpdate();
    setText(noteArea(dialog, 0), "新备注A");
    setText(evidenceArea(dialog, 0), "新凭据A");
    fireEvent.change(qtyInput(dialog, "5"), { target: { value: "6" } });
    setText(reasonArea(dialog), "批量清点修正");
    fireEvent.click(screen.getByRole("button", { name: "修改 2 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(2));
    expect(mocks.update.mock.calls[0]).toEqual(["r1", { version: 3, reason: "批量清点修正", note: "新备注A", evidence_ref: "新凭据A" }]);
    expect(mocks.update.mock.calls[1]).toEqual(["r2", { version: 7, reason: "批量清点修正", qty: 6 }]);
    // 结果表：两行都「已提交」（结果列 Tag 精确计数，明细文本同名不计入）
    await waitFor(() => {
      const tags = within(dialog).getAllByText("已提交").filter((node) => node.closest(".ant-tag"));
      expect(tags).toHaveLength(2);
    });
  });

  it("无共同原因或全部未改时不可提交", async () => {
    const dialog = await openUpdate();
    expect(screen.getByRole("button", { name: "确认修改" })).toBeDisabled();
    setText(noteArea(dialog, 0), "改了");
    setText(reasonArea(dialog), "原因");
    expect(screen.getByRole("button", { name: "修改 1 条" })).toBeEnabled();
  });

  it("不合法 SN 阻止该行（其余行照发）", async () => {
    const withSerials = mkReceipt({ receipt_id: "rs", pn: "PN-S", qty: "2.000", serial_numbers: ["SN-1", "SN-2"], version: 9 });
    const plain = mkReceipt({ receipt_id: "rp", pn: "PN-P", qty: "1.000", note: null, evidence_ref: null, version: 10 });
    mocks.update.mockResolvedValue({ data: plain });
    const dialog = await openUpdate([withSerials, plain]);
    const snArea = within(dialog).getByPlaceholderText("每行一个 SN") as HTMLTextAreaElement;
    expect(snArea.value).toBe("SN-1\nSN-2");
    setText(snArea, "SN-1\nSN-1");
    await waitFor(() => expect(within(dialog).getAllByText(/SN 重复/).length).toBeGreaterThan(0));
    setText(noteArea(dialog, 1), "备注P");
    setText(reasonArea(dialog), "修正");
    fireEvent.click(screen.getByRole("button", { name: "修改 1 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(1));
    expect(mocks.update.mock.calls[0][0]).toBe("rp");
    expect(await within(dialog).findByText(/SN 重复：SN-1/)).toBeInTheDocument();
  });

  it("部分成功 + 409：成功行锁定不重发，409 提示刷新且不升级 version 重写", async () => {
    mocks.update
      .mockResolvedValueOnce({ data: r1 })
      .mockRejectedValueOnce(httpError(409, "版本冲突"));
    const dialog = await openUpdate();
    setText(noteArea(dialog, 0), "新备注A");
    fireEvent.change(qtyInput(dialog, "5"), { target: { value: "6" } });
    setText(reasonArea(dialog), "批量修正");
    fireEvent.click(screen.getByRole("button", { name: "修改 2 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(2));
    expect(await within(dialog).findByText("版本冲突")).toBeInTheDocument();
    expect(within(dialog).getAllByText(/请刷新核对/).length).toBeGreaterThan(0);
    // 版本冲突没有原样重试，也不会自动用新 version 重写
    expect(screen.queryByRole("button", { name: "原样重试（原版本号）" })).not.toBeInTheDocument();
    expect(mocks.update).toHaveBeenCalledTimes(2);
  });

  it("超时/网络失败归为结果未知：可原样重试（原 version），重试得 409 也如实展示", async () => {
    // 逐行顺序提交：r1 先发且网络断（结果未知），放行后 r2 才发
    const hang = deferred<never>();
    mocks.update.mockImplementation((id: string) => (id === "r1" ? hang.promise : Promise.resolve({ data: r2 })));
    render(<ReturnReceiptBatchMaintenance mode="update" receipts={[r1, r2]} onDone={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "批量修改" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findAllByText("PN-B");
    setText(noteArea(dialog, 0), "新备注A");
    fireEvent.change(qtyInput(dialog, "5"), { target: { value: "6" } });
    setText(reasonArea(dialog), "批量修正");
    fireEvent.click(screen.getByRole("button", { name: "修改 2 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(1));
    await hang.reject(new Error("timeout"));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(2)); // r1 落定后续发 r2
    expect(await within(dialog).findByText("结果未知")).toBeInTheDocument();
    expect(within(dialog).getAllByText(/沿用原版本号/).length).toBeGreaterThan(0);
    // 原样重试 r1（同 version 3、同 payload），这次网络通了但返回 409（首次其实已成功）
    mocks.update.mockImplementationOnce(() => Promise.reject(httpError(409, "版本冲突")));
    fireEvent.click(screen.getByRole("button", { name: "原样重试（原版本号）" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(3));
    expect(mocks.update.mock.calls[2]).toEqual(["r1", { version: 3, reason: "批量修正", note: "新备注A" }]);
    await waitFor(() => expect(within(dialog).getAllByText("版本冲突").length).toBeGreaterThan(0));
  });

  it.each([
    ["业务校验失败", httpError(422, "业务校验失败")],
    ["数据忙", busyError],
  ])("结果未知后重试收到%s，仍保留未知和原样重试", async (_reason, retryError) => {
    const hang = deferred<never>();
    mocks.update.mockImplementation(() => hang.promise);
    const dialog = await openUpdate([r1]);
    setText(noteArea(dialog, 0), "新备注A");
    setText(reasonArea(dialog), "批量修正");
    fireEvent.click(screen.getByRole("button", { name: "修改 1 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(1));
    await hang.reject(new Error("timeout"));
    expect(await within(dialog).findByText("结果未知")).toBeInTheDocument();
    mocks.update.mockRejectedValueOnce(retryError);
    fireEvent.click(screen.getByRole("button", { name: "原样重试（原版本号）" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(2));
    expect(mocks.update.mock.calls[1]).toEqual(["r1", { version: 3, reason: "批量修正", note: "新备注A" }]);
    expect(await within(dialog).findByText(/不改变原提交「结果未知」判定/)).toBeInTheDocument();
    // 状态仍是「结果未知」，绝不能降级成「未提交」
    expect(within(dialog).queryAllByText("未提交").length).toBe(0);
    expect(within(dialog).getByRole("button", { name: "原样重试（原版本号）" })).toBeEnabled();
  });

  it("汇总提示用本次真实结果：部分失败报部分失败，不误报「完成 0 条」", async () => {
    mocks.update
      .mockResolvedValueOnce({ data: r1 })
      .mockRejectedValueOnce(httpError(409, "版本冲突"));
    const dialog = await openUpdate();
    setText(noteArea(dialog, 0), "新备注A");
    fireEvent.change(qtyInput(dialog, "5"), { target: { value: "6" } });
    setText(reasonArea(dialog), "批量修正");
    fireEvent.click(screen.getByRole("button", { name: "修改 2 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(2));
    // 汇总 toast：成功 1 / 冲突 1（而非首次 render 闭包的 0 条；antd message 可能叠多条，只断言出现与内容）
    expect((await screen.findAllByText(/批量修改结束：成功 1，冲突 1/)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/完成：0 条/)).not.toBeInTheDocument();
  });

  it("双击锁：提交进行中再次点击不重复发；重试进行中双击也不重复发", async () => {
    const hang = deferred<never>();
    mocks.update.mockImplementation(() => hang.promise);
    const dialog = await openUpdate([r1]);
    setText(noteArea(dialog, 0), "新备注A");
    setText(reasonArea(dialog), "批量修正");
    const ok = screen.getByRole("button", { name: "修改 1 条" });
    fireEvent.click(ok);
    fireEvent.click(ok); // 双击
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(1));
    await hang.reject(new Error("timeout"));
    expect(await within(dialog).findByText("结果未知")).toBeInTheDocument();
    // 重试同步锁：双击重试按钮只发一次
    const retry = deferred<never>();
    mocks.update.mockImplementation(() => retry.promise);
    const retryBtn = screen.getByRole("button", { name: "原样重试（原版本号）" });
    fireEvent.click(retryBtn);
    fireEvent.click(retryBtn);
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(2)); // 首发 1 + 重试 1，无双发
    await retry.reject(new Error("timeout again"));
    expect((await within(dialog).findAllByText(/结果未知/)).length).toBeGreaterThan(0);
  });

  it("卸载（项目切换）后不再续发后续行", async () => {
    const first = deferred<{ data: ReturnReceipt }>();
    mocks.update.mockImplementation((id: string) => (id === "r1" ? first.promise : Promise.resolve({ data: r2 })));
    const { unmount } = render(<ReturnReceiptBatchMaintenance mode="update" receipts={[r1, r2]} onDone={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "批量修改" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findAllByText("PN-B");
    setText(noteArea(dialog, 0), "新备注A");
    fireEvent.change(qtyInput(dialog, "5"), { target: { value: "6" } });
    setText(reasonArea(dialog), "批量修正");
    fireEvent.click(screen.getByRole("button", { name: "修改 2 条" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(1));
    unmount(); // 第一行在途时项目已切换
    await act(async () => { first.resolve({ data: r1 }); });
    expect(mocks.update).toHaveBeenCalledTimes(1); // r2 不再发
  });
});

describe("ReturnReceiptBatchMaintenance 批量作废", () => {
  beforeEach(() => { mocks.update.mockReset(); mocks.voidReceipt.mockReset(); });

  it("预览列表逐行版本 + 共同原因；逐条 void 调用", async () => {
    mocks.voidReceipt.mockResolvedValue({ data: r1 });
    const dialog = await openVoid();
    expect(within(dialog).getAllByText("PN-A").length).toBeGreaterThan(0);
    expect(within(dialog).getAllByText("PN-B").length).toBeGreaterThan(0);
    expect(within(dialog).getAllByText("v3").length).toBeGreaterThan(0);
    expect(within(dialog).getAllByText("v7").length).toBeGreaterThan(0);
    setText(within(dialog).getByPlaceholderText("如：批量重复登记 / 录入错误"), "批量重复登记");
    fireEvent.click(screen.getByRole("button", { name: "作废 2 条" }));
    await waitFor(() => expect(mocks.voidReceipt).toHaveBeenCalledTimes(2));
    expect(mocks.voidReceipt.mock.calls[0]).toEqual(["r1", { version: 3, reason: "批量重复登记" }]);
    expect(mocks.voidReceipt.mock.calls[1]).toEqual(["r2", { version: 7, reason: "批量重复登记" }]);
    // 结果表两行「已提交」Tag（结果列内精确定位）
    await waitFor(() => {
      const tags = within(dialog).getAllByText("已提交").filter((node) => node.closest(".ant-tag"));
      expect(tags).toHaveLength(2);
    });
  });

  it("无原因不可作废", async () => {
    await openVoid();
    expect(screen.getByRole("button", { name: "确认作废" })).toBeDisabled();
  });

  it("结束关窗触发父刷新（有已提交行时）", async () => {
    mocks.voidReceipt.mockResolvedValue({ data: r1 });
    const onDone = vi.fn();
    render(<ReturnReceiptBatchMaintenance mode="void" receipts={[r1]} onDone={onDone} />);
    fireEvent.click(screen.getByRole("button", { name: "批量作废" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findAllByText("PN-A");
    setText(within(dialog).getByPlaceholderText("如：批量重复登记 / 录入错误"), "重复");
    fireEvent.click(screen.getByRole("button", { name: "作废 1 条" }));
    await waitFor(() => expect(mocks.voidReceipt).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "关 闭" }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
  });
});
