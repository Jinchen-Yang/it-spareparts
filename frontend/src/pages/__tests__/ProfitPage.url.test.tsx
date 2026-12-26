import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Route, Routes } from "react-router-dom";
import { act, cleanup, fireEvent, screen, waitFor, within } from "../../test/antdRender";
import { renderUrlPage } from "../../test/urlStateRender";
import api from "../../api";
import ProfitPage from "../ProfitPage";

const adapter = api.defaults.adapter;
let requests: { url: string | undefined; params: Record<string, unknown> }[];
beforeEach(() => {
  localStorage.clear(); localStorage.setItem("role", "admin"); requests = [];
  api.defaults.adapter = async (config) => {
    requests.push({ url: config.url, params: config.params });
    return { status: 200, statusText: "OK", headers: {}, config,
      data: { rows: [{ dimension: "合成结果", revenue: 113, lines: 1 }] } };
  };
});
afterEach(() => { cleanup(); api.defaults.adapter = adapter; vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("恢复利润维度/异常/完整日期，导出同参，切换保留日期和无关键", async () => {
  const { router } = renderUrlPage(<ProfitPage />,
    "/profit?dimension=customer&only_anomaly=true&date_from=2026-02-01&date_to=2026-02-28&origin=review");
  await screen.findByText("合成结果");
  expect(requests[0]).toEqual({ url: "/profit", params: {
    dimension: "customer", only_anomaly: true, date_from: "2026-02-01", date_to: "2026-02-28",
  } });
  expect(screen.getByRole("radio", { name: "按客户" })).toBeChecked();
  expect(screen.getByRole("switch")).toBeChecked();
  expect(screen.getByDisplayValue("2026-02-01")).toBeInTheDocument();
  expect(screen.getByDisplayValue("2026-02-28")).toBeInTheDocument();
  const create = vi.fn(() => "blob:synthetic");
  vi.stubGlobal("URL", class extends URL { static createObjectURL = create; static revokeObjectURL = vi.fn(); });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  fireEvent.click(screen.getByRole("button", { name: "导出 CSV" }));
  await waitFor(() => expect(requests[1]).toEqual({ url: "/profit/export", params: requests[0].params }));
  await waitFor(() => expect(create).toHaveBeenCalled());
  fireEvent.click(screen.getByRole("radio", { name: "按销售员" }));
  fireEvent.click(screen.getByRole("switch"));
  await waitFor(() => expect(router.state.location.search).toBe("?date_from=2026-02-01&date_to=2026-02-28&origin=review"));
  expect(router.state.historyAction).toBe("REPLACE");
  fireEvent.click(screen.getByLabelText("close-circle"));
  await waitFor(() => expect(router.state.location.search).toBe("?origin=review"));
  await waitFor(() => expect(requests[requests.length - 1]?.params).toEqual({
    dimension: "salesperson", only_anomaly: false, date_from: undefined, date_to: undefined,
  }));
  await act(() => router.navigate(-1));
  expect(router.state.location.pathname).toBe("/before");
});

it("客户维度加载失败后清除型号行与合计，禁用导出，重新查询成功后恢复", async () => {
  renderUrlPage(<ProfitPage />, "/profit?dimension=part");
  await screen.findByText("合成结果");
  expect(screen.getByText("合计营收").parentElement).toHaveTextContent("¥113");
  const exportButton = () => screen.getByRole("button", { name: "导出 CSV" });
  expect(exportButton()).toBeEnabled();

  const success = api.defaults.adapter;
  api.defaults.adapter = async (config) => {
    requests.push({ url: config.url, params: config.params });
    throw new Error("客户查询失败");
  };
  fireEvent.click(screen.getByRole("radio", { name: "按客户" }));
  await screen.findByText("利润数据加载失败，请稍后重试或检查网络/权限");
  expect(requests[requests.length - 1]?.params.dimension).toBe("customer");
  expect(screen.getByText("利润 · 客户维度")).toBeInTheDocument();
  expect(screen.queryByText("合成结果")).not.toBeInTheDocument();
  expect(screen.queryAllByText("¥113")).toHaveLength(0);
  expect(exportButton()).toBeDisabled();

  api.defaults.adapter = success;
  fireEvent.click(screen.getByRole("radio", { name: "按型号" }));
  await screen.findByText("合成结果");
  expect(requests[requests.length - 1]?.params.dimension).toBe("part");
  expect(exportButton()).toBeEnabled();
});

it("在途的客户查询不能导出旧型号结果，迟到的响应也不能覆盖销售员结果", async () => {
  renderUrlPage(<ProfitPage />, "/profit?dimension=part");
  await screen.findByText("合成结果");
  let finishCustomer!: () => void;
  const pending = new Promise<void>((resolve) => { finishCustomer = resolve; });
  api.defaults.adapter = async (config) => {
    requests.push({ url: config.url, params: config.params });
    if (config.params.dimension === "customer") await pending;
    return { status: 200, statusText: "OK", headers: {}, config,
      data: { rows: [{ dimension: config.params.dimension, revenue: 20, lines: 1 }] } };
  };
  fireEvent.click(screen.getByRole("radio", { name: "按客户" }));
  await waitFor(() => expect(requests[1]?.params.dimension).toBe("customer"));
  expect(screen.getByRole("button", { name: "导出 CSV" })).toBeDisabled();
  expect(screen.queryByText("合成结果")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", { name: "按销售员" }));
  await screen.findByText("salesperson");
  await act(async () => { finishCustomer(); });
  expect(screen.queryByText("customer")).not.toBeInTheDocument();
  expect(screen.getByText("salesperson")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "导出 CSV" })).toBeEnabled();
});

function deferredResponse() {
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => { finish = resolve; });
  return { pending, finish };
}

