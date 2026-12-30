import {
  mocks, orderRow, ordersPayload, renderTab, orderLink, lastRegistered, chooseContract,
} from "./PartsOrdersTab.fixtures";
import { act, fireEvent, render, screen, waitFor } from "../../../../test/antdRender";
import { describe, expect, it, vi } from "vitest";
import PartsOrdersTab from "../PartsOrdersTab";

describe("登记后的统一读回", () => {
  it("未开放采购关联的账号只刷新需求单和明细，登记领用或返还后不会误报失败", async () => {
    localStorage.setItem("beta_features", JSON.stringify({ maintenance: false }));
    mocks.getProjectProcurement.mockRejectedValue(new Error("403"));
    const registerRefresh = vi.fn();
    renderTab(["XSDD-1"], registerRefresh);
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    await act(async () => {
      expect(await lastRegistered(registerRefresh)()).toBe(true);
    });
    expect(mocks.getBoardProjectOrders).toHaveBeenCalledTimes(2);
    expect(mocks.getProjectProcurement).not.toHaveBeenCalled();
  });

  it("落库后的读回屏障把采购段一起算进去：三段都重读，采购段失败则屏障为 false", async () => {
    const registerRefresh = vi.fn();
    renderTab(["XSDD-1", "XSDD-2"], registerRefresh);
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    await waitFor(() => expect(mocks.getProjectProcurement).toHaveBeenCalledTimes(1));
    const before = {
      orders: mocks.getBoardProjectOrders.mock.calls.length,
      lines: mocks.listProjectPartsRows.mock.calls.length,
      procurement: mocks.getProjectProcurement.mock.calls.length,
    };

    // 03 回传（will_reassign_orders）/ 概览挂靠后父页调用本 tab 的读回：采购链的唯一输入
    // （需求单归属）变了，采购段必须跟着重读，否则「已覆盖并刷新」对它是假的
    await act(async () => {
      expect(await lastRegistered(registerRefresh)()).toBe(true);
    });
    expect(mocks.getBoardProjectOrders).toHaveBeenCalledTimes(before.orders + 1);
    expect(mocks.listProjectPartsRows).toHaveBeenCalledTimes(before.lines + 1);
    expect(mocks.getProjectProcurement).toHaveBeenCalledTimes(before.procurement + 1);

    mocks.getProjectProcurement.mockRejectedValueOnce(new Error("boom"));
    await act(async () => {
      expect(await lastRegistered(registerRefresh)()).toBe(false);
    });
    expect(await screen.findByText("采购订单关联数据加载失败")).toBeInTheDocument();
  });

  it("读回后选中的需求单已不在列表：清范围并提示，两段按新范围重读，屏障仍为 true", async () => {
    const registerRefresh = vi.fn();
    renderTab(["XSDD-1", "XSDD-2"], registerRefresh);
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    fireEvent.click(orderLink("WBDD-1")!);
    await waitFor(() => expect(mocks.getProjectProcurement).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, source_order_id: "RAW-WBDD-1",
    }));

    // 03 回传把 WBDD-1 改派走了：读回只剩 WBDD-2
    mocks.getBoardProjectOrders.mockResolvedValue(ordersPayload([orderRow("WBDD-2", "XSDD-2")]));
    await act(async () => {
      expect(await lastRegistered(registerRefresh)()).toBe(true);
    });
    expect(await screen.findByText(/需求单 WBDD-1 已不在当前列表/)).toBeInTheDocument();
    expect(screen.queryByText(/当前过滤：/)).toBeNull();
    await waitFor(() => expect(mocks.getProjectProcurement).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, source_order_id: undefined,
    }));
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 20, order_no: undefined, contract_no: undefined,
    }));
  });

  it("需求单重载失败时选中不漂移：PN 明细与采购段仍按原选中单过滤", async () => {
    const registerRefresh = vi.fn();
    renderTab(["XSDD-1", "XSDD-2"], registerRefresh);
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    fireEvent.click(orderLink("WBDD-1")!);
    await waitFor(() => expect(mocks.getProjectProcurement).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, source_order_id: "RAW-WBDD-1",
    }));

    mocks.getBoardProjectOrders.mockRejectedValueOnce({
      response: { data: { detail: "需求单暂不可用" } },
    });
    await act(async () => {
      expect(await lastRegistered(registerRefresh)()).toBe(false);
    });
    expect(await screen.findByText("需求单暂不可用")).toBeInTheDocument();
    expect(orderLink("WBDD-1")).not.toBeInTheDocument();   // 需求单列表已清空
    // 但选中的范围是点击时拍的快照，不随列表消失而漂移成「全部」
    expect(screen.getByText(/当前过滤：WBDD-1/)).toBeInTheDocument();
    expect(mocks.getProjectProcurement).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, source_order_id: "RAW-WBDD-1",
    });
    expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 20, order_no: "WBDD-1", source_order_id: "RAW-WBDD-1", contract_no: undefined,
    });
  });
});

