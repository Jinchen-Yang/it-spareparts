import { act, cleanup, fireEvent, render, screen, waitFor, within } from "../../../../test/antdRender";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ReturnSheetRow } from "../../../../api/maintenanceBossBoard";
import { SESSION_EXPIRED_MESSAGE } from "../../../../utils/session";
import ReturnSheetTab from "../ReturnSheetTab";
import type { PanelRefresh } from "../panelUtils";

const { read, download, save } = vi.hoisted(() => ({ read: vi.fn(), download: vi.fn(), save: vi.fn() }));
vi.mock("../../../../api/maintenanceBossBoard", () => ({
  getProjectReturnSheet: read, downloadProjectReturnSheet: download,
}));
vi.mock("../../../../api/maintenanceWorkbooks", () => ({ saveBlob: save }));

const line: ReturnSheetRow = {
  order_id: "order-1", order_no: "WBDD-A", duplicate_order_no: false, order_date: "2026-12-12",
  linked_sales_order_no: "XSDD-123", demand_type: "报修供货", warehouse: "成品仓", salesperson: "演示销售",
  business_type: "整体维保", part_id: 14, pn: "PN-A", description: "企业硬盘", matched_demand: true, can_review_order: false,
  demand_qty: "10.000", issued_qty: "6", returned_qty: "5", unused_qty: "2", replaced_qty: "3",
  required_qty: "5", pending_return_qty: "2", exempt_qty: "1", unclassified_qty: "0", pending_requirement_qty: "0",
  status: "partial", status_label: "部分返还", review_reason: null,
};

const response = (rows = [line], total = rows.length, page = 1) => ({
  data: { rows, total, counts: { all: 60, pending: 32, review: 2, complete: 5 }, page, page_size: 20 },
});
let refresh: PanelRefresh | null;
function show() {
  return render(<ReturnSheetTab projectId="p1" exportBase="XSDD-01-合成项目" owner="a"
    registerRefresh={(_, load) => { refresh = load; }} onReview={vi.fn()} />);
}
beforeEach(() => {
  localStorage.setItem("token", "a");
  read.mockResolvedValue(response());
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.resetAllMocks();
  localStorage.clear();
});

it("搜索与状态组合后翻页，下载覆盖相同筛选的所有行", async () => {
  show();
  await screen.findByText("PN-A");
  const input = screen.getByRole("searchbox", { name: "搜索维保单号、PN、描述或 XSDD" });
  fireEvent.change(input, { target: { value: " PN+1 " } });
  expect(screen.getByRole("button", { name: /下载 Excel/ })).toBeDisabled();
  read.mockResolvedValueOnce(response([{ ...line, pn: "PN+1A" }], 32));
  fireEvent.click(screen.getByRole("button", { name: /全部待返/ }));
  await screen.findByText("PN+1A");
  expect(read).toHaveBeenLastCalledWith("p1", { q: "PN+1", status: "pending", page: 1, page_size: 20 });
  read.mockResolvedValueOnce(response([{ ...line, pn: "PN+1B" }], 32, 2));
  fireEvent.click(screen.getByTitle("2"));
  await screen.findByText("PN+1B");
  expect(read).toHaveBeenLastCalledWith("p1", { q: "PN+1", status: "pending", page: 2, page_size: 20 });
  const file = new Blob(["download"]);
  download.mockResolvedValue(file);
  fireEvent.click(screen.getByRole("button", { name: /下载 Excel/ }));
  await waitFor(() => expect(save).toHaveBeenCalledWith(file, "XSDD-01-合成项目-领用退回表.xlsx"));
  expect(download).toHaveBeenCalledWith("p1", { q: "PN+1", status: "pending" });
  fireEvent.click(screen.getByRole("button", { name: /已返清/ }));
  await waitFor(() => expect(read).toHaveBeenLastCalledWith("p1", { q: "PN+1", status: "complete", page: 1, page_size: 20 }));
});

it("未匹配需求单与无需求 PN 原样列示，不把未知量当零，也不跳到其他单", async () => {
  const orphan = { ...line, order_id: null, order_no: null, matched_demand: false, demand_qty: null,
    pending_return_qty: null, status: "review" as const, status_label: "待核对", review_reason: "未关联实收" };
  read.mockResolvedValue(response([orphan, { ...orphan, order_id: "o2", order_no: "WBDD-A",
    pn: "PN-B", review_reason: "该单无此 PN" }]));
  show();
  const tr = within((await screen.findByText("PN-A")).closest("tr")!);
  expect(tr.getByText("未关联需求单")).toBeVisible();
  expect(tr.getAllByText("—").length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText("该单无此 PN")).toBeVisible();
  expect(screen.queryByRole("button", { name: "核对原单" })).toBeNull();
});

