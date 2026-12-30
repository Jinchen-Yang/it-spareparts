import {
  mocks, mkReceipt, deferred, httpError, r1, r2, openUpdate, openVoid, setText, reasonArea, noteArea,
} from "./ReturnReceiptBatchMaintenance.fixtures";
import { renderWithoutMotion as render } from "../../../../test/antdRender";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, within } from "@testing-library/react";
import ReturnReceiptBatchMaintenance from "../ReturnReceiptBatchMaintenance";
import { buildEditDiff, editRowError } from "../ReturnReceiptBatchMaintenance";

describe("editRowError / buildEditDiff（纯函数）", () => {
  it("触碰但值相同仍视为未修改（diff 为空）", () => {
    const base = mkReceipt({});
    const diff = buildEditDiff({
      receiptId: base.receipt_id, pn: base.pn, version: base.version,
      kind: base.receipt_kind, hasSerials: false,
      qtyText: base.qty, qtyOriginal: Number(base.qty), qty: Number(base.qty), qtyTouched: true,
      condition: base.condition, conditionOriginal: base.condition, conditionTouched: true,
      note: "旧备注", noteOriginal: "旧备注", noteTouched: true,
      evidence: "旧凭据", evidenceOriginal: "旧凭据", evidenceTouched: true,
      serialsText: "", serialsOriginal: [], serialsTouched: false,
    });
    expect(Object.keys(diff)).toHaveLength(0);
  });
  it("清空备注/凭据显式发 null；改数量发数字", () => {
    const base = mkReceipt({});
    const diff = buildEditDiff({
      receiptId: base.receipt_id, pn: base.pn, version: base.version,
      kind: base.receipt_kind, hasSerials: false,
      qtyText: base.qty, qtyOriginal: 2, qty: 4, qtyTouched: true,
      condition: base.condition, conditionOriginal: base.condition, conditionTouched: false,
      note: "", noteOriginal: "旧备注", noteTouched: true,
      evidence: "", evidenceOriginal: "旧凭据", evidenceTouched: true,
      serialsText: "", serialsOriginal: [], serialsTouched: false,
    });
    expect(diff).toEqual({ qty: 4, note: null, evidence_ref: null });
  });
  it("凭据超 16384 报错；SN 数量不一致 / 重复 / 超上限报错", () => {
    const base = mkReceipt({ serial_numbers: ["SN-A", "SN-B"] });
    const make = (over: Record<string, unknown>) => ({
      receiptId: base.receipt_id, pn: base.pn, version: base.version,
      kind: "part", hasSerials: true,
      qtyText: base.qty, qtyOriginal: 2, qty: 2, qtyTouched: false,
      condition: null, conditionOriginal: null, conditionTouched: false,
      note: "", noteOriginal: "", noteTouched: false,
      evidence: "", evidenceOriginal: "", evidenceTouched: false,
      serialsText: "", serialsOriginal: base.serial_numbers ?? [], serialsTouched: false,
      ...over,
    } as Parameters<typeof editRowError>[0]);
    expect(editRowError(make({ evidence: "x".repeat(16385), evidenceTouched: true }))).toContain("16384");
    expect(editRowError(make({ serialsText: "SN-A", serialsTouched: true }))).toContain("等于 SN 个数");
    expect(editRowError(make({ serialsText: "SN-A\nSN-A", serialsTouched: true }))).toContain("重复");
    expect(editRowError(make({ serialsText: Array.from({ length: 1001 }, (_, i) => `SN-${i}`).join("\n"), serialsTouched: true }))).toContain("1000");
  });
  it("qty 单独改也要与已有 SN 终态一致；单条 SN 超 128 报错", () => {
    const base = mkReceipt({ serial_numbers: ["SN-A", "SN-B"] });
    const make = (over: Record<string, unknown>) => ({
      receiptId: base.receipt_id, pn: base.pn, version: base.version,
      kind: "part", hasSerials: true,
      qtyText: base.qty, qtyOriginal: 2, qty: 2, qtyTouched: false,
      condition: null, conditionOriginal: null, conditionTouched: false,
      note: "", noteOriginal: "", noteTouched: false,
      evidence: "", evidenceOriginal: "", evidenceTouched: false,
      serialsText: "", serialsOriginal: base.serial_numbers ?? [], serialsTouched: false,
      ...over,
    } as Parameters<typeof editRowError>[0]);
    // SN 未触碰但 qty 2→3：终态 3 个数量对 2 个 SN，须报错（后端同口径）
    expect(editRowError(make({ qty: 3, qtyTouched: true }))).toContain("等于 SN 个数");
    // qty 不变、SN 编辑为等量 2 个：通过
    expect(editRowError(make({ serialsText: "SN-X\nSN-Y", serialsTouched: true }))).toBeNull();
    // 单条 SN 超 128 字符
    expect(editRowError(make({ serialsText: `S${"N".repeat(128)}\nSN-B`, serialsTouched: true }))).toContain("128");
  });
});