const exportCsv = () => screen.getByRole("button", { name: "导出 CSV" });
const recompute = () => screen.getByRole("button", { name: /重\s*算/ });

it.each(["有数据", "空结果"])("利润查询失败显示页内告警，原条件重试返回%s", async (outcome) => {
  const retry = deferredResponse();
  api.defaults.adapter = async (config) => {
    requests.push({ url: config.url, params: config.params });
    if (requests.length === 1) throw new Error("查询失败");
    await retry.pending;
    const rows = outcome === "空结果" ? [] : [{ dimension: "重试结果", revenue: 222, lines: 1 }];
    return { status: 200, statusText: "OK", headers: {}, config, data: { rows } };
  };
  const { container } = renderUrlPage(<ProfitPage />,
    "/profit?dimension=customer&only_anomaly=true&date_from=2026-02-01&date_to=2026-02-28");
  const page = within(container);
  expect(await page.findByRole("alert")).toHaveTextContent("利润数据加载失败，请稍后重试或检查网络/权限");
  expect(page.queryByText(/暂无数据|No data/i)).toBeNull();
  expect(exportCsv()).toBeDisabled();

  fireEvent.click(page.getByRole("button", { name: /重\s*试/ }));
  await waitFor(() => expect(requests[1]).toEqual(requests[0]));
  expect(exportCsv()).toBeDisabled();
  expect(page.queryAllByText(/暂无数据|No data/i)).toHaveLength(0);
  await act(async () => { retry.finish(); });
  expect(page.queryByRole("alert")).toBeNull();
  expect(page.queryByRole("button", { name: /重\s*试/ })).toBeNull();
  if (outcome === "空结果") {
    expect(page.getByText(/暂无数据|No data/i, { selector: ".ant-empty-description" })).toBeVisible();
    expect(exportCsv()).toBeDisabled();
  } else {
    expect(page.getByText("重试结果")).toBeInTheDocument();
    expect(exportCsv()).toBeEnabled();
  }
});

it("CSV 请求失败时提示并恢复导出按钮，不触发下载", async () => {
  renderUrlPage(<ProfitPage />, "/profit?dimension=part");
  await screen.findByText("合成结果");
  const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const create = vi.fn(() => "blob:unexpected");
  vi.stubGlobal("URL", class extends URL { static createObjectURL = create; static revokeObjectURL = vi.fn(); });
  api.defaults.adapter = async (config) => {
    requests.push({ url: config.url, params: config.params });
    throw new Error("CSV 请求失败");
  };
  fireEvent.click(exportCsv());
  await screen.findByText("导出失败，请稍后重试");
  expect(requests[1]).toEqual({ url: "/profit/export", params: requests[0].params });
  expect(create).not.toHaveBeenCalled();
  expect(download).not.toHaveBeenCalled();
  expect(screen.getByText("合成结果")).toBeInTheDocument();
  expect(exportCsv()).toBeEnabled();
});

it("重算回执丢失后按当前条件重读，读到新结果前禁止导出", async () => {
  renderUrlPage(<ProfitPage />, "/profit?dimension=part");
  await screen.findByText("合成结果");
  const refresh = deferredResponse();
  api.defaults.adapter = async (config) => {
    requests.push({ url: config.url, params: config.params });
    if (config.method === "post") throw new Error("回执丢失");
    await refresh.pending;
    return { status: 200, statusText: "OK", headers: {}, config,
      data: { rows: [{ dimension: "重读结果", revenue: 222, lines: 1 }] } };
  };
  fireEvent.click(recompute());
  await screen.findByText(/重算失败/);
  expect(requests[1].url).toBe("/profit/recompute");
  await waitFor(() => expect(requests[2]).toEqual(requests[0]));
  expect(screen.queryByText("合成结果")).toBeNull();
  expect(exportCsv()).toBeDisabled();
  await act(async () => { refresh.finish(); });
  expect(screen.getByText("重读结果")).toBeInTheDocument();
  expect(exportCsv()).toBeEnabled();
});