it("关联更正后父页读回，失败清除旧快照，允许重试并按新数量显示", async () => {
  show();
  await screen.findByText("PN-A");
  read.mockRejectedValueOnce({ response: { data: { detail: "无权查看" } } });
  await act(async () => { expect(await refresh!()).toBe(false); });
  expect(screen.getByText("无权查看")).toBeVisible();
  expect(screen.queryByText("PN-A")).toBeNull();
  expect(screen.getByRole("button", { name: /下载 Excel/ })).toBeDisabled();
  read.mockResolvedValue(response([{ ...line, pn: "PN-B", pending_return_qty: "1.2500" }]));
  fireEvent.click(screen.getByRole("button", { name: /重\s*试/ }));
  expect(await screen.findByText("PN-B")).toBeVisible();
  expect(screen.getByText("1.25")).toBeVisible();
});

it("后选的筛选结果优先，迟到的读取和旧下载均失效", async () => {
  let resolveDownload!: (value: Blob) => void;
  let resolveFirst!: (value: ReturnType<typeof response>) => void;
  download.mockReturnValueOnce(new Promise<Blob>(resolve => { resolveDownload = resolve; }));
  show();
  await screen.findByText("PN-A");
  fireEvent.click(screen.getByRole("button", { name: /下载 Excel/ }));
  read.mockReturnValueOnce(new Promise(resolve => { resolveFirst = resolve; }));
  fireEvent.click(screen.getByRole("button", { name: /全部待返/ }));
  read.mockResolvedValueOnce(response([{ ...line, pn: "PN-C" }]));
  fireEvent.click(screen.getByRole("button", { name: /已返清/ }));
  await screen.findByText("PN-C");
  await act(async () => {
    resolveFirst(response([{ ...line, pn: "PN-B" }]));
    resolveDownload(new Blob());
  });
  expect(screen.getByText("PN-C")).toBeVisible();
  expect(screen.queryByText("PN-B")).toBeNull();
  expect(save).not.toHaveBeenCalled();
});

it("切换账号后丢弃在途下载，清空旧表", async () => {
  let resolve!: (value: Blob) => void;
  download.mockReturnValue(new Promise<Blob>(done => { resolve = done; }));
  show();
  await screen.findByText("PN-A");
  fireEvent.click(screen.getByRole("button", { name: /下载 Excel/ }));
  localStorage.setItem("token", "b");
  await act(async () => { resolve(new Blob()); });
  expect(save).not.toHaveBeenCalled();
  expect(screen.getByText(SESSION_EXPIRED_MESSAGE)).toBeVisible();
  expect(screen.queryByText("PN-A")).toBeNull();
});

it("退回总量包含未分类实收，单列显示且不抵扣待返旧件", async () => {
  read.mockResolvedValue(response([{
    ...line, demand_qty: "14", issued_qty: "12", required_qty: "8", exempt_qty: "4",
    returned_qty: "6", unclassified_qty: "1", pending_return_qty: null,
    status: "review", status_label: "待核对", review_reason: "实收类型未分类",
  }]));
  show();
  const row = (await screen.findByText("PN-A")).closest("tr")!;
  expect(screen.getByText(/退回数量包含已返旧件、未使用退回和未分类实收.*待返旧件显示「—」/)).toBeVisible();
  for (const [column, value] of [["退回数量", "6"], ["未分类实收", "1"], ["待返旧件", "—"]]) {
    const index = screen.getByRole("columnheader", { name: column }).closest("th")!.cellIndex;
    expect(row.cells[index].textContent).toBe(value);
  }
});

it("单个 PN 需核对但整单无对应异常时显示原因，不能进入空抽屉", async () => {
  read.mockResolvedValue(response([{ ...line, status: "review", status_label: "待核对",
    can_review_order: false, review_reason: "已返旧件超过应返" }]));
  show();
  expect(await screen.findByText("已返旧件超过应返")).toBeVisible();
  expect(screen.queryByRole("button", { name: "核对原单" })).toBeNull();
});

it("手机一列内显示 PN、需求、领用、退回、待返和状态，附加明细可横滑", async () => {
  const match = window.matchMedia;
  vi.spyOn(window, "matchMedia").mockImplementation(query => ({
    ...match(query), matches: query.includes("max-width"),
  }));
  show();
  const cell = within((await screen.findByText("PN-A")).closest("td")!);
  for (const text of ["10", "6", "5", "2", "部分返还"]) expect(cell.getByText(text)).toBeVisible();
  expect(screen.getByText("企业硬盘")).toBeVisible();
});

it("更正使最后一页消失时，等有效页重新读完再报告刷新结果", async () => {
  read.mockResolvedValueOnce(response([line], 21))
    .mockResolvedValueOnce(response([{ ...line, pn: "PN-LAST" }], 21, 2));
  show();
  await screen.findByText("PN-A");
  fireEvent.click(screen.getByTitle("2"));
  await screen.findByText("PN-LAST");
  read.mockResolvedValueOnce(response([], 19, 2)).mockRejectedValueOnce(new Error("断网"));
  await act(async () => { expect(await refresh!()).toBe(false); });
  expect(screen.queryByText("PN-LAST")).toBeNull();
  expect(screen.getByRole("button", { name: /下载 Excel/ })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: /重\s*试/ }));
  await screen.findByText("PN-A");
  expect(read).toHaveBeenLastCalledWith("p1", { q: "", status: "all", page: 1, page_size: 20 });
});
