// @vitest-environment jsdom
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import ProductSearch from "../components/ProductSearch";
import { suggestPn, type PnSuggestion } from "../api";

vi.mock("../api", () => ({ suggestPn: vi.fn() }));
const suggestion: PnSuggestion = { id: "received-b", pn_display: "RECEIVED-B", summary: "Server memory", display_summary: "服务器内存", brand: "H3C", category_major: "memory", specs: { capacity: "32 GB" }, skus: [], ordered_pns: ["ORDER-A", "ORDER-C"], matched_ordered_pns: ["ORDER-A"] };
function Harness({ search = vi.fn(), select = vi.fn() }: { search?: (value: string) => void; select?: (pn: PnSuggestion) => void }) {
  const [value, setValue] = useState("");
  return <ProductSearch value={value} onChange={setValue} onSearch={search} onSelect={select} />;
}
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; }
beforeEach(() => { vi.useFakeTimers(); vi.mocked(suggestPn).mockResolvedValue({ items: [suggestion], query: "ORDER-A" }); });
afterEach(() => { cleanup(); vi.useRealTimers(); vi.resetAllMocks(); });

it("输入停止 200ms 后同时更新查询和联想，辅助 PN 命中可用键盘打开实收商品", async () => {
  const search = vi.fn(), select = vi.fn(); render(<Harness search={search} select={select} />);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "ORDER-A" } });
  await act(async () => vi.advanceTimersByTimeAsync(199));
  expect(search).not.toHaveBeenCalled(); expect(suggestPn).not.toHaveBeenCalled();
  await act(async () => vi.advanceTimersByTimeAsync(1));
  expect(search).toHaveBeenCalledWith("ORDER-A");
  expect(suggestPn).toHaveBeenCalledWith("ORDER-A", expect.any(AbortSignal));
  expect(screen.getByRole("option").textContent).toContain("服务器内存");
  expect(screen.getByRole("option").textContent).toContain("容量：32 GB");
  expect(screen.getByRole("option").textContent).not.toContain("Server memory");
  expect(screen.getByText("匹配下单 PN：ORDER-A")).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("combobox"), { key: "ArrowDown" });
  expect(screen.getByRole("option").getAttribute("aria-selected")).toBe("true");
  fireEvent.keyDown(screen.getByRole("combobox"), { key: "Enter" });
  expect(select).toHaveBeenCalledExactlyOnceWith(suggestion);
});
it("输入变更立即取消旧联想，迟到返回不会覆盖新结果", async () => {
  const pending = deferred<{ items: PnSuggestion[]; query: string }>();
  vi.mocked(suggestPn).mockReturnValueOnce(pending.promise).mockResolvedValueOnce({ items: [{ ...suggestion, pn_display: "NEW-RESULT" }], query: "new" });
  render(<Harness />); const input = screen.getByRole("combobox");
  fireEvent.change(input, { target: { value: "old" } });
  await act(async () => vi.advanceTimersByTimeAsync(200));
  const oldSignal = vi.mocked(suggestPn).mock.calls[0][1];
  fireEvent.change(input, { target: { value: "new" } });
  expect(oldSignal?.aborted).toBe(true);
  await act(async () => vi.advanceTimersByTimeAsync(200));
  await act(async () => pending.resolve({ items: [{ ...suggestion, pn_display: "OLD-RESULT" }], query: "old" }));
  expect(screen.getByText("NEW-RESULT")).toBeTruthy(); expect(screen.queryByText("OLD-RESULT")).toBeNull();
});
it("中文输入法组词期间不搜索，确认组词后再查，未选候选回车提交完整结果", async () => {
  const search = vi.fn(), select = vi.fn(); render(<Harness search={search} select={select} />); const input = screen.getByRole("combobox");
  fireEvent.compositionStart(input);
  fireEvent.change(input, { target: { value: "nei cun" } });
  fireEvent.keyDown(input, { key: "Enter", isComposing: true, keyCode: 229 });
  await act(async () => vi.advanceTimersByTimeAsync(300));
  expect(search).not.toHaveBeenCalled(); expect(suggestPn).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: "内存" } });
  fireEvent.compositionEnd(input);
  await act(async () => vi.advanceTimersByTimeAsync(200));
  expect(search).toHaveBeenCalledExactlyOnceWith("内存");
  fireEvent.keyDown(input, { key: "Enter" });
  expect(search).toHaveBeenLastCalledWith("内存"); expect(select).not.toHaveBeenCalled();
});
it("卸载取消请求，清空输入刷新列表且不发送空联想", async () => {
  const search = vi.fn(); const { unmount } = render(<Harness search={search} />); const input = screen.getByRole("combobox");
  fireEvent.change(input, { target: { value: "A" } });
  await act(async () => vi.advanceTimersByTimeAsync(200));
  fireEvent.change(input, { target: { value: "" } });
  await act(async () => vi.advanceTimersByTimeAsync(200));
  expect(search).toHaveBeenLastCalledWith(""); expect(suggestPn).toHaveBeenCalledTimes(1);
  expect(vi.mocked(suggestPn).mock.calls[0][1]?.aborted).toBe(true); unmount();
});