it("手动重算中离页再返回，重算失败后重读成功仍要告知失败", async () => {
  const { router } = renderUrlPage(
    <Routes>
      <Route path="/profit" element={<ProfitPage />} />
      <Route path="/before" element={<div>其他页面</div>} />
    </Routes>,
    "/profit?dimension=part",
  );
  await screen.findByText("合成结果");
  const calculation = deferredResponse();
  let failed = false;
  api.defaults.adapter = async (config) => {
    requests.push({ url: config.url, params: config.params });
    if (config.method === "post") {
      await calculation.pending;
      failed = true;
      throw new Error("重算回执丢失");
    }
    return { status: 200, statusText: "OK", headers: {}, config,
      data: { rows: [{ dimension: failed ? "失败后重读" : "旧结果", revenue: 222, lines: 1 }] } };
  };
  fireEvent.click(recompute());
  try {
    await waitFor(() => expect(requests[1]?.url).toBe("/profit/recompute"));
    await act(() => router.navigate(-1));
    expect(screen.getByText("其他页面")).toBeInTheDocument();
    await act(() => router.navigate(1));
    expect(exportCsv()).toBeDisabled();
  } finally {
    await act(async () => { calculation.finish(); });
  }
  await screen.findByText("失败后重读");
  expect(await screen.findByText(/重算失败/)).toBeVisible();
  expect(screen.queryByText(/重算完成|重算成功/)).toBeNull();
  expect(exportCsv()).toBeEnabled();
});

function mockRecompute() {
  const calculation = deferredResponse();
  const previous = deferredResponse();
  const refresh = deferredResponse();
  const refreshedParams = vi.fn();
  let completed = false;
  api.defaults.adapter = async (config) => {
    requests.push({ url: config.url, params: config.params });
    if (config.url === "/profit/recompute") {
      await calculation.pending;
      completed = true;
      return { status: 200, statusText: "OK", headers: {}, config,
        data: { sales_lines: 2, no_cost: 0, neg_margin: 0 } };
    }
    // 以查询发起时的快照返回数据，迟到的旧查询不会因重算已结束而变成新结果。
    const fresh = completed;
    if (fresh) refreshedParams(config.params);
    await (fresh ? refresh : previous).pending;
    return { status: 200, statusText: "OK", headers: {}, config,
      data: { rows: [{ dimension: `${fresh ? "新" : "旧"}-${config.params.dimension}`,
        revenue: fresh ? 222 : 111, lines: 1 }] } };
  };
  return { calculation, previous, refresh, refreshedParams };
}

it("重算期间切换维度，重算完成后按当前维度刷新", async () => {
  renderUrlPage(<ProfitPage />, "/profit?dimension=part");
  await screen.findByText("合成结果");
  const { calculation, previous, refresh, refreshedParams } = mockRecompute();
  expect(exportCsv()).toBeEnabled();
  fireEvent.click(recompute());
  await waitFor(() => expect(requests[1]?.url).toBe("/profit/recompute"));
  expect(exportCsv()).toBeDisabled();
  fireEvent.click(recompute());
  fireEvent.click(screen.getByRole("radio", { name: "按客户" }));
  await act(async () => { previous.finish(); });
  expect(requests.filter(({ url }) => url === "/profit/recompute")).toHaveLength(1);
  expect(exportCsv()).toBeDisabled();
  await act(async () => { calculation.finish(); });
  await waitFor(() => expect(refreshedParams).toHaveBeenCalledWith(expect.objectContaining({ dimension: "customer" })));
  expect(exportCsv()).toBeDisabled();
  await act(async () => { refresh.finish(); });
  await screen.findByText("新-customer");
  expect(screen.getByText("利润 · 客户维度")).toBeInTheDocument();
  expect(screen.queryByText("新-part")).not.toBeInTheDocument();
  expect(exportCsv()).toBeEnabled();
});

