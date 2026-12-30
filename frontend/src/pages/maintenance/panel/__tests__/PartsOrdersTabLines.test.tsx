import {
  mocks, lineRow, emptyProcurement, renderTab, orderLink, lastRegistered, chooseContract,
} from "./PartsOrdersTab.fixtures";
import { act, fireEvent, screen, waitFor, within } from "../../../../test/antdRender";
import { describe, expect, it, vi } from "vitest";

describe("合同筛选和备件明细分页", () => {
  it("合同筛选走服务端相等（不是单号包含匹配），并清空已选需求单", async () => {
    renderTab();
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    expect(mocks.getBoardProjectOrders).toHaveBeenCalledWith("p1", {
      page: 1, page_size: 10, contract_no: undefined,
    });
    expect(await screen.findByText("PN-2")).toBeInTheDocument();

    // 先点选一张需求单：PN 明细与采购段都按 raw id 向服务端收敛
    fireEvent.click(orderLink("WBDD-1")!);
    expect(await screen.findByText(/当前过滤：WBDD-1/)).toBeInTheDocument();
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 20, order_no: "WBDD-1", source_order_id: "RAW-WBDD-1", contract_no: undefined,
    }));
    await waitFor(() => expect(mocks.getProjectProcurement).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, source_order_id: "RAW-WBDD-1",
    }));
    await waitFor(() => expect(screen.queryByText("PN-2")).toBeNull());

    // 再选合同：三段一起换范围，选中的需求单被清空
    await chooseContract("XSDD-2");
    await waitFor(() => expect(mocks.getBoardProjectOrders).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, contract_no: "XSDD-2",
    }));
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 20, order_no: undefined, contract_no: "XSDD-2",
    }));
    await waitFor(() => expect(mocks.getProjectProcurement).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, source_order_id: undefined,
    }));
    expect(screen.queryByText(/当前过滤：/)).toBeNull();
    // 服务端按 XSDD 相等返回的 WBDD-2：单号里没有合同号，也必须原样展示（旧包含匹配会把它滤掉）
    await waitFor(() => expect(orderLink("WBDD-2")).toBeTruthy());
    await waitFor(() => expect(orderLink("WBDD-1")).not.toBeInTheDocument());
    // PN 明细同样只剩 XSDD-2 的行；上面的断言不再靠 PN 表里残留的 WBDD-1 文本撑着
    expect(await screen.findByText("PN-2")).toBeInTheDocument();
    expect(screen.queryByText("PN-1")).toBeNull();
    expect(screen.queryAllByText("WBDD-1")).toHaveLength(0);
  });

  it("采购段加载失败只影响自己：需求单与 PN 明细照常展示，且可重试", async () => {
    mocks.getProjectProcurement
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce(emptyProcurement);
    renderTab();
    expect(await screen.findByText("采购订单关联数据加载失败")).toBeInTheDocument();
    expect(orderLink("WBDD-1")).toBeTruthy();
    expect(screen.getByText("PN-1")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /重\s?试/ }));
    expect(await screen.findByText("尚未找到关联采购订单")).toBeInTheDocument();
  });

  it("PN 明细加载失败不清空需求单列表", async () => {
    mocks.listProjectPartsRows.mockRejectedValue({
      response: { data: { detail: "备件明细暂不可用" } },
    });
    renderTab();
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    expect(await screen.findByText("备件明细暂不可用")).toBeInTheDocument();
    expect(orderLink("WBDD-1")).toBeTruthy();
    expect(screen.queryByText("PN-1")).toBeNull();
  });

  it("PN 明细服务端分页：分页器按服务端 total 画页码，翻页带 page 参数", async () => {
    mocks.listProjectPartsRows.mockResolvedValue({
      sheet: "03_备件订单", total: 45, page: 1, page_size: 20,
      rows: [lineRow(1, "PN-1", "WBDD-1")],
    });
    renderTab();
    const linesTable = (await screen.findByText("PN-1")).closest<HTMLElement>(".ant-table-wrapper")!;
    expect(within(linesTable).getByTitle("3")).toBeInTheDocument();
    fireEvent.click(within(linesTable).getByTitle("2"));
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 2, page_size: 20, order_no: undefined, contract_no: undefined,
    }));
  });

  it("PN 明细停在第 2 页时，点选需求单或换合同都回到第 1 页", async () => {
    mocks.listProjectPartsRows.mockResolvedValue({
      sheet: "03_备件订单", total: 45, page: 1, page_size: 20,
      rows: [lineRow(1, "PN-1", "WBDD-1")],
    });
    renderTab();
    const linesTable = (await screen.findByText("PN-1")).closest<HTMLElement>(".ant-table-wrapper")!;
    fireEvent.click(within(linesTable).getByTitle("2"));
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 2, page_size: 20, order_no: undefined, contract_no: undefined,
    }));

    // 第 2 页 → 点选需求单 → 第 1 页
    fireEvent.click(orderLink("WBDD-1")!);
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 20, order_no: "WBDD-1", source_order_id: "RAW-WBDD-1", contract_no: undefined,
    }));

    fireEvent.click(within(linesTable).getByTitle("2"));
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 2, page_size: 20, order_no: "WBDD-1", source_order_id: "RAW-WBDD-1", contract_no: undefined,
    }));

    // 第 2 页 → 换合同 → 第 1 页（选中也清空）
    await chooseContract("XSDD-2");
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 20, order_no: undefined, contract_no: "XSDD-2",
    }));
  });

  it("落库后 PN 明细总数收缩、当前页越界时夹到最后一页重读，不停在空白页", async () => {
    const registerRefresh = vi.fn();
    mocks.listProjectPartsRows.mockResolvedValue({
      sheet: "03_备件订单", total: 45, page: 1, page_size: 20,
      rows: [lineRow(1, "PN-1", "WBDD-1")],
    });
    renderTab(["XSDD-1", "XSDD-2"], registerRefresh);
    const linesTable = (await screen.findByText("PN-1")).closest<HTMLElement>(".ant-table-wrapper")!;
    fireEvent.click(within(linesTable).getByTitle("3"));
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 3, page_size: 20, order_no: undefined, contract_no: undefined,
    }));

    // 回传把明细收缩到 3 行：第 3 页为空但 total>0，必须夹到第 1 页重读
    mocks.listProjectPartsRows.mockImplementation(
      (_id: string, params?: { page?: number }) => Promise.resolve(
        params?.page === 1
          ? { sheet: "03_备件订单", total: 3, page: 1, page_size: 20, rows: [lineRow(9, "PN-9", "WBDD-1")] }
          : { sheet: "03_备件订单", total: 3, page: params?.page ?? 1, page_size: 20, rows: [] },
      ),
    );
    await act(async () => {
      expect(await lastRegistered(registerRefresh)()).toBe(true);
    });
    expect(await screen.findByText("PN-9")).toBeInTheDocument();
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 20, order_no: undefined, contract_no: undefined,
    }));
    await waitFor(() => expect(
      within(linesTable).getByTitle("1").closest("li"),
    ).toHaveClass("ant-pagination-item-active"));
  });
});
