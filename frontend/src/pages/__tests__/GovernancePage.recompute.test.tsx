import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, screen, waitFor } from "../../test/antdRender";
import { renderUrlPage } from "../../test/urlStateRender";
import type { RecomputeJob } from "../governance/MergeHistory";
import GovernancePage from "../GovernancePage";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../../api", () => ({ default: api, api }));

const merge = {
  merge_log_id: 9, source_pn: "OLD-PN", target_pn: "NEW-PN", created_at: "2026-10-01T16:05:00Z",
  reason: "手工合并", reverted: false, affected_counts: {},
};
const candidate = { id: 7, source_pn: "OLD-PN", candidate_pn: "NEW-PN", source_volume: 1 };
const job = (status: RecomputeJob["status"], operation: RecomputeJob["operation"] = "merge"): RecomputeJob => ({
  merge_log_id: 9, version: operation === "merge" ? 1 : 2, operation, status, attempts: 1,
  error: status === "failed" ? "成本重算失败，请重试" : null,
});

let current: RecomputeJob | null;
let candidates: (typeof candidate)[];
const historyCalls = () => api.get.mock.calls.filter(([url]) => url === "/governance/merges").length;

beforeEach(() => {
  vi.resetAllMocks();
  current = job("pending");
  candidates = [candidate];
  localStorage.setItem("role", "sales");
  localStorage.setItem("permissions", JSON.stringify({ page_governance: true }));
  api.get.mockImplementation(async (url: string) => {
    if (url === "/governance/candidates") return { data: { total: candidates.length, items: candidates } };
    if (url === "/governance/merges") return { data: { total: 1,
      items: [{ ...merge, reverted: current?.operation === "unmerge", recompute_job: current }] } };
    return { data: url === "/governance/parts" ? { total: 0, items: [] } : null };
  });
});
afterEach(() => { cleanup(); localStorage.clear(); vi.useRealTimers(); });

it("候选审批只确认合并已提交，历史页展示同一任务", async () => {
  api.post.mockImplementation(async () => {
    candidates = [];
    return { data: { merge: { merge_log_id: 9, recompute_job: current } } };
  });
  renderUrlPage(<GovernancePage />, "/governance?tab=candidates");
  fireEvent.click(await screen.findByRole("button", { name: /合\s*并/ }));
  fireEvent.click(await screen.findByRole("button", { name: "确认合并" }));
  expect(await screen.findByText("已合并，等待重算。可在合并历史查看进度。")).toBeVisible();
  expect(api.post).toHaveBeenCalledExactlyOnceWith("/governance/candidates/7/review", { action: "merge" });
  expect(screen.queryByText(/重算完成|已合并并重算/)).toBeNull();
  fireEvent.click(screen.getByRole("tab", { name: "合并历史" }));
  expect(await screen.findByText("合并后等待重算")).toBeVisible();
});

it("手工合并状态按当前页轮询，完成或离开合并历史时停止", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  renderUrlPage(<GovernancePage />, "/governance?tab=merges");
  await act(async () => {});
  expect(screen.getByText("合并后等待重算")).toBeVisible();
  expect(historyCalls()).toBe(1);

  current = job("running");
  await tick(4000);
  expect(screen.getByText("合并后正在重算")).toBeVisible();
  fireEvent.click(screen.getByRole("tab", { name: "型号治理" }));
  await tick(8000);
  expect(historyCalls()).toBe(2);

  fireEvent.click(screen.getByRole("tab", { name: "合并历史" }));
  await act(async () => {});
  current = job("succeeded");
  await tick(4000);
  expect(screen.getByText("合并后重算完成")).toBeVisible();
  expect(historyCalls()).toBe(4);
  await tick(8000);
  expect(historyCalls()).toBe(4);
});

it("回滚成功与重算分开发回执，普通治理用户可按失败版本重试", async () => {
  current = job("succeeded");
  api.post.mockImplementation(async (url: string) => {
    if (url === "/governance/parts/unmerge") {
      current = job("failed", "unmerge");
      return { data: { recompute_job: current } };
    }
    current = job("pending", "unmerge");
    return { data: current };
  });
  renderUrlPage(<GovernancePage />, "/governance?tab=merges");
  fireEvent.click(await screen.findByRole("button", { name: /回\s*滚/ }));
  fireEvent.click(await screen.findByRole("button", { name: "确认回滚" }));
  expect(await screen.findByText("回滚后重算失败")).toBeVisible();
  expect(screen.getByText("已回滚")).toBeVisible();
  expect(screen.getByText("成本重算失败，请重试")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "重试重算" }));
  expect(await screen.findByText("回滚后等待重算")).toBeVisible();
  expect(api.post.mock.calls).toEqual([
    ["/governance/parts/unmerge", { merge_log_id: 9, async_recompute: true }],
    ["/governance/merges/9/recompute/retry", { version: 2 }],
  ]);
  expect(screen.queryByRole("button", { name: "重试重算" })).toBeNull();
});

it("旧版本重试冲突后重新读取历史，仅更新状态", async () => {
  current = job("failed");
  api.post.mockImplementation(async () => {
    current = job("succeeded", "unmerge");
    throw { response: { status: 409, data: { detail: "任务版本已变化" } } };
  });
  renderUrlPage(<GovernancePage />, "/governance?tab=merges");
  fireEvent.click(await screen.findByRole("button", { name: "重试重算" }));
  expect(await screen.findByText("回滚后重算完成")).toBeVisible();
  expect(api.post).toHaveBeenCalledExactlyOnceWith("/governance/merges/9/recompute/retry", { version: 1 });
  expect(screen.queryByRole("button", { name: "重试重算" })).toBeNull();
});

it("权限撤销时隐藏失败任务重试，旧记录和跳过任务保留原意", async () => {
  localStorage.setItem("permissions", JSON.stringify({ page_governance: false }));
  current = job("failed");
  renderUrlPage(<GovernancePage />, "/governance?tab=merges");
  expect(await screen.findByText("合并后重算失败")).toBeVisible();
  expect(screen.queryByRole("button", { name: "重试重算" })).toBeNull();

  for (const [state, label] of [[null, "暂无重算记录"], [job("skipped"), "合并后已跳过重算"]] as const) {
    fireEvent.click(screen.getByRole("tab", { name: "型号治理" }));
    current = state;
    fireEvent.click(screen.getByRole("tab", { name: "合并历史" }));
    await waitFor(() => expect(screen.getByText(label)).toBeVisible());
    expect(screen.queryByRole("button", { name: "重试重算" })).toBeNull();
  }
});

it("后台读状态断线不会误报任务失败，恢复查询无需再写入", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  renderUrlPage(<GovernancePage />, "/governance?tab=merges");
  await act(async () => {});
  api.get.mockRejectedValueOnce(new Error("network unavailable"));
  await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
  expect(screen.getByText("合并后等待重算")).toBeVisible();
  expect(screen.queryByText("合并后重算失败")).toBeNull();
  current = job("succeeded");
  fireEvent.click(screen.getByRole("button", { name: "重新加载" }));
  await act(async () => {});
  expect(screen.getByText("合并后重算完成")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
});