it.each(["重算完成前", "刷新等待中", "刷新完成后"])(
  "重算中离页再返回，旧查询在%s返回时，仅最新条件的新结果能恢复导出",
  async (timing) => {
    const { router } = renderUrlPage(
      <Routes>
        <Route path="/profit" element={<ProfitPage />} />
        <Route path="/before" element={<div>其他页面</div>} />
      </Routes>,
      "/profit?dimension=part",
    );
    await screen.findByText("合成结果");
    const { calculation, previous, refresh, refreshedParams } = mockRecompute();
    // 先发出一个确实在途的旧 GET，重算期间页面可能主动暂停查询。
    fireEvent.click(screen.getByRole("radio", { name: "按客户" }));
    await waitFor(() => expect(requests[1]?.params.dimension).toBe("customer"));
    const originalButton = recompute();
    fireEvent.click(originalButton);
    await waitFor(() => expect(requests[2]?.url).toBe("/profit/recompute"));
    await act(() => router.navigate(-1));
    expect(screen.getByText("其他页面")).toBeInTheDocument();
    expect(originalButton).not.toBeInTheDocument();
    await act(() => router.navigate(
      "/profit?dimension=customer&only_anomaly=true&date_from=2026-02-01&date_to=2026-02-28",
    ));
    expect(screen.getByText("利润 · 客户维度")).toBeInTheDocument();
    if (timing === "重算完成前") await act(async () => { previous.finish(); });
    expect(exportCsv()).toBeDisabled();
    await act(async () => { fireEvent.click(recompute()); });
    expect(requests.filter(({ url }) => url === "/profit/recompute")).toHaveLength(1);

    await act(async () => { calculation.finish(); });
    await waitFor(() => expect(refreshedParams).toHaveBeenCalledWith({
      dimension: "customer", only_anomaly: true, date_from: "2026-02-01", date_to: "2026-02-28",
    }));
    if (timing === "刷新等待中") await act(async () => { previous.finish(); });
    expect(screen.queryByText("旧-customer")).not.toBeInTheDocument();
    expect(screen.queryAllByText("¥111")).toHaveLength(0);
    expect(exportCsv()).toBeDisabled();

    await act(async () => { refresh.finish(); });
    await screen.findByText("新-customer");
    if (timing === "刷新完成后") await act(async () => { previous.finish(); });
    expect(screen.getByText("新-customer")).toBeInTheDocument();
    expect(screen.queryByText("旧-customer")).not.toBeInTheDocument();
    expect(screen.getByText("合计营收").parentElement).toHaveTextContent("¥222");
    expect(exportCsv()).toBeEnabled();
  },
);

it.each([
  "date_from=2026-02-31&date_to=2026-03-01",
  "date_from=2026-03-02&date_to=2026-03-01",
  "date_from=2026-03-01",
  "date_to=2026-03-01",
  "date_from=2026/03/01&date_to=nope",
])("无效或不完整范围整体回退不限日期：%s", async (query) => {
  renderUrlPage(<ProfitPage />, `/profit?dimension=unknown&only_anomaly=maybe&${query}`);
  await screen.findByText("合成结果");
  expect(requests[0].params).toEqual({ dimension: "salesperson", only_anomaly: false,
    date_from: undefined, date_to: undefined });
  expect(screen.getAllByRole("textbox").map((input) => (input as HTMLInputElement).value)).toEqual(["", ""]);
});

it("受限销售 URL 不能打开隐藏维度或财务异常筛选", async () => {
  localStorage.setItem("role", "sales");
  localStorage.setItem("permissions", JSON.stringify({ data_purchase_cost: false, data_profit: false }));
  renderUrlPage(<ProfitPage />, "/profit?dimension=customer&only_anomaly=true");
  await screen.findByText("合成结果");
  expect(requests[0].params).toEqual({ dimension: "part", only_anomaly: false,
    date_from: undefined, date_to: undefined });
  expect(screen.queryByRole("radio", { name: "按客户" })).toBeNull();
  expect(screen.queryByRole("switch")).toBeNull();
});

it("受限销售 URL 带 dimension=salesperson 时回退按型号，且不显示销售员选项", async () => {
  localStorage.setItem("role", "sales");
  localStorage.setItem("permissions", JSON.stringify({ own_customers_only: true }));
  renderUrlPage(<ProfitPage />, "/profit?dimension=salesperson");
  await screen.findByText("合成结果");
  expect(requests[0].params).toEqual({ dimension: "part", only_anomaly: false,
    date_from: undefined, date_to: undefined });
  expect(screen.getByRole("radio", { name: "按型号" })).toBeChecked();
  expect(screen.queryByRole("radio", { name: "按销售员" })).toBeNull();
});

it("同页导航和后退同步日期控件与请求", async () => {
  const { router } = renderUrlPage(<ProfitPage />, "/profit?dimension=part&date_from=2024-02-29&date_to=2024-02-29");
  await screen.findByText("合成结果");
  await act(() => router.navigate("/profit?dimension=customer"));
  await waitFor(() => expect(requests[requests.length - 1]?.params.dimension).toBe("customer"));
  expect(screen.getAllByRole("textbox").map((input) => (input as HTMLInputElement).value)).toEqual(["", ""]);
  await act(() => router.navigate(-1));
  await waitFor(() => expect(requests[requests.length - 1]?.params).toEqual({ dimension: "part", only_anomaly: false,
    date_from: "2024-02-29", date_to: "2024-02-29" }));
  expect(screen.getAllByDisplayValue("2024-02-29")).toHaveLength(2);
});
