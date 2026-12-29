import {
  mocks, orderRow, renderTab, lastRegistered, chooseContract,
} from "./PartsOrdersTab.fixtures";
import { act, fireEvent, render, screen, waitFor, within } from "../../../../test/antdRender";
import { describe, expect, it, vi } from "vitest";
import PartsOrdersTab from "../PartsOrdersTab";

describe("需求单分页和稳定身份", () => {
  it("需求单只读取可见的 10 条，翻页保留服务端总数、原有次序及独立的明细范围", async () => {
    const many = Array.from({ length: 25 }, (_, i) =>
      orderRow(`WBDD-${String(25 - i).padStart(2, "0")}`, "XSDD-1"));
    mocks.getBoardProjectOrders.mockImplementation(
      (_id, { page, page_size }) => Promise.resolve({
        data: {
          rows: many.slice((page - 1) * page_size, page * page_size)
            .map(row => ({ ...row, duplicate_order_no: false })),
          total: 25, page, page_size,
        },
      }),
    );
    renderTab();
    const table = within((await screen.findByText("WBDD-25")).closest<HTMLElement>(".ant-table-wrapper")!);
    expect(mocks.getBoardProjectOrders.mock.calls).toEqual([["p1", { page: 1, page_size: 10 }]]);
    expect(table.getByText("共 25 张")).toBeInTheDocument();
    expect(table.queryByText("WBDD-15")).toBeNull();
    fireEvent.click(table.getByTitle("3"));
    await table.findByText("WBDD-05");
    expect(mocks.getBoardProjectOrders.mock.calls).toHaveLength(2);
    expect(mocks.getBoardProjectOrders).toHaveBeenLastCalledWith("p1", { page: 3, page_size: 10 });
    expect(table.queryByText("WBDD-25")).toBeNull();
    expect(mocks.listProjectPartsRows).toHaveBeenCalledTimes(1);
    expect(mocks.getProjectProcurement).toHaveBeenCalledTimes(1);
  });

  it("同号单分散在不同页时按稳定 ID 钻取，改派后才清除筛选", async () => {
    const registerRefresh = vi.fn();
    const one = { ...orderRow("WBDD-A", "XSDD-1"), duplicate_order_no: true };
    const two = { ...one, source_order_id: "OTHER" };
    let reassigned = false;
    mocks.getBoardProjectOrders.mockImplementation(
      (_id, { page, selected_source_order_id }) => Promise.resolve({
        data: {
          rows: [page === 1 ? one : two], total: 12, page, page_size: 10,
          ...(selected_source_order_id ? { selected_order: reassigned ? null : one } : {}),
        },
      }),
    );
    renderTab(["XSDD-1"], registerRefresh);
    const first = await screen.findByRole("button", { name: "WBDD-A（ID RAW-WBDD-A）" });
    fireEvent.click(first);
    fireEvent.click(within(first.closest<HTMLElement>(".ant-table-wrapper")!).getByTitle("2"));
    expect(await screen.findByRole("button", { name: "WBDD-A（ID OTHER）" })).toHaveAttribute("aria-pressed", "false");
    expect(mocks.getBoardProjectOrders).toHaveBeenLastCalledWith("p1", {
      page: 2, page_size: 10, selected_source_order_id: one.source_order_id,
    });
    expect(screen.getByText(/当前过滤：WBDD-A（ID RAW-WBDD-A）/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "导出完整筛选集 CSV" }));
    await waitFor(() => expect(mocks.exportProjectRows).toHaveBeenCalledWith(
      "p1", { source_order_id: one.source_order_id, order_no: one.order_no }, "csv",
    ));

    reassigned = true;
    await act(async () => { expect(await lastRegistered(registerRefresh)()).toBe(true); });
    expect(await screen.findByText(/已不在当前列表/)).toBeInTheDocument();
    expect(screen.queryByText(/当前过滤：/)).toBeNull();
    await waitFor(() => expect(mocks.getProjectProcurement).toHaveBeenLastCalledWith(
      "p1", { page: 1, page_size: 10, source_order_id: undefined },
    ));
  });

  it("关闭分页开关时兼容旧的分批拉全和本地翻页，首屏与后续页的同号单仍可区分", async () => {
    vi.stubEnv("VITE_MAINTENANCE_PAGED_ORDERS", "false");
    const first = orderRow("WBDD-SAME", "XSDD-1");
    const last = { ...first, source_order_id: "LAST" };
    const orders = [first, ...Array.from({ length: 199 }, (_, i) => orderRow(`N${i}`, "XSDD-1")), last];
    mocks.getBoardProjectOrders.mockImplementation(
      (_id, { page, page_size }) => Promise.resolve({
        data: { rows: orders.slice((page - 1) * page_size, page * page_size), total: 201, page, page_size },
      }),
    );
    renderTab();
    const item = await screen.findByText("WBDD-SAME（ID RAW-WBDD-SAME）");
    expect(mocks.getBoardProjectOrders.mock.calls).toEqual([
      ["p1", { page: 1, page_size: 200 }], ["p1", { page: 2, page_size: 200 }],
    ]);
    fireEvent.click(within(item.closest<HTMLElement>(".ant-table-wrapper")!).getByTitle("21"));
    expect(await screen.findByText("WBDD-SAME（ID LAST）")).toBeInTheDocument();
    expect(mocks.getBoardProjectOrders).toHaveBeenCalledTimes(2);
  });

  it("旧后端缺少跨页标记时显示稳定 ID，翻页保留选中，落库后复核已改派单", async () => {
    const registerRefresh = vi.fn();
    const orders = Array.from({ length: 12 }, (_, i) => orderRow(`D${i}`, "XSDD-1"));
    mocks.getBoardProjectOrders.mockImplementation(
      (_id, { page, page_size }) => Promise.resolve({
        data: { rows: orders.slice((page - 1) * page_size, page * page_size), total: orders.length, page, page_size },
      }),
    );
    renderTab([], registerRefresh);
    const first = await screen.findByRole("button", { name: "D0（ID RAW-D0）" });
    fireEvent.click(first);
    fireEvent.click(within(first.closest<HTMLElement>(".ant-table-wrapper")!).getByTitle("2"));
    await screen.findByText("D10（ID RAW-D10）");
    expect(screen.getByText(/当前过滤：D0（ID RAW-D0）/)).toBeInTheDocument();
    expect(mocks.getBoardProjectOrders).toHaveBeenCalledTimes(2);
    orders.shift();
    await act(async () => { expect(await lastRegistered(registerRefresh)()).toBe(true); });
    expect(await screen.findByText(/已不在当前列表/)).toBeInTheDocument();
    expect(screen.queryByText(/当前过滤：/)).toBeNull();
    expect(screen.getByText("D11（ID RAW-D11）")).toBeInTheDocument();
  });

  it("需求单末页在落库后消失时只补取一次最后有效页，清零后回到第一页", async () => {
    const registerRefresh = vi.fn();
    let total = 21;
    mocks.getBoardProjectOrders.mockImplementation((_id, { page, page_size }) => Promise.resolve({
      data: {
        rows: (page - 1) * 10 >= total ? [] : [
          { ...orderRow(`PAGE-${page}`, "XSDD-1"), duplicate_order_no: false },
        ],
        total, page, page_size,
      },
    }));
    renderTab([], registerRefresh);
    const table = within((await screen.findByText("PAGE-1")).closest<HTMLElement>(".ant-table-wrapper")!);
    fireEvent.click(table.getByTitle("3"));
    await table.findByText("PAGE-3");
    total = 15;
    await act(async () => { expect(await lastRegistered(registerRefresh)()).toBe(true); });
    expect(table.getByText("PAGE-2")).toBeInTheDocument();
    expect(table.getByTitle("2").closest("li")).toHaveClass("ant-pagination-item-active");
    expect(mocks.getBoardProjectOrders.mock.calls.map(([, params]) => params.page)).toEqual([1, 3, 3, 2]);
    total = 0;
    await act(async () => { expect(await lastRegistered(registerRefresh)()).toBe(true); });
    expect(table.queryByText("PAGE-2")).toBeNull();
    total = 11;
    await act(async () => { expect(await lastRegistered(registerRefresh)()).toBe(true); });
    expect(table.getByText("PAGE-1")).toBeInTheDocument();
  });

  it("快速切换需求单页时忽略旧响应，失败保留上页和总数，重试只加载目标页", async () => {
    const payload = (page: number) => ({
      data: {
        rows: [{ ...orderRow(`PAGE-${page}`, "XSDD-1"), duplicate_order_no: false }],
        total: 25, page, page_size: 10,
      },
    });
    let completeSecond!: () => void;
    const delayed = new Promise((resolve) => { completeSecond = () => resolve(payload(2)); });
    mocks.getBoardProjectOrders
      .mockResolvedValueOnce(payload(1))
      .mockReturnValueOnce(delayed)
      .mockRejectedValueOnce({ response: { data: { detail: "查询需求单失败" } } })
      .mockResolvedValueOnce(payload(3));
    renderTab();
    const table = within((await screen.findByText("PAGE-1")).closest<HTMLElement>(".ant-table-wrapper")!);
    fireEvent.click(table.getByTitle("2"));
    fireEvent.click(table.getByTitle("3"));
    await screen.findByText("查询需求单失败");
    await act(async () => { completeSecond(); });
    expect(table.getByText("PAGE-1")).toBeInTheDocument();
    expect(table.queryByText("PAGE-2")).toBeNull();
    expect(table.getByText("共 25 张")).toBeInTheDocument();
    expect(table.getByTitle("1").closest("li")).toHaveClass("ant-pagination-item-active");
    fireEvent.click(screen.getByRole("button", { name: "重试需求单" }));
    expect(await table.findByText("PAGE-3")).toBeInTheDocument();
    expect(mocks.getBoardProjectOrders.mock.calls.map(([, params]) => params.page)).toEqual([1, 2, 3, 3]);
    expect(screen.queryByText("查询需求单失败")).toBeNull();
    expect(mocks.listProjectPartsRows).toHaveBeenCalledTimes(1);
  });

  it("合同变化或访问被拒绝时清空原订单和总数，重试保持当前合同及页码", async () => {
    const payload = (no: string) => ({
      data: { rows: [{ ...orderRow(no, "XSDD-2"), duplicate_order_no: false }], total: 11, page: 1, page_size: 10 },
    });
    mocks.getBoardProjectOrders
      .mockResolvedValueOnce(payload("ALL-1"))
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce(payload("FILTERED-1"))
      .mockRejectedValueOnce({ response: { status: 403, data: { detail: "无权读取需求单" } } });
    renderTab();
    const table = within((await screen.findByText("ALL-1")).closest<HTMLElement>(".ant-table-wrapper")!);
    await chooseContract("XSDD-2");
    expect(await screen.findByText("需求单加载失败")).toBeInTheDocument();
    expect(table.queryByText("共 11 张")).toBeNull();
    expect(table.queryByText("ALL-1")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "重试需求单" }));
    await table.findByText("FILTERED-1");
    expect(mocks.getBoardProjectOrders).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, contract_no: "XSDD-2",
    });
    fireEvent.click(table.getByTitle("2"));
    await screen.findByText("无权读取需求单");
    expect(table.queryByText("FILTERED-1")).toBeNull();
    expect(table.queryByText("共 11 张")).toBeNull();
  });

  it("在第 2 页按单过滤后新建需求，立即触发的父页刷新也应读回第 1 页", async () => {
    localStorage.setItem("permissions", JSON.stringify({ action_maintenance_demand_manage: true }));
    const registerRefresh = vi.fn();
    mocks.getBoardProjectOrders.mockImplementation((_id, { page }) => Promise.resolve({
      data: {
        rows: [{ ...orderRow(`PAGE-${page}`, "XSDD-1"), duplicate_order_no: false }],
        total: 11, page, page_size: 10,
      },
    }));
    render(
      <PartsOrdersTab
        projectId="p1" exportBase="合成项目A" canUpload={false} contractNos={[]}
        onChanged={() => lastRegistered(registerRefresh)()} registerRefresh={registerRefresh}
      />,
    );
    const table = within((await screen.findByText("PAGE-1")).closest<HTMLElement>(".ant-table-wrapper")!);
    fireEvent.click(table.getByTitle("2"));
    fireEvent.click(await table.findByRole("button", { name: "PAGE-2" }));
    fireEvent.click(screen.getByRole("button", { name: /^新\s*增\s*需\s*求$/ }));
    fireEvent.click(await screen.findByText("桩创建成功"));
    expect(await table.findByText("PAGE-1")).toBeInTheDocument();
    expect(mocks.getBoardProjectOrders).toHaveBeenLastCalledWith("p1", { page: 1, page_size: 10 });
    expect(screen.queryByText(/当前过滤：/)).toBeNull();
  });

  it("需求单表分页受控：合同筛选收窄列表时回到第 1 页，而不是被 antd 夹到最后一页", async () => {
    const many = Array.from({ length: 25 }, (_, i) =>
      orderRow(`WBDD-${String(i + 1).padStart(2, "0")}`, "XSDD-1"));
    const narrowed = Array.from({ length: 12 }, (_, i) =>
      orderRow(`WBDD-B${String(i + 1).padStart(2, "0")}`, "XSDD-2"));
    mocks.getBoardProjectOrders.mockImplementation(
      (_id, { page, page_size, contract_no }) => {
        const source = contract_no === "XSDD-2" ? narrowed : many;
        return Promise.resolve({
          data: {
            rows: source.slice((page - 1) * page_size, page * page_size)
              .map(row => ({ ...row, duplicate_order_no: false })),
            total: source.length, page, page_size,
          },
        });
      },
    );
    renderTab();
    const ordersTable = (await screen.findByText("WBDD-01")).closest<HTMLElement>(".ant-table-wrapper")!;
    fireEvent.click(within(ordersTable).getByTitle("3"));
    expect(await within(ordersTable).findByText("WBDD-21")).toBeInTheDocument();

    await chooseContract("XSDD-2");
    // 12 张单只有 2 页：非受控分页会停在被夹住的第 2 页（WBDD-B11 起），受控后回第 1 页
    expect(await within(ordersTable).findByText("WBDD-B01")).toBeInTheDocument();
    expect(within(ordersTable).queryByText("WBDD-B11")).toBeNull();
    expect(within(ordersTable).getByTitle("1").closest("li"))
      .toHaveClass("ant-pagination-item-active");
  });
});