describe("新增需求入口（v1.36 Phase E）", () => {
  it("无 action_maintenance_demand_manage 权限时不渲染「新增需求」按钮", async () => {
    renderTab();
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    expect(screen.queryByRole("button", { name: /新\s*增\s*需\s*求/ })).toBeNull();
  });

  it("有权限时批量入口打开组件，部分成功回读走 onChanged", async () => {
    localStorage.setItem("permissions", JSON.stringify({ action_maintenance_demand_manage: true }));
    const onChanged = vi.fn().mockResolvedValue(true);
    render(
      <PartsOrdersTab
        projectId="p1"
        exportBase="合成项目A"
        canUpload={false}
        contractNos={[]}
        onChanged={onChanged}
        registerRefresh={vi.fn()}
      />,
    );
    fireEvent.click(await screen.findByRole("button", { name: "批量新增需求" }));
    fireEvent.click(screen.getByText("桩批量保存"));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
  });

  it("有权限时入口打开对话框；创建成功后走 onChanged（父级 refreshProject 机制）", async () => {
    localStorage.setItem("permissions", JSON.stringify({ action_maintenance_demand_manage: true }));
    const onChanged = vi.fn().mockResolvedValue(true);
    render(
      <PartsOrdersTab
        projectId="p1"
        exportBase="合成项目A"
        canUpload={false}
        contractNos={["XSDD-1"]}
        onChanged={onChanged}
        registerRefresh={vi.fn()}
      />,
    );
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: /^新\s*增\s*需\s*求$/ }));
    await screen.findByText("桩创建成功");
    fireEvent.click(screen.getByText("桩创建成功"));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
  });

  it("创建成功时若当前有合同筛选：先清筛选再回读，让独立新单不被过滤挡住", async () => {
    localStorage.setItem("permissions", JSON.stringify({ action_maintenance_demand_manage: true }));
    const onChanged = vi.fn().mockResolvedValue(true);
    render(
      <PartsOrdersTab
        projectId="p1"
        exportBase="合成项目A"
        canUpload={false}
        contractNos={["XSDD-1", "XSDD-2"]}
        onChanged={onChanged}
        registerRefresh={vi.fn()}
      />,
    );
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    await chooseContract("XSDD-2");
    await waitFor(() => expect(mocks.getBoardProjectOrders).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, contract_no: "XSDD-2",
    }));
    fireEvent.click(screen.getByRole("button", { name: /^新\s*增\s*需\s*求$/ }));
    fireEvent.click(await screen.findByText("桩创建成功"));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    // 清掉合同筛选后回读：需求单段按「全部合同」重新拉
    await waitFor(() => expect(mocks.getBoardProjectOrders).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, contract_no: undefined,
    }));
    // 对话框已随成功关闭
    await waitFor(() => expect(screen.queryByText("桩创建成功")).toBeNull());
  });

  it("切项目关闭未完成的新增对话框", async () => {
    localStorage.setItem("permissions", JSON.stringify({ action_maintenance_demand_manage: true }));
    const { rerender } = render(
      <PartsOrdersTab
        projectId="p1"
        exportBase="合成项目A"
        canUpload={false}
        contractNos={[]}
        onChanged={vi.fn().mockResolvedValue(true)}
        registerRefresh={vi.fn()}
      />,
    );
    await waitFor(() => expect(orderLink("WBDD-1")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: /^新\s*增\s*需\s*求$/ }));
    await screen.findByText("桩创建成功");
    // 路由切到项目 p2：对话框必须关闭（旧项目的表单不能带进新项目）
    mocks.getBoardProjectOrders.mockResolvedValue(ordersPayload([orderRow("WBDD-9", "XSDD-1")]));
    rerender(
      <PartsOrdersTab
        projectId="p2"
        exportBase="合成项目B"
        canUpload={false}
        contractNos={[]}
        onChanged={vi.fn().mockResolvedValue(true)}
        registerRefresh={vi.fn()}
      />,
    );
    await waitFor(() => expect(screen.queryByText("桩创建成功")).toBeNull());
  });
});
