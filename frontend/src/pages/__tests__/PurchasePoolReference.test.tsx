import { act, cleanup, fireEvent, render, screen, waitFor, within } from "../../test/antdRender";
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

const purchaseRow = {
  line_id: 9, part_id: 42, order_no: "CG-9", order_date: "2026-07-02",
  purchaser: "张三", source_type: "销售订单", data_status: "已生效", supplier: "供应商甲",
  pn_std: "PN-4T", pool_group_id: 7, pool_name: "4T 硬盘池", needs_review: false,
  description: "4T SAS", brand: "Seagate", qty: 3, is_tax_inclusive: false,
  unit_price: 550, line_amount: 1650,
};

function grantPoolAccess(extra: { data_supplier?: boolean } = {}) {
  localStorage.setItem("permissions", JSON.stringify({ page_pool_analysis: true, ...extra }));
}

beforeEach(() => {
  vi.clearAllMocks();
  listRecentPurchases.mockReset();
  localStorage.clear();
  grantPoolAccess();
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
    items: [purchaseRow],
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
  async function expectQueryError() {
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("查询失败，请稍后重试");
    expect(screen.queryByText(/没有符合条件的采购记录|暂无数据|No data|共 0 条/)).toBeNull();
    return within(alert).getByRole("button", { name: /重\s*试/ });
  }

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
    await expectQueryError();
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

  it.each(["桌面", "手机"])("%s翻页失败后按原筛选条件和页码重试", async (device) => {
    breakpoint.mockReturnValue({ md: device === "桌面" });
    const filters = { q: "PN", days: 90, page_size: 20, status: "全部" };
    const data = { days: 90, page_size: 20, total: 21 };
    listRecentPurchases
      .mockResolvedValueOnce({ data: { ...data, page: 1, items: [purchaseRow] } })
      .mockRejectedValueOnce(new Error("查询失败"))
      .mockResolvedValueOnce({ data: { ...data, page: 2, items: [{ ...purchaseRow, pn_std: "PN-8T" }] } });
    render(<MemoryRouter initialEntries={["/purchases/records?q=PN&days=90&pageSize=20&status=全部"]}>
      <RecordsWithQuery />
    </MemoryRouter>);
    await screen.findByText("PN-4T");
    fireEvent.click(screen.getByTitle("2"));
    const retry = await expectQueryError();
    expect(screen.queryByText("PN-4T")).toBeNull();
    expect(screen.getByTestId("records-query")).toHaveTextContent("page=2");
    expect(listRecentPurchases).toHaveBeenLastCalledWith(expect.objectContaining({ ...filters, page: 2 }));
    fireEvent.click(retry);
    await screen.findByText("PN-8T");
    expect(listRecentPurchases).toHaveBeenLastCalledWith(expect.objectContaining({ ...filters, page: 2 }));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("第一页查询失败后再次提交相同关键词也会重新查询", async () => {
    listRecentPurchases.mockRejectedValueOnce(new Error("查询失败"));
    render(<MemoryRouter initialEntries={["/purchases/records?q=PN&page=1"]}>
      <RecordsWithQuery />
    </MemoryRouter>);
    await expectQueryError();
    fireEvent.keyDown(screen.getByPlaceholderText("型号 / 描述 / 品牌关键词"), { key: "Enter", keyCode: 13 });
    await screen.findByText("PN-4T");
    expect(listRecentPurchases).toHaveBeenCalledTimes(2);
    expect(listRecentPurchases).toHaveBeenLastCalledWith(expect.objectContaining({ q: "PN", page: 1 }));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("总页数缩小时保留筛选条件和每页条数，修正地址并重查末页", async () => {
    grantPoolAccess({ data_supplier: true });
    const data = { days: 90, page_size: 20, total: 21 };
    listRecentPurchases
      .mockResolvedValueOnce({ data: { ...data, page: 4, items: [] } })
      .mockResolvedValueOnce({ data: { ...data, page: 2, items: [purchaseRow] } });
    render(<MemoryRouter initialEntries={["/purchases/records?q=PN&supplier=Acme&days=90&pageSize=20&status=全部&page=4"]}>
      <RecordsWithQuery />
    </MemoryRouter>);
    await screen.findByText("PN-4T");
    const filters = { q: "PN", supplier: "Acme", days: 90, page_size: 20, status: "全部" };
    expect(listRecentPurchases.mock.calls.map(([params]) => params)).toEqual([
      { ...filters, page: 4 }, { ...filters, page: 2 },
    ]);
    const query = new URLSearchParams(screen.getByTestId("records-query").textContent ?? "");
    expect(Object.fromEntries(query)).toMatchObject({
      q: "PN", supplier: "Acme", days: "90", pageSize: "20", status: "全部", page: "2",
    });
  });
});

describe("采购明细互通池权限", () => {
  it.each(["桌面", "手机"])("%s无池分析权限时保留采购信息，隐藏池入口且不请求参考卡", async (device) => {
    breakpoint.mockReturnValue({ md: device === "桌面" });
    localStorage.setItem("permissions", JSON.stringify(device === "桌面" ? { page_pool_analysis: false } : {}));
    const { container } = routes("records");
    await screen.findByText("PN-4T");
    expect(screen.queryByRole("link", { name: /查看互通池/ })).toBeNull();
    if (device === "手机") {
      fireEvent.click(screen.getByRole("button", { name: "查看采购记录 PN-4T 详情" }));
      expect(await screen.findByRole("dialog")).toHaveTextContent("CG-9");
    } else {
      expect(container.querySelector(".ant-table-row-expand-icon")).toBeNull();
    }
    expect(screen.queryByTestId("pool-reference-42")).toBeNull();
    expect(fetchPoolReference).not.toHaveBeenCalled();
  });
});

describe("采购明细供应商权限", () => {
  const records = () => (
    <MemoryRouter initialEntries={["/purchases/records?q=PN&supplier=Acme&days=90"]}>
      <RecordsWithQuery />
    </MemoryRouter>
  );

  it.each([{ data_supplier: false }, {}])("无权限时首个请求即忽略旧链接的供应商，并清理地址 %j", async (permissions) => {
    grantPoolAccess(permissions);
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
    grantPoolAccess({ data_supplier: true });
    const { rerender } = render(records());
    await screen.findByText("供应商甲");
    expect(screen.getByPlaceholderText("供应商")).toHaveValue("Acme");
    expect(listRecentPurchases).toHaveBeenCalledWith(expect.objectContaining({ supplier: "Acme" }));

    grantPoolAccess({ data_supplier: false });
    rerender(records());
    await waitFor(() => expect(listRecentPurchases).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: "PN", supplier: undefined }),
    ));
    expect(screen.queryByPlaceholderText("供应商")).toBeNull();
    expect(screen.queryByText("供应商甲")).toBeNull();
  });
});

describe("采购明细保持打开跨上海零点", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  });
  afterEach(() => { vi.useRealTimers(); });

  async function mountBeforeMidnight(device: string, date: string) {
    vi.setSystemTime(new Date(`${date}T15:59:57Z`));
    breakpoint.mockReturnValue({ md: device === "桌面" });
    const { container } = routes("records");
    await act(async () => {});
    expect(screen.getByText("PN-4T")).toBeInTheDocument();
    expect(screen.getByText("共 1 条")).toBeInTheDocument();
    listRecentPurchases.mockClear();
    return device === "桌面" ? container.querySelector<HTMLButtonElement>(".ant-table-row-expand-icon")!
      : screen.getByRole("button", { name: "查看采购记录 PN-4T 详情" });
  }

  it.each([
    ["桌面", "自动换日"],
    ["手机", "自动换日"],
    ["桌面", "换日计时器延迟时首次展开"],
    ["手机", "换日计时器延迟时首次展开"],
  ])("%s%s，重新查询列表且不为移出窗口的采购行加载参考卡", async (device, scenario) => {
    // 7 月 2 日的记录在上海 8 月 1 日刚好移出近 30 天。
    const expand = await mountBeforeMidnight(device, "2026-07-31");
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    listRecentPurchases.mockImplementation(async () => {
      await pending;
      return { data: { total: 0, page: 1, page_size: 50, days: 30, items: [] } };
    });

    if (scenario === "自动换日") {
      await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
    } else {
      // 仅移动系统时钟，不执行计时器，模拟浏览器尚未派发换日回调。
      vi.setSystemTime(new Date("2026-07-31T16:00:01Z"));
      await act(async () => { fireEvent.click(expand); });
    }

    const expectExpiredRowHidden = () => {
      expect(screen.queryAllByText("PN-4T")).toHaveLength(0);
      expect(screen.queryByText("共 1 条")).toBeNull();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(screen.queryByTestId("pool-reference-42")).toBeNull();
      expect(fetchPoolReference).not.toHaveBeenCalled();
    };
    expect(listRecentPurchases).toHaveBeenCalledWith(expect.objectContaining({ days: 30 }));
    expectExpiredRowHidden();
    await act(async () => { finish(); });
    expectExpiredRowHidden();
  });

  it.each(["桌面", "手机"])("%s近 7 天换日计时器延迟时拦截旧池链接，重查后才能跳转新链接", async (device) => {
    vi.setSystemTime(new Date("2026-07-07T15:59:59Z"));
    breakpoint.mockReturnValue({ md: device === "桌面" });
    function PoolTarget() {
      const { pathname, search } = useLocation();
      return <output data-testid="pool-target">{pathname}{search}</output>;
    }
    render(<MemoryRouter initialEntries={["/purchases/records?days=7"]}>
      <Routes>
        <Route path="/purchases/records" element={<RecordsWithQuery />} />
        <Route path="/pool-analysis/:groupId" element={<PoolTarget />} />
      </Routes>
    </MemoryRouter>);
    await act(async () => {});
    const poolLink = { name: "查看互通池 4T 硬盘池" };
    const oldLink = screen.getByRole("link", poolLink);
    expect(oldLink).toHaveAttribute("href",
      "/pool-analysis/7?range=custom&from=2026-07-01&to=2026-07-07&pn=PN-4T&side=purchase");

    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    listRecentPurchases.mockClear().mockImplementationOnce(async () => {
      await pending;
      return { data: { total: 1, page: 1, page_size: 50, days: 7, items: [purchaseRow] } };
    });
    vi.setSystemTime(new Date("2026-07-07T16:00:01Z"));
    await act(async () => { fireEvent.click(oldLink); });
    expect(screen.getByTestId("records-query")).toHaveTextContent("days=7");
    expect(screen.queryByRole("link", poolLink)).toBeNull();
    expect(listRecentPurchases).toHaveBeenCalledWith(expect.objectContaining({ days: 7 }));

    await act(async () => { finish(); });
    const newLink = screen.getByRole("link", poolLink);
    const target = "/pool-analysis/7?range=custom&from=2026-07-02&to=2026-07-08&pn=PN-4T&side=purchase";
    expect(newLink).toHaveAttribute("href", target);
    await act(async () => { fireEvent.click(newLink); });
    expect(screen.getByTestId("pool-target")).toHaveTextContent(target);
    expect(listRecentPurchases).toHaveBeenCalledTimes(1);
    expect(fetchPoolReference).not.toHaveBeenCalled();
  });

  it.each(["桌面", "手机"])("%s自动换日后恢复仍在近 30 天内的已展开详情并重新加载参考卡", async (device) => {
    const expand = await mountBeforeMidnight(device, "2026-07-02");
    await act(async () => { fireEvent.click(expand); });
    expect(screen.getByTestId("pool-reference-42")).toBeInTheDocument();
    fetchPoolReference.mockClear();

    await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
    expect(listRecentPurchases).toHaveBeenCalledWith(expect.objectContaining({ days: 30 }));
    expect(fetchPoolReference).toHaveBeenCalledWith(42, expect.objectContaining({ range: "30d" }));
    expect(screen.getByTestId("pool-reference-42")).toHaveAttribute("data-range", "30d");
  });
});

describe("采购页池身份与同源参考卡", () => {
  it("桌面采购明细参考卡失败后收起不重试，重新展开时只重试当前行", async () => {
    listRecentPurchases.mockResolvedValueOnce({ data: { total: 2, page: 1, page_size: 50, days: 30,
      items: [purchaseRow, { ...purchaseRow, line_id: 10, part_id: 43, pn_std: "PN-8T" }],
    } });
    const { container } = routes("records");
    await screen.findByText("PN-4T");
    expect(fetchPoolReference).not.toHaveBeenCalled();
    const toggle = () => fireEvent.click(container.querySelector(".ant-table-row-expand-icon")!);
    fetchPoolReference.mockRejectedValueOnce(new Error("参考卡请求失败"));
    toggle();
    await screen.findByText("池价格参考加载失败，请稍后重试");
    expect(fetchPoolReference).toHaveBeenCalledTimes(1);
    toggle();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(fetchPoolReference).toHaveBeenCalledTimes(1);

    toggle();
    expect(await screen.findByTestId("pool-reference-42")).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(fetchPoolReference.mock.calls.map(([id]) => id)).toEqual([42, 42]);
    expect(listRecentPurchases).toHaveBeenCalledTimes(1);
  });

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
