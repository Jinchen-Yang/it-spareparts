import { cleanupAntd, renderWithoutMotion as render } from "../../../../test/antdRender";
import { afterEach, beforeEach, expect, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import ReturnReceiptBatchEntry from "../ReturnReceiptBatchEntry";

afterEach(async () => {
  await cleanupAntd();
  localStorage.clear();
});

const mocks = vi.hoisted(() => ({
  createReturnReceipt: vi.fn(),
  demands: vi.fn(),
}));

vi.mock("../../../../api/maintenanceOperations", async () => {
  const actual = await vi.importActual<
    typeof import("../../../../api/maintenanceOperations")
  >("../../../../api/maintenanceOperations");
  return { ...actual, createReturnReceipt: mocks.createReturnReceipt, getReturnReceiptDemands: mocks.demands };
});

beforeEach(() => { mocks.demands.mockReset().mockResolvedValue({ data: { rows: [], total: 0 } }); });


/** 造一个“有服务端响应”的 HTTP 错误（明确失败，非响应丢失） */
export function httpError(status: number, detail: string) {
  return Object.assign(new Error(detail), {
    response: { status, data: { detail } },
  });
}

/** 造一个“无响应”的网络层错误（响应丢失，服务器可能已登记） */
export function networkError() {
  return new Error("Network Error");
}

/** 手动 resolve 的 promise mock（模拟在途请求由测试控制 resolve/reject） */
export function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

/** 打开弹窗、填入文本、点「解析预览」（停在预览阶段） */
export async function openFillToPreview(textValue: string) {
  render(<ReturnReceiptBatchEntry projectId="p-1" onDone={vi.fn()} />);
  fireEvent.click(screen.getAllByRole("button", { name: /批\s*量\s*录\s*入/ })[0]);
  fireEvent.change(await screen.findByRole("textbox"), { target: { value: textValue } });
  fireEvent.click(screen.getByRole("button", { name: /解\s*析\s*预\s*览/ }));
}

export function selectAllUnused() {
  fireEvent.click(screen.getByRole("button", { name: "全部设为未使用备件退回" }));
}

export function previewAndSetReturnType() {
  fireEvent.click(screen.getByRole("button", { name: /解\s*析\s*预\s*览/ }));
  selectAllUnused();
}

/** input → preview → 点「登记 N 条」，N=非注释非空行数 */
export async function fillPreviewSubmit(textValue: string) {
  const validCount = textValue
    .split(/\r?\n/)
    .filter((l) => l.trim() && !l.trim().startsWith("#")).length;
  await openFillToPreview(textValue);
  selectAllUnused();
  await waitFor(() =>
    expect(screen.getByRole("button", { name: `登记 ${validCount} 条` })).toBeTruthy());
  fireEvent.click(screen.getByRole("button", { name: `登记 ${validCount} 条` }));
}

/** 造 deferred 响应（在途请求，由测试手动 resolve/reject） */
export function deferredCall() {
  const d = deferred<{ data: { replayed: boolean; receipt_id: string } }>();
  mocks.createReturnReceipt.mockImplementationOnce(() => d.promise);
  return d;
}

export { mocks };
