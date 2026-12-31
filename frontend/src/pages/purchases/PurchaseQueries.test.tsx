import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Grid } from "antd";
import { MemoryRouter } from "react-router-dom";
import { act, cleanupAntd, fireEvent, render, screen, waitFor, within } from "../../test/antdRender";
import PurchaseAnalysisPage from "./PurchaseAnalysisPage";
import PurchaseExceptionsPage from "./PurchaseExceptionsPage";

const api = vi.hoisted(() => ({
  fetchPurchaseAnalysis: vi.fn(), fetchPurchaseDrill: vi.fn(), fetchCancellationStats: vi.fn(),
}));
vi.mock("../../api", () => api);
vi.mock("../../components/pools/PoolReferencePanel", () => ({ default: () => null }));

const breakpoint = vi.spyOn(Grid, "useBreakpoint");
function analysis(pn: string) {
  return { data: {
    window: { since: "2026-12-01", until: "2026-12-07", freq_threshold: 3 },
    kpi: { order_count: 4, order_count_by_source: { 直采: 4 }, part_count: 1, frequent_count: 1 },
    rows: [{ part_id: 10, pn_std: pn, channels: [], description: "硬盘", total_qty: 8, buy_times: 4 }],
    source_composition: [],
  } };
}

beforeEach(() => {
  localStorage.clear();
  breakpoint.mockReturnValue({ md: true });
  api.fetchPurchaseAnalysis.mockResolvedValue(analysis("PN-7"));
});
afterEach(async () => { await cleanupAntd(); vi.resetAllMocks(); });

it.each(["桌面", "手机"])("%s型号分析切窗口后不沿用旧汇总、列表或详情，可按当前条件重试", async device => {
  breakpoint.mockReturnValue({ md: device === "桌面" });
  api.fetchPurchaseDrill.mockResolvedValue({ data: { items: [] } });
  render(<MemoryRouter><PurchaseAnalysisPage /></MemoryRouter>);
  await screen.findByText("PN-7");
  const next = screen.getByRole("radio", { name: "近 30 天" });
  if (device === "手机") {
    fireEvent.click(screen.getByRole("button", { name: /查看型号 PN-7/ }));
    await screen.findByRole("dialog");
  }
  api.fetchPurchaseAnalysis.mockRejectedValueOnce(new Error()).mockResolvedValueOnce(analysis("PN-30"));
  fireEvent.click(next);
  await waitFor(() => expect(api.fetchPurchaseAnalysis).toHaveBeenCalledTimes(2));
  expect(screen.queryByText("直采 4")).toBeNull();
  expect(screen.queryAllByText("PN-7")).toHaveLength(0);
  expect(screen.queryByText("窗口内没有采购数据")).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
  const error = await screen.findByRole("alert");
  fireEvent.click(within(error).getByRole("button", { name: /重\s*试/ }));
  await screen.findByText("PN-30");
  expect(api.fetchPurchaseAnalysis).toHaveBeenLastCalledWith({ days: 30, exclude_designated: true });
});

it("取消排除指定采购后发出慢请求，重新排除后不得复用或落地上一轮数据", async () => {
  render(<MemoryRouter><PurchaseAnalysisPage /></MemoryRouter>);
  await screen.findByText("PN-7");
  let finish!: (value: ReturnType<typeof analysis>) => void;
  api.fetchPurchaseAnalysis.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce(analysis("PN-NEW"));
  const toggle = screen.getByRole("checkbox", { name: "排除指定采购" });
  fireEvent.click(toggle);
  expect(screen.queryByText("PN-7")).toBeNull();
  fireEvent.click(toggle);
  await screen.findByText("PN-NEW");
  await act(async () => finish(analysis("PN-OLD")));
  expect(screen.queryByText("PN-OLD")).toBeNull();
  expect(screen.getByText("PN-NEW")).toBeInTheDocument();
});

it.each(["桌面", "手机"])("%s逐笔比价失败不报空，重试只查询该型号", async device => {
  breakpoint.mockReturnValue({ md: device === "桌面" });
  api.fetchPurchaseDrill.mockRejectedValueOnce(new Error()).mockResolvedValueOnce({
    data: { items: [{ line_id: 12, purchaser: "采购甲", qty: 4 }] },
  });
  const { container } = render(<MemoryRouter><PurchaseAnalysisPage /></MemoryRouter>);
  await screen.findByText("PN-7");
  fireEvent.click(device === "桌面" ? container.querySelector(".ant-table-row-expand-icon")!
    : screen.getByRole("button", { name: /查看型号 PN-7/ }));
  const error = await screen.findByRole("alert");
  expect(error).toHaveTextContent("逐笔比价加载失败");
  expect(screen.queryByText("窗口内无逐笔记录")).toBeNull();
  fireEvent.click(within(error).getByRole("button", { name: /重\s*试/ }));
  await screen.findByText(/采购甲/);
  expect(api.fetchPurchaseAnalysis).toHaveBeenCalledTimes(1);
  expect(api.fetchPurchaseDrill).toHaveBeenLastCalledWith({ part_id: 10, days: 7, exclude_designated: true });
});

it.each(["桌面", "手机"])("%s采购异常从按月切到按季失败可重试且不再展示月度数据", async device => {
  breakpoint.mockReturnValue({ md: device === "桌面" });
  const row = { period: "2026-12", total: 2, cancelled: 1, cancel_rate: 50, by_status: {} };
  api.fetchCancellationStats.mockResolvedValueOnce({ data: { summary: row, rows: [row] } })
    .mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce({ data: { summary: row, rows: [{ ...row, period: "2026-Q4" }] } });
  render(<MemoryRouter><PurchaseExceptionsPage /></MemoryRouter>);
  await screen.findByText("2026-12");
  fireEvent.click(screen.getByRole("radio", { name: "按季" }));
  await waitFor(() => expect(api.fetchCancellationStats).toHaveBeenCalledTimes(2));
  expect(screen.queryByText("2026-12")).toBeNull();
  expect(screen.queryByText(/累计取消|暂无取消/)).toBeNull();
  fireEvent.click(await screen.findByRole("button", { name: /重\s*试/ }));
  await screen.findByText("2026-Q4");
  expect(api.fetchCancellationStats).toHaveBeenLastCalledWith({ granularity: "quarter" });
});