describe("批量维护会话与访问权限", () => {
  const denied = vi.fn();
  beforeEach(() => {
    denied.mockClear();
    mocks.update.mockReset();
    mocks.voidReceipt.mockReset();
    localStorage.setItem("token", "original");
    localStorage.setItem("permissions", "{}");
  });
  afterEach(() => localStorage.clear());

  const prepare = async (action: string, canContinue?: () => boolean) => {
    const update = action === "修改";
    const dialog = await (update ? openUpdate([r1, r2], denied) : openVoid([r1, r2], denied, canContinue));
    if (update) {
      setText(noteArea(dialog, 0), "新备注A");
      setText(noteArea(dialog, 1), "新备注B");
    }
    setText(update ? reasonArea(dialog) : within(dialog).getByPlaceholderText("如：批量重复登记 / 录入错误"), "清点");
    return within(dialog).getByRole("button", { name: `${action} 2 条` });
  };

  it.each([["修改", "token"], ["作废", "permissions"]])("%s 确认前 %s 已变，禁止首行写入", async (action, key) => {
    const button = await prepare(action);
    localStorage.setItem(key, "changed");
    fireEvent.click(button);
    expect(mocks.update).not.toHaveBeenCalled();
    expect(mocks.voidReceipt).not.toHaveBeenCalled();
    expect(denied).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("PN-A")).toBeNull();
  });

  it.each([["修改", "permissions"], ["作废", "token"]])("%s 首行在途时 %s 已变，不续发", async (action, key) => {
    const first = deferred<unknown>();
    const write = action === "修改" ? mocks.update : mocks.voidReceipt;
    write.mockReturnValueOnce(first.promise);
    fireEvent.click(await prepare(action));
    expect(write).toHaveBeenCalledTimes(1);
    localStorage.setItem(key, "changed");
    await act(async () => first.resolve({ data: r1 }));
    expect(write).toHaveBeenCalledTimes(1);
    expect(denied).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("PN-A")).toBeNull();
  });

  it.each([["修改", 401], ["作废", 403], ["修改", 404]] as const)("%s 首行返回 %d 立即停止", async (action, status) => {
    const write = action === "修改" ? mocks.update : mocks.voidReceipt;
    write.mockRejectedValueOnce(httpError(status, "拒绝访问"));
    const button = await prepare(action);
    await act(async () => { fireEvent.click(button); });
    expect(write).toHaveBeenCalledTimes(1);
    expect(denied).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("PN-B")).toBeNull();
  });

  it.each(["换账号", "拒绝访问"])("未知行重试遇到%s，关闭旧结果", async (cause) => {
    mocks.voidReceipt.mockRejectedValueOnce(new Error("timeout")).mockResolvedValueOnce({ data: r2 })
      .mockRejectedValueOnce(httpError(401, "未授权"));
    fireEvent.click(await prepare("作废"));
    const retry = await screen.findByRole("button", { name: "原样重试（原版本号）" });
    if (cause === "换账号") localStorage.setItem("token", "other");
    await act(async () => { fireEvent.click(retry); });
    expect(mocks.voidReceipt).toHaveBeenCalledTimes(cause === "换账号" ? 2 : 3);
    expect(denied).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("PN-A")).toBeNull();
  });

  it("容量请求拒绝后不可再写入", async () => {
    mocks.demands.mockRejectedValueOnce(httpError(403, "拒绝访问"));
    render(<ReturnReceiptBatchMaintenance mode="update" receipts={[r1]} onDone={vi.fn()} onAccessDenied={denied} />);
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "批量修改" })); });
    expect(denied).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("PN-A")).toBeNull();
  });

  it("父级已拒绝、弹窗尚未卸载时不续发作废", async () => {
    let allowed = true;
    const first = deferred<unknown>();
    mocks.voidReceipt.mockReturnValueOnce(first.promise);
    fireEvent.click(await prepare("作废", () => allowed));
    allowed = false;
    await act(async () => first.resolve({ data: r1 }));
    expect(mocks.voidReceipt).toHaveBeenCalledTimes(1);
  });

  it("修改首行在途时容量预检被拒，后续行停止", async () => {
    const capacity = deferred<unknown>();
    const first = deferred<unknown>();
    mocks.demands.mockReturnValueOnce(capacity.promise);
    mocks.update.mockReturnValueOnce(first.promise);
    fireEvent.click(await prepare("修改"));
    await act(async () => {
      capacity.reject(httpError(403, "拒绝访问"));
      first.resolve({ data: r1 });
    });
    expect(mocks.update).toHaveBeenCalledTimes(1);
    expect(denied).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("PN-B")).toBeNull();
  });
});
