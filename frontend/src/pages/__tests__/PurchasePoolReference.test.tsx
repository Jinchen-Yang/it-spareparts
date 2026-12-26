import { act, cleanup, fireEvent, render, screen, waitFor } from "../../test/antdRender";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { Grid } from "antd";

const fetchPurchaseAnalysis = vi.fn();
const fetchPurchaseDrill = vi.fn();
const fetchPoolReference = vi.fn();
const listRecentPurchases = vi.fn();
const getSystemSettings = vi.fn();
vi.mock("../../api", () => ({
  api: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
  fetchPurchaseAnalysis: (...args: unknown[]) => fetchPurchaseAnalysis(...args),
  fetchPurchaseDrill: (...args: unknown[]) => fetchPurchaseDrill(...args),
  listRecentPurchases: (...args: unknown[]) => listRecentPurchases(...args),
}));
vi.mock("../../api/poolAnalysis", () => ({
  fetchPoolReference: (...args: unknown[]) => fetchPoolReference(...args),
}));
vi.mock("../../components/pools/PoolReferenceCard", () => ({
  default: ({ reference, side }: {
    reference: { part_id: number; range: string; date_from?: string; date_to?: string }; side: string;
  }) => (
    <div data-testid={`pool-reference-${reference.part_id}`} data-range={reference.range}
      data-from={reference.date_from} data-to={reference.date_to}>池价格参考 {reference.part_id} {side}</div>
  ),
}));
vi.mock("../../api/systemSettings", () => ({
  getSystemSettings: (...args: unknown[]) => getSystemSettings(...args),
}));

import PurchaseAnalysisPage from "../purchases/PurchaseAnalysisPage";
import PurchaseRecordsPage from "../purchases/PurchaseRecordsPage";
import { TaxBasisProvider } from "../../context/TaxBasis";

const breakpoint = vi.spyOn(Grid, "useBreakpoint");

const analysisRow = {
  part_id: 42, pn_std: "PN-4T", pool_group_id: 7, pool_name: "4T 硬盘池",
  needs_review: false, description: "4T SAS", brand: "Seagate", buy_times: 2,
  total_qty: 3, daily: [1, 2], price_ex_min: 500, price_ex_max: 600,
  price_ex_last: 550, price_ex_avg: 540, price_inc_min: null, price_inc_max: null,
  price_inc_last: null, price_inc_avg: null, price_trend: "flat", source_types: [],
  is_frequent: false, advice: "普通", channels: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  breakpoint.mockReturnValue({ md: true });
  fetchPoolReference.mockImplementation(async (part_id, params) => ({ part_id, ...params }));
  getSystemSettings.mockResolvedValue({ data: {
    purchase_display_basis: "both",
    sales_display_basis: "ex",
    maintenance_display_basis: "both",
    version: 1,
  } });
  fetchPurchaseAnalysis.mockResolvedValue({ data: {
    window: { days: 7, since: "2026-07-01", until: "2026-07-07", freq_threshold: 3,
      exclude_designated: true, daily: true },
    kpi: { total_amount: 550, total_amount_inc: null, total_amount_ex: 550,
      order_count: 1, order_count_by_source: {}, part_count: 1, frequent_count: 0,
      shown: 1, truncated: 0 },
    source_composition: [], rows: [analysisRow],
  } });
  fetchPurchaseDrill.mockResolvedValue({ data: { part_id: 42, days: 7, items: [] } });
  listRecentPurchases.mockResolvedValue({ data: { total: 1, page: 1, page_size: 50, days: 30,
    items: [{
      line_id: 9, part_id: 42, order_no: "CG-9", order_date: "2026-07-02",
      purchaser: "张三", source_type: "销售订单", data_status: "已生效", supplier: "供应商甲",
      pn_std: "PN-4T", pool_group_id: 7, pool_name: "4T 硬盘池", needs_review: false,
      description: "4T SAS", brand: "Seagate", qty: 3, is_tax_inclusive: false,
      unit_price: 550, line_amount: 1650,
    }],
  } });
});
afterEach(cleanup);

