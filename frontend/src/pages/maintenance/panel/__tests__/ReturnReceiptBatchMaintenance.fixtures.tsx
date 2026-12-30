import { cleanupAntd, renderWithoutMotion as render } from "../../../../test/antdRender";
import { afterEach, beforeEach, expect, vi } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import ReturnReceiptBatchMaintenance from "../ReturnReceiptBatchMaintenance";
import type { ReturnReceipt } from "../../../../api/maintenanceOperations";

afterEach(cleanupAntd);

const mocks = vi.hoisted(() => ({
  update: vi.fn(),
  demands: vi.fn(),
  voidReceipt: vi.fn(),
}));

vi.mock("../../../../api/maintenanceOperations", async () => {
  const actual = await vi.importActual<
    typeof import("../../../../api/maintenanceOperations")
  >("../../../../api/maintenanceOperations");
  return {
    ...actual,
    updateReturnReceipt: mocks.update,
    getReturnReceiptDemands: mocks.demands,
    voidReturnReceipt: mocks.voidReceipt,
  };
});

beforeEach(() => { mocks.demands.mockResolvedValue({ data: { rows: [{ source_order_id: "d1", order_no: "WBDD-1", demand_qty: "20.000", received_qty: "7.000", remaining_qty: "13.000", max_qty: "20.000", basis_state: "complete", is_current: true }], total: 1 } }); });


export const mkReceipt = (over: Partial<ReturnReceipt>): ReturnReceipt => ({
  receipt_id: "r1", project_id: "p1", source: "manual", source_order_id: "d1",
  order_no: "WBDD-1", batch_id: null, head_no: "MANUAL-1", part_id: 12,
  pn: "PN-1", description: null, qty: "2.000", condition: "坏品", note: "旧备注",
  evidence_ref: "旧凭据", occurred_at: null, line_status: "active", version: 3,
  created_by: "实名用户", created_at: null, updated_by: null, updated_at: null,
  voided_by: null, voided_at: null, void_reason: null,
  ...over,
});

export function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

/** 透传业务错误为 4xx（前端 axios 语义），网络错误无 response。 */
export const httpError = (status: number, detail: string | { code: string; message: string }) =>
  ({ response: { status, data: { detail } } });
export const busyMessage = "维保数据正在更新，请稍后重试";
export const busyError = httpError(409, { code: "return_receipt_data_busy", message: busyMessage });
export const capacityError = httpError(409, { code: "return_capacity_exceeded", message: "需求单容量不足" });

export const r1 = mkReceipt({ receipt_id: "r1", pn: "PN-A", qty: "2.000", note: "旧备注", evidence_ref: "旧凭据", version: 3 });
export const r2 = mkReceipt({ receipt_id: "r2", pn: "PN-B", qty: "5.000", note: null, evidence_ref: null, version: 7 });

/** 等编辑表格真正渲染出行（Modal 有动画，dialog 出现 ≠ 表格行就绪）。 */
export async function openUpdate(receipts: ReturnReceipt[] = [r1, r2], onAccessDenied = vi.fn()) {
  render(<ReturnReceiptBatchMaintenance mode="update" receipts={receipts} onDone={vi.fn()} onAccessDenied={onAccessDenied} />);
  fireEvent.click(screen.getByRole("button", { name: "批量修改" }));
  const dialog = await screen.findByRole("dialog");
  await waitFor(() => {
    for (const receipt of receipts) {
      expect(within(dialog).getAllByText(receipt.pn).length).toBeGreaterThan(0);
    }
  });
  return dialog;
}

export async function openVoid(receipts: ReturnReceipt[] = [r1, r2], onAccessDenied = vi.fn(), canContinue?: () => boolean) {
  render(<ReturnReceiptBatchMaintenance mode="void" receipts={receipts} onDone={vi.fn()}
    onAccessDenied={onAccessDenied} canContinue={canContinue} />);
  fireEvent.click(screen.getByRole("button", { name: "批量作废" }));
  const dialog = await screen.findByRole("dialog");
  await within(dialog).findAllByText(receipts[receipts.length - 1].pn);
  return dialog;
}

export const setText = (input: HTMLElement, value: string) =>
  fireEvent.change(input, { target: { value } });

/** 共同原因框（placeholder 定位，避开空的 note/evidence/Select）。 */
export const reasonArea = (dialog: HTMLElement) =>
  within(dialog).getByPlaceholderText("如：实物清点批量修正");

export const noteArea = (dialog: HTMLElement, index = 0) =>
  within(dialog).getAllByPlaceholderText("备注")[index] as HTMLTextAreaElement;

export const evidenceArea = (dialog: HTMLElement, index = 0) =>
  within(dialog).getAllByPlaceholderText("凭据/单号")[index] as HTMLTextAreaElement;

export const qtyInput = (dialog: HTMLElement, display: string) =>
  within(dialog).getByDisplayValue(display) as HTMLInputElement;

export { mocks };
