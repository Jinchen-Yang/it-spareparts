import {
  mocks, stat, orderRow, ordersPayload, renderTab, orderLink, lastRegistered, chooseContract,
} from "./PartsOrdersTab.fixtures";
import { act, fireEvent, render, screen, waitFor, within } from "../../../../test/antdRender";
import { describe, expect, it, vi } from "vitest";
import type { BoardOrderRow } from "../../../../api/maintenanceBossBoard";
import PartsOrdersTab from "../PartsOrdersTab";

describe("备件与需求单 tab（#259 三处修正）", () => {
  it.each([
    ["选定合同", "XSDD-2"], ["未选合同", undefined],
  ] as const)("03 预检失权后重试，%s时明确展示并恢复原范围的明细和核对导出", async (_, contract) => {
    mocks.validateProjectMaster.mockRejectedValueOnce({ response: { status: 403 } });
    const { container } = render(
      <PartsOrdersTab projectId="p1" exportBase="合成项目A" canUpload contractNos={["XSDD-1", "XSDD-2"]}
        onChanged={vi.fn()} registerRefresh={vi.fn()} />,
    );
    await screen.findByText("PN-1");
    if (contract) {
      await chooseContract(contract);
      await waitFor(() => expect(screen.queryByText("PN-1")).toBeNull());
    }
    fireEvent.click(await screen.findByRole("button", { name: "WBDD-2" }));
    await screen.findByText("需求单 WBDD-2 尚未找到关联采购订单");
    fireEvent.change(container.querySelector('input[type="file"]')!, {
      target: { files: [new File(["synthetic"], "03_备件明细.xlsx")] },
    });
    const retry = await screen.findByRole("button", { name: "重试需求单" });
    mocks.listProjectPartsRows.mockClear();
    fireEvent.click(retry);
    await screen.findByRole("button", { name: "WBDD-2" });
    expect(mocks.getBoardProjectOrders).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 10, contract_no: contract,
    });
    expect(mocks.listProjectPartsRows).not.toHaveBeenCalled();
    expect(screen.queryByText(/导出完整筛选集/)).toBeNull();
    if (contract) {
      expect(screen.getByText(/合同 XSDD-2.*备件明细和核对导出/)).toBeInTheDocument();
      expect(screen.getByText("未选择需求单时，采购订单按项目显示。")).toBeInTheDocument();
      expect(screen.queryByText(/已清除原筛选/)).toBeNull();
      expect(screen.queryByRole("button", { name: "查看全部明细" })).toBeNull();
    }
    fireEvent.click(screen.getByRole("button", { name: contract ? "查看该合同全部明细" : "查看全部明细" }));
    await screen.findByText("PN-2");
    const query = contract ? { contract_no: contract } : {};
    expect(mocks.listProjectPartsRows).toHaveBeenCalledWith("p1", { page: 1, page_size: 20, ...query });
    expect(Boolean(screen.queryByText("PN-1"))).toBe(!contract);
    fireEvent.click(screen.getByRole("button", { name: "导出完整筛选集 CSV" }));
    await waitFor(() => expect(mocks.exportProjectRows).toHaveBeenCalledWith("p1", query, "csv"));
  });

  it.each([
    ["预检", 403], ["确认回传", 404], ["预检", 422], ["确认回传", 409],
  ] as const)("03 工作簿%s返回 %d 时区分项目失权和业务错误", async (stage, status) => {
    const denied = status === 403 || status === 404;
    const detail = denied ? "项目访问已失效" : "原表行校验未通过";
    const error = { response: { status, data: { detail } } };
    if (stage === "预检") mocks.validateProjectMaster.mockRejectedValueOnce(error);
    else {
      mocks.validateProjectMaster.mockResolvedValueOnce({ changes: [{}] });
      mocks.applyProjectMaster.mockRejectedValueOnce(error);
    }
    const onChanged = vi.fn();
    const { container } = render(
      <PartsOrdersTab projectId="p1" exportBase="合成项目A" canUpload contractNos={[]}
        onChanged={onChanged} registerRefresh={vi.fn()} />,
    );
    fireEvent.click(await screen.findByRole("button", { name: "WBDD-1" }));
    await screen.findByText("需求单 WBDD-1 尚未找到关联采购订单");
    expect(screen.getByText("PN-1")).toBeInTheDocument();
    const file = new File(["synthetic"], "03_备件明细.xlsx");
    fireEvent.change(container.querySelector('input[type="file"]')!, { target: { files: [file] } });
    if (stage === "确认回传") {
      fireEvent.click(await screen.findByRole("button", { name: "确认回传" }));
    }
    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(mocks.validateProjectMaster).toHaveBeenCalledWith("p1", file);
    expect(mocks.applyProjectMaster).toHaveBeenCalledTimes(stage === "确认回传" ? 1 : 0);
    expect(onChanged).not.toHaveBeenCalled();
    if (denied) {
      expect(orderLink("WBDD-1")).toBeNull();
      expect(screen.queryByText(/当前过滤：/)).toBeNull();
      expect(screen.queryByText("PN-1")).toBeNull();
      expect(screen.queryByText("采购订单与维保需求")).toBeNull();
      expect(screen.queryByText(/导出完整筛选集/)).toBeNull();
      expect(container.querySelector('input[type="file"]')).toBeNull();
      expect(screen.getByRole("button", { name: "重试需求单" })).toBeEnabled();
    } else {
      expect(orderLink("WBDD-1")).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByText("PN-1")).toBeInTheDocument();
      expect(screen.getByText("采购订单与维保需求")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "导出完整筛选集 CSV" })).toBeEnabled();
      if (status === 409) expect(screen.getByText("重试原文件")).toBeInTheDocument();
    }
    for (const fn of [mocks.listProjectPartsRows, mocks.getProjectProcurement]) {
      expect(fn).toHaveBeenLastCalledWith("p1", expect.objectContaining({ source_order_id: "RAW-WBDD-1" }));
    }
  });

  it.each([
    ["orders", 403], ["lines", 404], ["procurement", 403], ["export", 404],
  ] as const)("%s 返回 %d 后停止三段查询，不能把按单筛选静默扩大为全部", async (source, status) => {
    const registerRefresh = vi.fn();
    renderTab([], registerRefresh);
    fireEvent.click(await screen.findByRole("button", { name: "WBDD-1" }));
    await waitFor(() => expect(screen.queryByText("PN-2")).toBeNull());
    const download = screen.getByRole("button", { name: "导出完整筛选集 CSV" });
    await waitFor(() => expect(download).toBeEnabled());
    const error = { response: { status, data: { detail: "项目访问失效" } } };
    let finish!: () => void;
    if (source === "export") {
      mocks.exportProjectRows.mockRejectedValueOnce(error);
      await act(async () => { fireEvent.click(download); });
    } else {
      mocks.exportProjectRows.mockReturnValueOnce(new Promise((resolve) => { finish = () => resolve(new Blob()); }));
      fireEvent.click(download);
      const endpoint = { orders: mocks.getBoardProjectOrders, lines: mocks.listProjectPartsRows, procurement: mocks.getProjectProcurement };
      endpoint[source].mockRejectedValueOnce(error);
      await act(async () => { expect(await lastRegistered(registerRefresh)()).toBe(false); });
      await act(async () => finish());
    }
    expect(screen.queryByText(/当前过滤：/)).toBeNull();
    expect(screen.queryByText("PN-1")).toBeNull();
    expect(screen.queryByText("尚未找到关联采购订单")).toBeNull();
    expect(screen.queryByText(/导出完整筛选集/)).toBeNull();
    expect(screen.queryByText(/下载备件成本/, { selector: "button span" })).toBeNull();
    expect(mocks.saveBlob).not.toHaveBeenCalled();
    for (const fn of [mocks.listProjectPartsRows, mocks.getProjectProcurement]) {
      expect(fn).toHaveBeenLastCalledWith("p1", expect.objectContaining({ source_order_id: "RAW-WBDD-1" }));
      fn.mockClear();
    }
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "重试需求单" })); });
    expect(mocks.listProjectPartsRows).not.toHaveBeenCalled();
    expect(mocks.getProjectProcurement).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: "WBDD-2" }));
    expect(await screen.findByText("PN-2")).toBeInTheDocument();
    expect(mocks.getProjectProcurement).toHaveBeenCalledWith("p1", expect.objectContaining({ source_order_id: "RAW-WBDD-2" }));
  });

  it("权限失效后迟到的成功响应不能恢复列表或明细", async () => {
    const registerRefresh = vi.fn();
    renderTab([], registerRefresh);
    fireEvent.click(await screen.findByRole("button", { name: "WBDD-1" }));
    await waitFor(() => expect(screen.queryByText("PN-2")).toBeNull());
    let resolve!: () => void;
    mocks.getBoardProjectOrders.mockReturnValueOnce(new Promise((done) => {
      resolve = () => done(ordersPayload([orderRow("LATE", "XSDD-1")]));
    }));
    mocks.listProjectPartsRows.mockRejectedValueOnce({ response: { status: 403 } });
    let refresh!: Promise<boolean>;
    await act(async () => { refresh = lastRegistered(registerRefresh)(); });
    await act(async () => { resolve(); expect(await refresh).toBe(false); });
    expect(screen.queryByText("LATE")).toBeNull();
    expect(screen.queryByText("PN-1")).toBeNull();
  });

  it("兼容缺少页码的旧返回，显式返回其他页码时保留上页并可重试", async () => {
    const data = {
      rows: [{ ...orderRow("PAGE-A", "XSDD-1"), duplicate_order_no: false }],
      total: 11,
    };
    mocks.getBoardProjectOrders.mockResolvedValueOnce({ data })
      .mockResolvedValueOnce({ data: { ...data, page: 1, rows: [orderRow("WRONG", "XSDD-1")] } })
      .mockResolvedValueOnce({ data: { ...data, page: 2, rows: [orderRow("PAGE-B", "XSDD-1")] } });
    renderTab();
    const table = within((await screen.findByText("PAGE-A")).closest<HTMLElement>(".ant-table-wrapper")!);
    fireEvent.click(table.getByTitle("2"));
    const retry = await screen.findByRole("button", { name: "重试需求单" });
    expect(table.getByText("PAGE-A")).toBeInTheDocument();
    expect(table.queryByText(/WRONG/)).toBeNull();
    fireEvent.click(retry);
    expect(await table.findByText(/PAGE-B/)).toBeInTheDocument();
    expect(mocks.getBoardProjectOrders.mock.calls.map(([, params]) => params.page)).toEqual([1, 2, 2]);
  });
  it("同号需求单按稳定 ID 区分，切换后明细和导出只查询点选的单据", async () => {
    const first = orderRow("WBDD-1", "XSDD-1");
    const second = { ...first, source_order_id: "SECOND" };
    mocks.getBoardProjectOrders.mockResolvedValue(ordersPayload([first, second]));
    renderTab();
    fireEvent.click(await screen.findByRole("button", { name: /WBDD-1.*RAW-WBDD-1/ }));
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith(
      "p1", expect.objectContaining({ source_order_id: "RAW-WBDD-1" }),
    ));
    fireEvent.click(screen.getByRole("button", { name: /WBDD-1.*SECOND/ }));
    const query = { order_no: "WBDD-1", source_order_id: "SECOND" };
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith(
      "p1", expect.objectContaining(query),
    ));
    fireEvent.click(await screen.findByRole("button", { name: "导出完整筛选集 XLSX" }));
    await waitFor(() => expect(mocks.exportProjectRows).toHaveBeenCalledWith("p1", query, "xlsx"));
  });

  it("未填单号也能按原单 ID 查询，补上单号后保留原选中范围", async () => {
    const registerRefresh = vi.fn();
    const order = { ...orderRow("", "XSDD-1"), source_order_id: "RAW-EMPTY" };
    mocks.getBoardProjectOrders.mockResolvedValue(ordersPayload([order]));
    renderTab(["XSDD-1"], registerRefresh);
    fireEvent.click(await screen.findByRole("button", { name: /无单号.*RAW-EMPTY/ }));
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 20, source_order_id: "RAW-EMPTY",
    }));
    mocks.getBoardProjectOrders.mockResolvedValue(ordersPayload([{ ...order, order_no: "WBDD-2" }]));
    await act(async () => { await lastRegistered(registerRefresh)(); });
    expect(await screen.findByText(/当前过滤：WBDD-2/)).toBeInTheDocument();
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith("p1", {
      page: 1, page_size: 20, source_order_id: "RAW-EMPTY", order_no: "WBDD-2",
    }));
  });

  it("行筛选、网页总数和普通完整导出共用条件，保留已选合同和需求单", async () => {
    renderTab();
    await waitFor(() => expect(orderLink("WBDD-2")).toBeTruthy());
    await chooseContract("XSDD-2");
    fireEvent.click(await screen.findByRole("button", { name: "WBDD-2" }));
    fireEvent.click(await screen.findByRole("button", { name: "添加筛选条件" }));
    fireEvent.change(screen.getByRole("textbox", { name: "条件 1 的值" }), { target: { value: "PN-2" } });
    fireEvent.click(screen.getByRole("button", { name: "应用筛选" }));
    const filters = '[{"field":"pn_std","op":"contains","value":"PN-2"}]';
    await waitFor(() => expect(mocks.listProjectPartsRows).toHaveBeenLastCalledWith(
      "p1", expect.objectContaining({ filters, order_no: "WBDD-2", source_order_id: "RAW-WBDD-2", contract_no: "XSDD-2", page: 1 }),
    ));
    expect(await screen.findByText("共 1 行")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "导出完整筛选集 CSV" }));
    await waitFor(() => expect(mocks.exportProjectRows).toHaveBeenCalledWith(
      "p1", { filters, order_no: "WBDD-2", source_order_id: "RAW-WBDD-2", contract_no: "XSDD-2" }, "csv",
    ));
  });

  it("项目需求单摘要失败时明确提示，单号、成本和联系信息仍可查看", async () => {
    const row: BoardOrderRow = {
      ...orderRow("WBDD-1", "XSDD-1"),
      receiver: "合成收货人",
      return_summary: null,
      return_summary_error: "summary_unavailable",
    };
    mocks.getBoardProjectOrders.mockResolvedValue({ data: { rows: [row], total: 1, page: 1, page_size: 10 } });
    renderTab();
    await screen.findByText("摘要暂不可用");
    const order = within(orderLink("WBDD-1")!.closest("tr")!);
    expect(order.getByText("摘要暂不可用")).toBeInTheDocument();
    expect(order.getByText("合成收货人")).toBeInTheDocument();
    expect(order.getByText("100.00")).toBeInTheDocument();
    expect(order.queryByText(/已收|差额|无退回/)).not.toBeInTheDocument();
  });
  it("项目需求单展示未扣免返的原始下单、实收和差额，不发布返还状态", async () => {
    const row: BoardOrderRow = {
      ...orderRow("WBDD-1", "XSDD-1"),
      known_apply_cost_inc_tax: stat({
        actual_amount: "100.00", estimated_amount: "0.00", known_amount: "100.00",
        missing_lines: 0, coverage_pct: 100, quality: "actual_only",
      }),
      return_summary: {
        source_order_id: "RAW-WBDD-1", order_no: "WBDD-1", project_id: "p1", effective: true,
        demand_qty: "5.000", received_qty: "3.000", pending_qty: "2.000", remaining_qty: "2.000",
        over_received_qty: "0.000", basis_state: "complete",
        reason_codes: [], undated_receipt_qty: "0.000",
      },
    };
    mocks.getBoardProjectOrders.mockResolvedValue({ data: { rows: [row], total: 1, page: 1, page_size: 10 } });
    renderTab();
    await screen.findByText("已收 3 / 下单 5");
    const order = within(orderLink("WBDD-1")!.closest("tr")!);
    expect(order.getByText("已收 3 / 下单 5")).toBeInTheDocument();
    expect(order.getByText("差额 2")).toBeInTheDocument();
    expect(order.queryByText(/收齐|未收齐|已返|未返|无需核对|剔除|不参与核对/)).not.toBeInTheDocument();
    expect(order.queryByText("—（待核对）")).not.toBeInTheDocument();
  });

  it("在各需求单行渲染联系信息及完整值，空字段显示 — 并区分无权限", async () => {
    const address = "合成长地址路".repeat(70) + "1号楼";
    mocks.getBoardProjectOrders.mockResolvedValue(ordersPayload([
      { ...orderRow("WBDD-1", "XSDD-1"), receiver_address: address,
        receiver: "联系人甲", receiver_phone: "010-00123456" },
      { ...orderRow("WBDD-2", "XSDD-1"), receiver_address: "乙市2号",
        receiver: "联系人乙", receiver_phone: "00123456789" },
      orderRow("WBDD-3", "XSDD-1"),
      { ...orderRow("WBDD-4", "XSDD-1"), contact_info_state: "restricted" },
    ]));
    renderTab();
    await screen.findByText("联系人甲");
    expect(screen.getByRole("columnheader", { name: "联系信息" })).toBeInTheDocument();

    const first = within(orderLink("WBDD-1")!.closest("tr")!);
    const firstContact = within(first.getByText("收货地址：").closest("td")!);
    expect(firstContact.getByText("联系人：")).toBeInTheDocument();
    expect(firstContact.getByText("电话：")).toBeInTheDocument();
    expect(firstContact.getByText(address)).toBeInTheDocument();
    expect(firstContact.getByText("联系人甲")).toBeInTheDocument();
    expect(firstContact.getByText("010-00123456")).toBeInTheDocument();
    expect(firstContact.getAllByRole("button")).toHaveLength(3);
    expect(firstContact.queryByText("联系人乙")).toBeNull();

    const second = within(orderLink("WBDD-2")!.closest("tr")!);
    const secondContact = within(second.getByText("收货地址：").closest("td")!);
    expect(secondContact.getByText("乙市2号")).toBeInTheDocument();
    expect(secondContact.getByText("联系人乙")).toBeInTheDocument();
    expect(secondContact.getByText("00123456789")).toBeInTheDocument();
    expect(secondContact.queryByText("联系人甲")).toBeNull();

    const empty = within(orderLink("WBDD-3")!.closest("tr")!);
    const emptyContact = within(empty.getByText("收货地址：").closest("td")!);
    expect(emptyContact.getAllByText("—")).toHaveLength(3);
    expect(emptyContact.queryByRole("button")).toBeNull();
    expect(emptyContact.queryByText("无权限查看联系信息")).toBeNull();

    const restricted = within(orderLink("WBDD-4")!.closest("tr")!);
    const restrictedContact = within(restricted.getByText("无权限查看联系信息").closest("td")!);
    expect(restrictedContact.queryByText("—")).toBeNull();
    expect(restrictedContact.queryByRole("button")).toBeNull();
  });
});