function routes(page: "analysis" | "records", withPolicy = false) {
  const Page = page === "analysis" ? PurchaseAnalysisPage : PurchaseRecordsPage;
  const path = page === "analysis" ? "/purchases/analysis" : "/purchases/records";
  const content = <MemoryRouter initialEntries={[path]}><Routes>
      <Route path={path} element={<Page />} />
      <Route path="/pool-analysis/:groupId" element={<div>池详情桩</div>} />
    </Routes></MemoryRouter>;
  return render(withPolicy ? <TaxBasisProvider>{content}</TaxBasisProvider> : content);
}

function RecordsWithQuery() {
  const { search } = useLocation();
  return <><output data-testid="records-query">{search}</output><PurchaseRecordsPage /></>;
}

describe("采购明细查询结果与筛选条件一致", () => {
  it.each(["桌面", "手机"])("%s从近 90 天切到近 7 天失败时清除旧记录和详情，切回后可重新加载", async (device) => {
    breakpoint.mockReturnValue({ md: device === "桌面" });
    render(<MemoryRouter initialEntries={["/purchases/records?days=90"]}>
      <RecordsWithQuery />
    </MemoryRouter>);
    await screen.findByText("PN-4T");
    expect(listRecentPurchases).toHaveBeenLastCalledWith(expect.objectContaining({ days: 90 }));
    const sevenDays = screen.getByRole("radio", { name: "近 7 天" });
    if (device === "手机") {
      fireEvent.click(screen.getByRole("button", { name: "查看采购记录 PN-4T 详情" }));
      await screen.findByTestId("pool-reference-42");
    } else {
      expect(screen.getByText("共 1 条")).toBeInTheDocument();
    }

    listRecentPurchases.mockRejectedValueOnce(new Error("查询失败"));
    fireEvent.click(sevenDays);
    await screen.findByText("查询失败，请稍后重试");
    expect(screen.getByTestId("records-query")).toHaveTextContent("days=7");
    expect(listRecentPurchases).toHaveBeenLastCalledWith(expect.objectContaining({ days: 7 }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.queryByText("PN-4T")).toBeNull();
    expect(screen.queryByText("共 1 条")).toBeNull();

    fireEvent.click(screen.getByRole("radio", { name: "近 90 天" }));
    await screen.findByText("PN-4T");
    expect(listRecentPurchases).toHaveBeenLastCalledWith(expect.objectContaining({ days: 90 }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("采购明细供应商权限", () => {
  const records = () => (
    <MemoryRouter initialEntries={["/purchases/records?q=PN&supplier=Acme&days=90"]}>
      <RecordsWithQuery />
    </MemoryRouter>
  );

  it.each([{ data_supplier: false }, {}])("无权限时首个请求即忽略旧链接的供应商，并清理地址 %j", async (permissions) => {
    localStorage.setItem("permissions", JSON.stringify(permissions));
    render(records());
    await screen.findByText("PN-4T");
    expect(listRecentPurchases).toHaveBeenCalled();
    for (const [params] of listRecentPurchases.mock.calls) {
      expect(params).toMatchObject({ q: "PN", days: 90 });
      expect(params.supplier).toBeUndefined();
    }
    expect(screen.getByTestId("records-query")).toHaveTextContent("?q=PN&days=90");
    expect(screen.queryByPlaceholderText("供应商")).toBeNull();
    expect(screen.queryByText("供应商甲")).toBeNull();
  });

  it("授权时恢复筛选，撤权后停止发送并隐藏原有供应商信息", async () => {
    localStorage.setItem("permissions", JSON.stringify({ data_supplier: true }));
    const { rerender } = render(records());
    await screen.findByText("供应商甲");
    expect(screen.getByPlaceholderText("供应商")).toHaveValue("Acme");
    expect(listRecentPurchases).toHaveBeenCalledWith(expect.objectContaining({ supplier: "Acme" }));

    localStorage.setItem("permissions", JSON.stringify({ data_supplier: false }));
    rerender(records());
    await waitFor(() => expect(listRecentPurchases).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: "PN", supplier: undefined }),
    ));
    expect(screen.queryByPlaceholderText("供应商")).toBeNull();
    expect(screen.queryByText("供应商甲")).toBeNull();
  });
});

describe("采购页池身份与同源参考卡", () => {
  it.each(["桌面", "手机"])("%s跨上海零点等待新列表时隐藏昨日明细、总数和详情，空结果返回后也不恢复", async (device) => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      // 7 月 2 日的采购记录在 7 月 31 日恰好是近 30 天的首日，8 月 1 日移出窗口。
      vi.setSystemTime(new Date("2026-07-31T15:59:59Z"));
      breakpoint.mockReturnValue({ md: device === "桌面" });
      const records = () => <MemoryRouter><PurchaseRecordsPage /></MemoryRouter>;
      const { container, rerender } = render(records());
      await screen.findByText("PN-4T");
      expect(screen.getByText("共 1 条")).toBeInTheDocument();
      fireEvent.click(device === "桌面" ? container.querySelector(".ant-table-row-expand-icon")!
        : screen.getByRole("button", { name: "查看采购记录 PN-4T 详情" }));
      await screen.findByTestId("pool-reference-42");

      let finish!: () => void;
      const pending = new Promise<void>((resolve) => { finish = resolve; });
      listRecentPurchases.mockClear().mockImplementationOnce(async () => {
        await pending;
        return { data: { total: 0, page: 1, page_size: 50, days: 30, items: [] } };
      });
      vi.setSystemTime(new Date("2026-07-31T16:00:00Z"));
      rerender(records());
      expect(listRecentPurchases).toHaveBeenCalledWith(expect.objectContaining({ days: 30 }));

      const expectPreviousDayHidden = () => {
        expect(screen.queryAllByText("PN-4T")).toHaveLength(0);
        expect(screen.queryByText("共 1 条")).toBeNull();
        expect(screen.queryByRole("dialog")).toBeNull();
        expect(screen.queryByTestId("pool-reference-42")).toBeNull();
      };
      await waitFor(expectPreviousDayHidden);
      await act(async () => { finish(); });
      expectPreviousDayHidden();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(["桌面", "手机"])("%s已展开的近 30 天参考卡跨上海零点后按原预设重新查询", async (device) => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      vi.setSystemTime(new Date("2026-12-31T15:59:59Z"));
      breakpoint.mockReturnValue({ md: device === "桌面" });
      const records = () => <MemoryRouter><PurchaseRecordsPage /></MemoryRouter>;
      const { container, rerender } = render(records());
      await screen.findByText("PN-4T");
      fireEvent.click(device === "桌面" ? container.querySelector(".ant-table-row-expand-icon")!
        : screen.getByRole("button", { name: "查看采购记录 PN-4T 详情" }));
      await screen.findByTestId("pool-reference-42");
      fetchPoolReference.mockClear();

      vi.setSystemTime(new Date("2026-12-31T16:00:00Z"));
      rerender(records());
      await waitFor(() => expect(fetchPoolReference).toHaveBeenCalledWith(42, {
        range: "30d", date_from: undefined, date_to: undefined, purchase_type: undefined,
      }));
      expect(await screen.findByTestId("pool-reference-42")).toHaveAttribute("data-range", "30d");
    } finally {
      vi.useRealTimers();
    }
  });

  it("近 7 天采购明细的池链接与参考卡同取含上海今天的 7 个自然日", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      vi.setSystemTime(new Date("2026-12-31T16:00:00Z"));
      const { container } = render(
        <MemoryRouter initialEntries={["/purchases/records?days=7"]}>
          <PurchaseRecordsPage />
        </MemoryRouter>,
      );
      const link = await screen.findByRole("link", { name: "查看互通池 4T 硬盘池" });
      expect(listRecentPurchases).toHaveBeenCalledWith(expect.objectContaining({ days: 7 }));
      expect(link).toHaveAttribute("href",
        "/pool-analysis/7?range=custom&from=2026-12-26&to=2027-01-01&pn=PN-4T&side=purchase");
      fireEvent.click(container.querySelector(".ant-table-row-expand-icon")!);
      const card = await screen.findByTestId("pool-reference-42");
      expect(card).toHaveAttribute("data-from", "2026-12-26");
      expect(card).toHaveAttribute("data-to", "2027-01-01");
    } finally {
      vi.useRealTimers();
    }
  });

  it("采购分析型号行显示池标签，展开后在逐笔记录前显示采购侧参考卡", async () => {
    const { container } = routes("analysis");
    await screen.findByText("PN-4T");
    expect(screen.getByRole("link", { name: "查看互通池 4T 硬盘池" }))
      .toHaveAttribute("href", "/pool-analysis/7?range=custom&from=2026-07-01&to=2026-07-07&pn=PN-4T&side=purchase");

    const expand = container.querySelector<HTMLButtonElement>(".ant-table-row-expand-icon");
    if (expand) fireEvent.click(expand);
    else fireEvent.click(screen.getByRole("button", { name: "查看型号 PN-4T 的采购分析与逐笔比价" }));
    const reference = await screen.findByTestId("pool-reference-42");
    expect(reference).toHaveTextContent("purchase");
    expect(reference).toHaveAttribute("data-range", "custom");
    expect(reference).toHaveAttribute("data-from", "2026-07-01");
    expect(reference).toHaveAttribute("data-to", "2026-07-07");
    await waitFor(() => expect(fetchPurchaseDrill).toHaveBeenCalled());
  });

  it("采购明细型号行显示池标签，展开后显示采购侧参考卡", async () => {
    const { container } = routes("records");
    await screen.findByText("PN-4T");
    expect(screen.getByRole("link", { name: "查看互通池 4T 硬盘池" }))
      .toHaveAttribute("href", "/pool-analysis/7?range=30d&pn=PN-4T&side=purchase");

    const expand = container.querySelector<HTMLButtonElement>(".ant-table-row-expand-icon");
    if (expand) fireEvent.click(expand);
    else fireEvent.click(screen.getByRole("button", { name: "查看采购记录 PN-4T 详情" }));
    const reference = await screen.findByTestId("pool-reference-42");
    expect(reference).toHaveTextContent("purchase");
    expect(reference).toHaveAttribute("data-range", "30d");
  });

  it("移动端采购明细按管理员含税口径隐藏未税价格字段", async () => {
    breakpoint.mockReturnValue({ md: false });
    getSystemSettings.mockResolvedValue({ data: {
      purchase_display_basis: "inc",
      sales_display_basis: "ex",
      maintenance_display_basis: "both",
      version: 1,
    } });
    routes("records", true);

    const rowButton = await screen.findByRole("button", { name: "查看采购记录 PN-4T 详情" });
    await waitFor(() => expect(rowButton).toHaveTextContent("单价(含税)"));
    expect(rowButton).not.toHaveTextContent("单价(不含税)");
    fireEvent.click(rowButton);
    expect(await screen.findByText("单价(含税)")).toBeInTheDocument();
    expect(screen.queryByText("单价(不含税)")).toBeNull();
    expect(screen.queryByText("金额(不含税)")).toBeNull();
    expect(screen.queryByText("供应商甲")).toBeNull();
  });

  it("移动端采购逐笔下钻按管理员未税口径隐藏含税价格", async () => {
    breakpoint.mockReturnValue({ md: false });
    getSystemSettings.mockResolvedValue({ data: {
      purchase_display_basis: "ex",
      sales_display_basis: "ex",
      maintenance_display_basis: "both",
      version: 1,
    } });
    fetchPurchaseDrill.mockResolvedValue({ data: {
      part_id: 42,
      days: 7,
      items: [{
        line_id: 9,
        order_no: "CG-9",
        order_date: "2026-07-02",
        purchaser: "张三",
        supplier: "供应商甲",
        source_channel: "销售订单",
        is_tax_inclusive: false,
        price_inc: 621.5,
        price_ex: 550,
        qty: 3,
      }],
    } });
    routes("analysis", true);

    fireEvent.click(await screen.findByRole("button", { name: "查看型号 PN-4T 的采购分析与逐笔比价" }));
    const drill = await screen.findByText(/单号 CG-9.*未税 550/);
    expect(drill).not.toHaveTextContent("含税");
  });
});
