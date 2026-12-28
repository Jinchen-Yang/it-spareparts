import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "../../test/antdRender";
import GovernancePage from "../GovernancePage";
import ProfitPage from "../ProfitPage";
const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../../api", () => ({ default: api, api }));
beforeEach(() => {
  localStorage.setItem("role", "admin");
  vi.clearAllMocks();
  api.get.mockReturnValue(new Promise(() => {}));
  api.post.mockResolvedValue({ data: { brands: { brands: 0 }, specs: { spec_rows: 0 }, neg_margin: 0 } });
});
afterEach(() => { cleanup(); localStorage.clear(); });
it("数据治理发起的重算结束后，已打开的利润页重读成功才可导出", async () => {
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => { finish = resolve; });
  api.post.mockImplementationOnce(async () => {
    await pending;
    return { data: { neg_margin: 0 } };
  });
  const page = render(<MemoryRouter><GovernancePage /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", { name: "重算利润" }));
  fireEvent.click(await screen.findByRole("button", { name: /确\s*认/ }));
  await waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith("/profit/recompute"));
  let ready = false;
  api.get.mockImplementation(async (url) => url === "/profit"
    ? { data: { rows: [{ dimension: ready ? "重算结果" : "旧数据", revenue: 10, lines: 1 }] } }
    : new Promise(() => {}));
  await act(async () => { page.rerender(<MemoryRouter><ProfitPage /></MemoryRouter>); });
  try {
    expect(screen.getByRole("button", { name: "导出 CSV" })).toBeDisabled();
  } finally {
    ready = true;
    await act(async () => { finish(); });
  }
  await screen.findByText("重算结果");
  expect(screen.getByRole("button", { name: "导出 CSV" })).toBeEnabled();
});

it("利润重算中进入治理页，完成后重读摘要，迟到的旧摘要不能覆盖新行数", async () => {
  let finishPost!: () => void;
  let finishOld!: () => void;
  const calculation = new Promise<void>((resolve) => { finishPost = resolve; });
  const oldSummary = new Promise<void>((resolve) => { finishOld = resolve; });
  let completed = false;
  api.post.mockImplementationOnce(async () => {
    await calculation;
    completed = true;
    return { data: { sales_lines: 100, no_cost: 0, neg_margin: 0 } };
  });
  api.get.mockImplementation(async (url) => {
    if (url === "/profit") return { data: { rows: [] } };
    if (url !== "/governance/summary") return new Promise(() => {});
    if (completed) return { data: { sales_no_cost: 12, sales_neg_margin: 34 } };
    await oldSummary;
    return { data: { sales_no_cost: 91, sales_neg_margin: 92 } };
  });
  const page = render(<MemoryRouter><ProfitPage /></MemoryRouter>);
  fireEvent.click(screen.getByRole("button", { name: /重\s*算/ }));
  try {
    await waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith("/profit/recompute"));
    page.rerender(<MemoryRouter><GovernancePage /></MemoryRouter>);
    expect(screen.getByRole("button", { name: /重算利润/ })).toBeDisabled();
  } finally {
    await act(async () => { finishPost(); });
  }
  const expectFreshSummary = () => {
    expect(screen.getByText("无成本行").parentElement).toHaveTextContent("12");
    expect(screen.getByText("负毛利行").parentElement).toHaveTextContent("34");
  };
  await waitFor(expectFreshSummary);
  await act(async () => { finishOld(); });
  expectFreshSummary();
});

it.each([
  ["刷新主数据", "/governance/refresh?with_candidates=true"],
  ["自动分类", "/governance/classify-backfill"],
  ["重算利润", "/profit/recompute"],
])("%s 取消不发请求，确认一次调用原接口", async (label, endpoint) => {
  render(<MemoryRouter><GovernancePage /></MemoryRouter>);
  expect(screen.getByRole("heading", { level: 1, name: "数据治理" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: label }));
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: /取\s*消/ }));
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: label }));
  fireEvent.click(await screen.findByRole("button", { name: /确\s*认/ }));
  await waitFor(() => expect(api.post).toHaveBeenCalledExactlyOnceWith(endpoint));
});
