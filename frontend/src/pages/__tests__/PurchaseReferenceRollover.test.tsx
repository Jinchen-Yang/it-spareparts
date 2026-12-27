import { Grid } from "antd";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "../../test/antdRender";
import PurchaseRecordsPage from "../purchases/PurchaseRecordsPage";

const listRecentPurchases = vi.fn();
const fetchPoolReference = vi.fn();
vi.mock("../../api", () => ({
  api: { get: vi.fn() },
  default: { get: vi.fn() },
  listRecentPurchases: (...args: unknown[]) => listRecentPurchases(...args),
}));
vi.mock("../../api/poolAnalysis", () => ({
  fetchPoolReference: (...args: unknown[]) => fetchPoolReference(...args),
}));

const row = {
  line_id: 9, part_id: 42, pn_std: "PN-4T", pool_group_id: 7, pool_name: "4T 硬盘池",
  data_status: "已生效", qty: 1, unit_price: 500, line_amount: 500, is_tax_inclusive: false,
};
function reference(range: string, date_from: string, date_to: string) {
  return {
    part_id: row.part_id, pn_std: row.pn_std,
    pool: { group_id: 7, name: row.pool_name, member_count: 2 },
    window: { range, date_from, date_to, as_of: date_to },
    purchase_reference: { constraint: { status: "unset" }, pool_stats: { order_count: 7, weighted_avg: 987.65 } },
    sales_reference: { restricted: true },
  };
}

function PoolTarget() {
  const { pathname, search } = useLocation();
  return <output data-testid="target">{pathname}{search}</output>;
}

async function expandBeforeMidnight(device: string, days: 7 | 30) {
  vi.spyOn(Grid, "useBreakpoint").mockReturnValue({ md: device === "桌面" });
  const order_date = days === 7 ? "2026-12-20" : "2026-11-27";
  listRecentPurchases
    .mockResolvedValueOnce({ data: { days, total: 1, items: [{ ...row, order_date }] } })
    .mockResolvedValue({ data: { days, total: 0, items: [] } });
  const { container } = render(<MemoryRouter initialEntries={[`/purchases/records?days=${days}`]}>
    <Routes>
      <Route path="/purchases/records" element={<PurchaseRecordsPage />} />
      <Route path="/pool-analysis/:groupId" element={<PoolTarget />} />
    </Routes>
  </MemoryRouter>);
  await act(async () => {});
  const expand = device === "桌面" ? container.querySelector(".ant-table-row-expand-icon")!
    : screen.getByRole("button", { name: "查看采购记录 PN-4T 详情" });
  await act(async () => { fireEvent.click(expand); });
  expect(fetchPoolReference).toHaveBeenCalledTimes(1);
  expect(listRecentPurchases).toHaveBeenCalledTimes(1);
}

function expectNewDay(days: number) {
  expect(screen.queryByTestId("target")).toBeNull();
  expect(listRecentPurchases).toHaveBeenCalledTimes(2);
  expect(listRecentPurchases).toHaveBeenLastCalledWith(expect.objectContaining({ days }));
  expect(screen.queryAllByText(row.pn_std)).toHaveLength(0);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText("查看池详情")).toBeNull();
  expect(document.body).not.toHaveTextContent("987.65");
  expect(fetchPoolReference).toHaveBeenCalledTimes(1);
}

describe("采购明细已展开的真实参考卡在上海换日回调延迟时复核日期", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    vi.setSystemTime(new Date("2026-12-26T23:59:30+08:00"));
    localStorage.setItem("permissions", JSON.stringify({ page_pool_analysis: true }));
    listRecentPurchases.mockReset();
    fetchPoolReference.mockReset().mockResolvedValue(reference("custom", "2026-12-20", "2026-12-26"));
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.useRealTimers();
    localStorage.clear();
  });

  it.each(["桌面", "手机"])("%s零点前请求的近 30 天均价次日才返回，不与已移出窗口的采购行同时展示", async (device) => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    fetchPoolReference.mockImplementationOnce(async () => {
      await pending;
      return reference("30d", "2026-11-28", "2026-12-27");
    });
    await expandBeforeMidnight(device, 30);
    // 只改变时钟，不触发换日定时器、窗口聚焦或页面重绘。
    vi.setSystemTime(new Date("2026-12-27T00:00:01+08:00"));
    await act(async () => { release(); });
    expectNewDay(30);
  });

  it.each(["桌面", "手机"])("%s次日点击已展开卡内的详情链接会先刷新列表，不跳到昨日的 7 天区间", async (device) => {
    await expandBeforeMidnight(device, 7);
    const link = screen.getByRole("link", { name: "查看互通池详情" });
    expect(link).toHaveAttribute("href", expect.stringContaining("to=2026-12-26"));
    vi.setSystemTime(new Date("2026-12-27T00:00:01+08:00"));
    await act(async () => { fireEvent.click(link); });
    expectNewDay(7);
  });

  it("同日点击卡内链接可正常进入原 7 天区间，不重复查询", async () => {
    await expandBeforeMidnight("桌面", 7);
    expect(document.body).toHaveTextContent("987.65");
    await act(async () => { fireEvent.click(screen.getByText("查看池详情")); });
    expect(screen.getByTestId("target")).toHaveTextContent(
      "/pool-analysis/7?range=custom&from=2026-12-20&to=2026-12-26&pn=PN-4T&side=purchase",
    );
    expect(listRecentPurchases).toHaveBeenCalledTimes(1);
  });
});
