import {
  mocks, httpError, networkError, deferred, openFillToPreview, selectAllUnused, previewAndSetReturnType, fillPreviewSubmit, deferredCall,
} from "./ReturnReceiptBatchEntry.fixtures";
import { renderWithoutMotion as render } from "../../../../test/antdRender";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import ReturnReceiptBatchEntry from "../ReturnReceiptBatchEntry";

describe("ReturnReceiptBatchEntry", () => {
  beforeEach(() => {
    mocks.createReturnReceipt.mockReset();
  });

  it.each(["token", "permissions"])("首行在途时另一标签修改 %s，停止续发且不显示旧内容", async (key) => {
    localStorage.setItem("token", "original");
    localStorage.setItem("permissions", JSON.stringify({ action_maintenance_bad_return_manage: true }));
    const first = deferredCall();
    await fillPreviewSubmit("PN-PRIVATE,qty:1\nPN-2,qty:1");
    localStorage.setItem(key, key === "token" ? "other" : "{}");
    await act(async () => { first.resolve({ data: { receipt_id: "old", replayed: false } }); });
    expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("PN-PRIVATE")).toBeNull();
    expect(screen.queryByText("已登记")).toBeNull();
    expect(screen.queryByRole("button", { name: /重试/ })).toBeNull();
  });

  it("未知结果切换登录后不能以新身份重试原批次", async () => {
    localStorage.setItem("token", "original");
    mocks.createReturnReceipt.mockRejectedValueOnce(networkError());
    await fillPreviewSubmit("PN-PRIVATE,qty:1");
    const retry = await screen.findByRole("button", { name: "重试 1 条" });
    localStorage.setItem("token", "new");
    await act(async () => { fireEvent.click(retry); });
    expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("PN-PRIVATE")).toBeNull();
  });

  it("跨标签切号后忽略迟到候选，不继续遍历后页", async () => {
    vi.stubEnv("VITE_MAINTENANCE_LAZY_RECEIPTS", "false");
    try {
      const page = deferred<unknown>();
      localStorage.setItem("token", "initial");
      mocks.demands.mockReturnValueOnce(page.promise);
      await openFillToPreview("PN-PRIVATE,qty:1");
      localStorage.setItem("token", "other");
      await act(async () => {
        page.resolve({ data: { rows: [{ source_order_id: "old" }], total: 2, page: 1 } });
      });
      expect(mocks.demands).toHaveBeenCalledTimes(1);
      expect(screen.queryByText("PN-PRIVATE")).toBeNull();
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it("首行被拒绝后余行未提交，原批次明确重试时才发送", async () => {
    mocks.createReturnReceipt.mockRejectedValueOnce(httpError(403, "权限收回"))
      .mockResolvedValue({ data: { replayed: false, receipt_id: "registered" } });
    await fillPreviewSubmit("PN-A,qty:1\nPN-B,qty:1");
    const retry = await screen.findByRole("button", { name: "重试 2 条" });
    expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("提交中…")).toBeNull();
    expect(screen.queryByText("结果未知")).toBeNull();
    fireEvent.click(retry);
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(3));
    const [first, repeated, second] = mocks.createReturnReceipt.mock.calls;
    expect(repeated).toEqual(first);
    expect(second[1].pn).toBe("PN-B");
  });

  it("权限恢复后整批明确失败，显示每行原因并停止提示访问受限", async () => {
    mocks.createReturnReceipt.mockRejectedValueOnce(httpError(403, "权限收回"))
      .mockRejectedValueOnce(httpError(409, "剩余容量不足"))
      .mockRejectedValueOnce(httpError(422, "返还类型错误"));
    await fillPreviewSubmit("PN-A,qty:1\nPN-B,qty:1");
    fireEvent.click(await screen.findByRole("button", { name: "重试 2 条" }));
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(3));
    expect(screen.queryByText(/访问受限/)).toBeNull();
    expect(screen.getByText("剩余容量不足")).toBeInTheDocument();
    expect(screen.getByText("返还类型错误")).toBeInTheDocument();
  });

  it.each([401, 403, 404])("重试遇 %d 停止后续行，保留所有结果未知行的原始身份", async (status) => {
    mocks.createReturnReceipt
      .mockRejectedValueOnce(networkError())
      .mockRejectedValueOnce(networkError())
      .mockRejectedValueOnce(httpError(status, "访问失效"))
      .mockResolvedValue({ data: { replayed: true, receipt_id: "old" } });
    await fillPreviewSubmit("PN-PRIVATE,qty:1\nPN-2,qty:1");
    const retry = await screen.findByRole("button", { name: "重试 2 条" });
    await act(async () => { fireEvent.click(retry); });
    expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(3);
    expect(screen.queryByText("PN-PRIVATE")).toBeNull();
    expect(screen.getByRole("button", { name: /新\s*批\s*次/ })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "重试 2 条" }));
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(5));
    expect(mocks.createReturnReceipt.mock.calls.slice(3)).toEqual(mocks.createReturnReceipt.mock.calls.slice(0, 2));
  });

  it("候选权限在首行在途时失效，余行不再发送", async () => {
    const candidates = deferred<never>();
    mocks.demands.mockReturnValueOnce(candidates.promise);
    const first = deferredCall();
    await fillPreviewSubmit("PN-PRIVATE,qty:1\nPN-2,qty:1");
    await act(async () => { candidates.reject(httpError(403, "候选读取被拒绝")); });
    await act(async () => { first.resolve({ data: { replayed: false, receipt_id: "old" } }); });
    expect(mocks.createReturnReceipt.mock.calls.length).toBeLessThanOrEqual(1);
    expect(screen.queryByText("PN-PRIVATE")).toBeNull();
  });

  it("同批同型号逐行选择返还类型，缺少类型时禁止提交，重试保留原分类", async () => {
    mocks.createReturnReceipt
      .mockResolvedValueOnce({ data: { replayed: false, receipt_id: "r-1" } })
      .mockRejectedValueOnce(networkError())
      .mockResolvedValueOnce({ data: { replayed: true, receipt_id: "r-2" } });
    await openFillToPreview("PN-A,qty:2\nPN-A,SN-B");
    const submit = screen.getByRole("button", { name: "登记 2 条" });
    expect(submit).toBeDisabled();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "第 1 行返还类型" }));
    fireEvent.click(await screen.findByText("未使用备件退回", { selector: ".ant-select-item-option-content" }));
    expect(submit).toBeDisabled();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "第 2 行返还类型" }));
    fireEvent.click(await screen.findByText("换下来的旧件返还", { selector: ".ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option-content" }));
    fireEvent.click(submit);
    fireEvent.click(await screen.findByRole("button", { name: "重试 1 条" }));
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(3));
    const [first, second, retried] = mocks.createReturnReceipt.mock.calls;
    expect(first[1]).toMatchObject({ return_type: "unused", qty: 2 });
    expect(second[1]).toMatchObject({ return_type: "replaced", serial_numbers: ["SN-B"] });
    expect(retried).toEqual(second);
  });

  it("粘贴→预览→逐条登记→结果表（部分失败语义）", async () => {
    mocks.createReturnReceipt
      .mockResolvedValueOnce({ data: { replayed: false, receipt_id: "r-1" } })
      .mockRejectedValueOnce(httpError(400, "数量必须等于SN个数"));
    render(<ReturnReceiptBatchEntry projectId="p-1" onDone={vi.fn()} />);

    fireEvent.click(screen.getAllByRole("button", { name: /批\s*量\s*录\s*入/ })[0]);
    fireEvent.change(await screen.findByRole("textbox"), {
      target: { value: "PN-1,SN-A\nPN-2,SN-B" },
    });
    previewAndSetReturnType();

    await waitFor(() => expect(screen.getByText("共 2 行，合计 2 件")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "登记 2 条" }));

    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByText("批量登记结束：成功 1 条，失败/未知 1 条")).toBeTruthy());
    expect(screen.getByText("已登记")).toBeTruthy();
    expect(screen.getByText("失败")).toBeTruthy();
    const [args0, args1] = mocks.createReturnReceipt.mock.calls;
    expect(args0[1]).toMatchObject({ pn: "PN-1", qty: 1, serial_numbers: ["SN-A"] });
    // 行身份独立：同批两行 key 不同；key 不含业务原文
    expect(args0[1].idempotency_key).not.toBe(args1[1].idempotency_key);
    expect(args0[1].idempotency_key).not.toContain("PN-1");
    expect(args0[1].idempotency_key).toMatch(/^br-.+-\d+$/);
  });

  it("同批两行完全相同内容（PN,qty:3 ×2）：key 各自独立，共 6 件不是 3 件", async () => {
    mocks.createReturnReceipt
      .mockResolvedValueOnce({ data: { replayed: false, receipt_id: "r-1" } })
      .mockResolvedValueOnce({ data: { replayed: false, receipt_id: "r-2" } });
    await fillPreviewSubmit("PN-1,qty:3\nPN-1,qty:3");

    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(2));
    const [args0, args1] = mocks.createReturnReceipt.mock.calls;
    expect(args0[1].qty).toBe(3);
    expect(args1[1].qty).toBe(3);
    expect(args0[1].idempotency_key).not.toBe(args1[1].idempotency_key);
    await waitFor(() =>
      expect(screen.getByText("批量登记完成：2 条")).toBeTruthy());
  });

  it("纯数字 SN 的行按字符串提交（qty=SN 数，带幂等键）", async () => {
    mocks.createReturnReceipt.mockResolvedValue({ data: { replayed: false, receipt_id: "r-9" } });
    await fillPreviewSubmit("PN-1,007,00");
    await waitFor(() => expect(mocks.createReturnReceipt).toHaveBeenCalledTimes(1));
    expect(mocks.createReturnReceipt.mock.calls[0][1]).toMatchObject({
      pn: "PN-1",
      qty: 2,
      serial_numbers: ["007", "00"],
    });
    await waitFor(() => expect(screen.getByText("已登记")).toBeTruthy());
  });

  it("全部行有误时登记按钮禁用", async () => {
    render(<ReturnReceiptBatchEntry projectId="p-1" onDone={vi.fn()} />);
    fireEvent.click(screen.getAllByRole("button", { name: /批\s*量\s*录\s*入/ })[0]);
    fireEvent.change(await screen.findByRole("textbox"), {
      target: { value: "PN-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: /解\s*析\s*预\s*览/ }));
    await waitFor(() => expect(screen.getByText("1 行有误不会登记")).toBeTruthy());
    expect(screen.getByRole("button", { name: "登记 0 条" })).toBeDisabled();
  });

  it("约束违规行（单行 SN>1000）在预览即报错且不提交；totalQty 只算可提交行", async () => {
    const bad = Array.from({ length: 1001 }, (_, i) => `SN-${i}`).join(",");
    await openFillToPreview(`PN-1,${bad}\nPN-2,qty:4`);
    selectAllUnused();
    await waitFor(() => expect(screen.getByText(/超单条上限 1000/)).toBeTruthy());
    // 违规行不计入预览件数：只有 PN-2 的 4 件
    await waitFor(() => expect(screen.getByText(/其余 1 行（合计 4 件）将继续/)).toBeTruthy());
    expect(screen.getByRole("button", { name: "登记 1 条" })).toBeEnabled();
  });
});
