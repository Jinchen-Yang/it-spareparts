import {
  mocks, deferred,
} from "./ReturnReceiptsSection.fixtures";
import { act, fireEvent, render, screen, waitFor, within } from "../../../../test/antdRender";
import { describe, expect, it, vi } from "vitest";
import ReturnReceiptsSection from "../ReturnReceiptsSection";

describe("登记返还按 PN 建议需求单", () => {
  // 全量候选 3 张；「含此 PN」建议命中 WBDD-MATCH（stubDemands 控制 part_id 请求返回）
  const fullList = [
    { source_order_id: "d1", order_no: "WBDD-1", order_date: null },
    { source_order_id: "d2", order_no: "WBDD-2", order_date: "2026-08-01" },
    { source_order_id: "dm1", order_no: "WBDD-MATCH", order_date: "2026-09-01" },
  ].map((row) => ({ ...row, demand_qty: "20.000", received_qty: "2.000", remaining_qty: "18.000", max_qty: "18.000", basis_state: "complete", is_current: false }));
  const stubDemands = (matched: typeof fullList) => {
    mocks.demands.mockImplementation((_id: string, input: { part_id?: number } = {}) =>
      input.part_id
        ? Promise.resolve({ data: { rows: matched, total: matched.length, page: 1, page_size: 50 } })
        : Promise.resolve({ data: { rows: fullList, total: fullList.length, page: 1, page_size: 100 } }));
  };
  const openDemandSelect = (dialog: HTMLElement) => fireEvent.mouseDown(within(dialog).getByLabelText(/维保需求单（可选/));

  it("编辑换选后分页缩减，按稳定 ID 在置顶原单之后复核换选单", async () => {
    const current = { ...fullList[0], is_current: true };
    const replacement = fullList[1];
    mocks.demands.mockResolvedValueOnce({ data: { rows: [current], total: 3 } })
      .mockResolvedValueOnce({ data: { rows: [replacement], total: 3 } })
      .mockResolvedValueOnce({ data: { rows: [], total: 2 } })
      .mockResolvedValueOnce({ data: { rows: [current], total: 2 } })
      .mockImplementationOnce((_id, { page_size }) => Promise.resolve({
        data: { rows: [current, replacement].slice(0, page_size), total: 2 },
      }));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByText("修改"));
    const dialog = screen.getByRole("dialog");
    openDemandSelect(dialog);
    fireEvent.click(await screen.findByText("加载更多需求单"));
    fireEvent.click(await screen.findByText(/WBDD-2.*剩余可录/));
    openDemandSelect(dialog);
    fireEvent.click(await screen.findByText("加载更多需求单"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledTimes(5));
    fireEvent.change(within(dialog).getByLabelText(/修改原因/), { target: { value: "重选" } });
    fireEvent.click(within(dialog).getByText("保存修改"));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({ source_order_id: "d2", wbdd_no: "WBDD-2" })));
    expect(mocks.demands).toHaveBeenLastCalledWith("p1", expect.objectContaining({ q: "d2", receipt_id: "r1", page_size: 2 }));
  });

  it("自动遍历时连续两次分页变化，停止自动请求且人工重试从首页恢复", async () => {
    vi.stubEnv("VITE_MAINTENANCE_LAZY_RECEIPTS", "false");
    try {
      mocks.demands.mockImplementation((_project, { page }) => Promise.resolve({ data: {
        rows: page === 1 ? [fullList[0]] : [], total: page === 1 ? 2 : 1, page,
      } }));
      render(<ReturnReceiptsSection projectId="p1" />);
      await screen.findByText("PN-1");
      fireEvent.click(screen.getByText("登记返还"));
      const retry = await screen.findByText("重试加载需求单");
      expect(mocks.demands.mock.calls.slice(-4).map(([, p]) => p.page)).toEqual([1, 2, 1, 2]);
      mocks.demands.mockResolvedValueOnce({ data: { rows: [fullList[1]], total: 1, page: 1 } });
      fireEvent.click(retry);
      openDemandSelect(screen.getByRole("dialog"));
      expect(await screen.findByText(/WBDD-2.*剩余可录/)).toBeInTheDocument();
      expect(mocks.demands).toHaveBeenLastCalledWith("p1", expect.objectContaining({ page: 1 }));
    } finally { vi.unstubAllEnvs(); }
  });

  it.each([1, 0, 3])("翻页期间总数变为 %d，重读首页并按身份复核已选需求单", async (total) => {
    mocks.demands
      .mockResolvedValueOnce({ data: { rows: [fullList[0]], total: 2 } })
      .mockResolvedValueOnce({ data: { rows: total > 1 ? [fullList[2]] : [], total } })
      .mockResolvedValueOnce({ data: { rows: [fullList[1]], total: 1 } })
      .mockResolvedValueOnce({ data: { rows: [], total: 0 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByText("登记返还"));
    const dialog = screen.getByRole("dialog");
    openDemandSelect(dialog);
    fireEvent.click(await screen.findByText(/WBDD-1.*剩余可录/));
    openDemandSelect(dialog);
    fireEvent.click(await screen.findByText("加载更多需求单"));
    expect(await screen.findByText(/WBDD-2.*剩余可录/)).toBeInTheDocument();
    expect(mocks.demands.mock.calls.map(([, p]) => p.page)).toEqual([1, 2, 1, 1]);
    expect(mocks.demands).toHaveBeenLastCalledWith("p1", expect.objectContaining({ q: "d1" }));
    expect(within(dialog).queryByText(/已收 2/)).toBeNull();
  });

  it("候选续页返回错误页码时不拼接，重试仍取目标页", async () => {
    mocks.demands
      .mockResolvedValueOnce({ data: { rows: [fullList[0]], total: 2, page: 1 } })
      .mockResolvedValueOnce({ data: { rows: [fullList[2]], total: 2, page: 1 } })
      .mockResolvedValueOnce({ data: { rows: [fullList[1]], total: 2, page: 2 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    openDemandSelect(screen.getByRole("dialog"));
    fireEvent.click(await screen.findByRole("button", { name: "加载更多需求单" }));
    fireEvent.click(await screen.findByRole("button", { name: "重试加载需求单" }));
    expect(screen.queryByText(/WBDD-MATCH.*剩余可录/)).toBeNull();
    expect(await screen.findByText(/WBDD-2.*剩余可录/)).toBeInTheDocument();
    expect(mocks.demands.mock.calls.map(([, params]) => params.page)).toEqual([1, 2, 2]);
  });

  it("搜索按原单身份取候选，迟到的首页不覆盖，重开下拉恢复第一页并保留选择", async () => {
    const old = deferred<{ data: { rows: typeof fullList; total: number } }>();
    mocks.demands
      .mockReturnValueOnce(old.promise)
      .mockResolvedValueOnce({ data: { rows: [fullList[2]], total: 1 } })
      .mockResolvedValueOnce({ data: { rows: [fullList[1]], total: 2 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    openDemandSelect(dialog);
    fireEvent.change(within(dialog).getByLabelText(/维保需求单（可选/), { target: { value: "dm1" } });
    const matched = await screen.findByText(/WBDD-MATCH.*剩余可录/, { selector: ".ant-select-item-option-content" });
    expect(mocks.demands).toHaveBeenLastCalledWith("p1", { page: 1, page_size: 100, q: "dm1" });
    await act(async () => old.resolve({ data: { rows: [fullList[0]], total: 1 } }));
    expect(matched).toBeInTheDocument();
    fireEvent.click(matched);
    openDemandSelect(dialog);
    expect(await screen.findByText(/WBDD-2.*剩余可录/, { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    expect(within(dialog).getByText(/WBDD-MATCH/, { selector: ".ant-select-selection-item" })).toBeInTheDocument();
    expect(within(dialog).getByText(/已收 2 .*剩余可录 18/)).toBeInTheDocument();
  });

  it("收起单选下拉时丢弃防抖中的关键词，展开后恢复未筛选结果", async () => {
    stubDemands([]);
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    const picker = within(dialog).getByLabelText(/维保需求单（可选/);
    openDemandSelect(dialog);
    fireEvent.change(picker, { target: { value: "OLD-PN" } });
    fireEvent.keyDown(picker, { key: "Escape", keyCode: 27 });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 350)); });
    expect(mocks.demands).toHaveBeenCalledTimes(1);
    openDemandSelect(dialog);
    expect(await screen.findByText(/WBDD-MATCH.*剩余可录/)).toBeInTheDocument();
  });

  it("单选搜索失败后收起再重试，按空搜索框恢复第一页", async () => {
    mocks.demands
      .mockResolvedValueOnce({ data: { rows: [fullList[0]], total: 1 } })
      .mockRejectedValueOnce(new Error("搜索失败"))
      .mockResolvedValueOnce({ data: { rows: [fullList[1]], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    const picker = within(dialog).getByLabelText(/维保需求单（可选/);
    openDemandSelect(dialog);
    fireEvent.change(picker, { target: { value: "OLD-PN" } });
    const retry = await screen.findByRole("button", { name: "重试加载需求单" });
    fireEvent.keyDown(picker, { key: "Escape", keyCode: 27 });
    fireEvent.click(retry);
    expect(mocks.demands).toHaveBeenLastCalledWith("p1", { page: 1, page_size: 100 });
    openDemandSelect(dialog);
    expect(await screen.findByText(/WBDD-2.*剩余可录/)).toBeInTheDocument();
  });

  it("续页被拒绝后清除上一页和 PN 建议中的地址，重试按当前权限读第一页", async () => {
    const previous = { ...fullList[0], receiver_address: "旧项目测试路 1 号" };
    mocks.demands
      .mockResolvedValueOnce({ data: { rows: [previous], total: 2 } })
      .mockResolvedValueOnce({ data: { rows: [previous], total: 1 } })
      .mockRejectedValueOnce({ response: { status: 403, data: { detail: "权限已变化" } } })
      .mockResolvedValueOnce({ data: { rows: [fullList[1]], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByText("选择测试返件"));
    expect(await within(dialog).findByText(/旧项目测试路/)).toBeInTheDocument();
    openDemandSelect(dialog);
    fireEvent.click(await screen.findByRole("button", { name: "加载更多需求单" }));
    expect(await screen.findByText("权限已变化")).toBeInTheDocument();
    expect(screen.queryAllByText(/旧项目测试路/)).toHaveLength(0);
    expect(within(dialog).queryByText("d1")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "重试加载需求单" }));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledTimes(4));
    expect(mocks.demands).toHaveBeenLastCalledWith("p1", { page: 1, page_size: 100 });
    expect(screen.queryAllByText(/旧项目测试路/)).toHaveLength(0);
  });

  it("按单显示收货地址，切换到无地址的需求单后不保留上一单地址", async () => {
    const address = "合成市测试路 18 号 2 栋 301 室";
    const rows = [
      { ...fullList[0], receiver_address: address },
      { ...fullList[1], receiver_address: null },
    ];
    mocks.demands.mockResolvedValue({ data: { rows, total: rows.length } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    openDemandSelect(dialog);
    const first = await screen.findByText("WBDD-1 · 剩余可录 18", { selector: ".ant-select-item-option-content" });
    expect(first).toHaveTextContent(address);
    fireEvent.click(first);
    expect(await within(dialog).findByText(/合成市测试路/)).toHaveTextContent(address);
    openDemandSelect(dialog);
    const second = await screen.findByText(/WBDD-2.*剩余可录 18/, { selector: ".ant-select-item-option-content" });
    expect(second).not.toHaveTextContent("收货地址");
    fireEvent.click(second);
    await waitFor(() => expect(within(dialog).queryByText(/合成市测试路/)).not.toBeInTheDocument());
  });

  it("历史关联与新单同号时，编辑回显不借用新单地址", async () => {
    const rows = [
      { ...fullList[0], is_current: true, receiver_address: null, basis_state: "inactive" },
      { ...fullList[0], source_order_id: "new", receiver_address: "新单测试路 2 号" },
    ];
    mocks.demands.mockResolvedValue({ data: { rows, total: rows.length } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = screen.getByRole("dialog");
    expect(await within(dialog).findByText(/已收 2 \/ 下单 20/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/新单测试路/)).not.toBeInTheDocument();
  });

  it("转移项目时，等待新 PN 建议期间不显示原项目地址", async () => {
    const pending = deferred<{ data: { rows: unknown[]; total: number } }>();
    const previous = { ...fullList[0], receiver_address: "原项目测试路 1 号" };
    mocks.demands.mockImplementation((id, input) => {
      if (id === "p2" && input.part_id) return pending.promise;
      return Promise.resolve({ data: { rows: [id === "p1" ? previous : fullList[1]], total: 1 } });
    });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", expect.objectContaining({ part_id: 12 })));
    fireEvent.mouseDown(within(dialog).getByLabelText(/项目（转移/));
    fireEvent.click(await screen.findByText("目标项目 · P2"));
    openDemandSelect(dialog);
    expect(await screen.findByText(/WBDD-2.*剩余可录 18/)).toBeInTheDocument();
    expect(screen.queryByText(/原项目测试路/)).not.toBeInTheDocument();
    await act(async () => pending.resolve({ data: { rows: [], total: 0 } }));
  });

  it("选 PN 后按 part_id 拉建议，下拉出现「含此 PN」与「其他需求单」分组", async () => {
    stubDemands(fullList.filter((row) => row.order_no === "WBDD-MATCH"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { part_id: 12, page_size: 50 }));
    openDemandSelect(screen.getByRole("dialog"));
    expect(await screen.findByText("含此 PN", { selector: ".ant-select-item-group" })).toBeInTheDocument();
    expect(screen.getByText("其他需求单", { selector: ".ant-select-item-group" })).toBeInTheDocument();
    expect(screen.getByText("WBDD-MATCH（2026-09-01） · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    expect(screen.getByText("WBDD-1 · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    expect(screen.getByText("WBDD-2（2026-08-01） · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
  });

  it("按 PN 只命中一张同号单时展示稳定身份且不自动选单", async () => {
    const match = { ...fullList[0], duplicate_order_no: true };
    stubDemands([match]);
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { part_id: 12, page_size: 50 }));
    const dialog = screen.getByRole("dialog");
    openDemandSelect(dialog);
    expect(await screen.findByText("WBDD-1 · ID d1 · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    expect(within(dialog).queryByText(/WBDD-1/, { selector: ".ant-select-selection-item" })).toBeNull();
  });

  it("唯一匹配且需求单为空时预选该单，提交值即建议单", async () => {
    stubDemands(fullList.filter((row) => row.order_no === "WBDD-MATCH"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(within(dialog).getByText("WBDD-MATCH（2026-09-01） · 剩余可录 18", { selector: ".ant-select-selection-item" })).toBeInTheDocument());
    fireEvent.click(within(dialog).getByRole("radio", { name: "换下来的旧件返还" }));
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^登\s*记$/ }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));
    expect(mocks.create.mock.calls[0][1]).toMatchObject({ pn: "RETURN-PN", wbdd_no: "WBDD-MATCH", return_type: "replaced" });
  });

  it("用户已选其他需求单时 PN 建议绝不覆盖", async () => {
    stubDemands(fullList.filter((row) => row.order_no === "WBDD-MATCH"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    openDemandSelect(dialog);
    fireEvent.click(await screen.findByText("WBDD-2（2026-08-01） · 剩余可录 18", { selector: ".ant-select-item-option-content" }));
    await waitFor(() => expect(within(dialog).getByText("WBDD-2（2026-08-01） · 剩余可录 18", { selector: ".ant-select-selection-item" })).toBeInTheDocument());
    fireEvent.click(screen.getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { part_id: 12, page_size: 50 }));
    expect(within(dialog).queryByText("WBDD-MATCH（2026-09-01） · 剩余可录 18", { selector: ".ant-select-selection-item" })).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "1" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^登\s*记$/ }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));
    expect(mocks.create.mock.calls[0][1]).toMatchObject({ wbdd_no: "WBDD-2", source_order_id: "d2" });
  });

  it("选定 PN 但无匹配时在「含此 PN」分组下显示禁用提示项", async () => {
    stubDemands([]);
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { part_id: 12, page_size: 50 }));
    openDemandSelect(screen.getByRole("dialog"));
    expect(await screen.findByText("含此 PN", { selector: ".ant-select-item-group" })).toBeInTheDocument();
    const hint = screen.getByText("本项目无含此 PN 的需求单");
    expect(hint.closest(".ant-select-item-option")).toHaveClass("ant-select-item-option-disabled");
    expect(screen.getByText("其他需求单", { selector: ".ant-select-item-group" })).toBeInTheDocument();
  });

  it("未选 PN 时不带 part_id 请求，下拉维持全量单列表", async () => {
    stubDemands(fullList.filter((row) => row.order_no === "WBDD-MATCH"));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalled());
    for (const call of mocks.demands.mock.calls) expect(call[1] ?? {}).not.toHaveProperty("part_id");
    openDemandSelect(screen.getByRole("dialog"));
    expect(await screen.findByText("WBDD-MATCH（2026-09-01） · 剩余可录 18", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    expect(screen.queryByText("含此 PN", { selector: ".ant-select-item-group" })).not.toBeInTheDocument();
    expect(screen.queryByText("其他需求单", { selector: ".ant-select-item-group" })).not.toBeInTheDocument();
  });
});
