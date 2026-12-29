import {
  mocks, receipt, summary, deferred,
} from "./ReturnReceiptsSection.fixtures";
import { act, fireEvent, render, screen, waitFor, within } from "../../../../test/antdRender";
import { describe, expect, it, vi } from "vitest";
import ReturnReceiptsSection from "../ReturnReceiptsSection";

describe("需求单读取、历史审计与数量精度", () => {
  it("仅浏览返还台账不查询登记候选，打开登记才取数", async () => {
    render(<ReturnReceiptsSection projectId="p1" />);
    await screen.findByText("PN-1");
    expect(mocks.demands).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "登记返还" }));
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { page: 1, page_size: 100 }));
  });
  it("登记首屏只取第一页，续页失败可重试原页并保留已有候选", async () => {
    const candidate = (n: number) => ({
      source_order_id: `id-${n}`, order_no: `WBDD-${n}`, basis_state: "complete",
      remaining_qty: "3", max_qty: "3", demand_qty: "3", received_qty: "0",
    });
    mocks.demands.mockResolvedValueOnce({ data: { rows: [candidate(1)], total: 2 } })
      .mockRejectedValueOnce(new Error("down"))
      .mockResolvedValueOnce({ data: { rows: [candidate(2)], total: 2 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const selector = within(screen.getByRole("dialog")).getByLabelText(/维保需求单（可选/);
    fireEvent.mouseDown(selector);
    expect(await screen.findByText(/WBDD-1 · 剩余可录 3/)).toBeInTheDocument();
    expect(mocks.demands).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "加载更多需求单" }));
    fireEvent.click(await screen.findByRole("button", { name: "重试加载需求单" }));
    expect(await screen.findByText(/WBDD-2 · 剩余可录 3/)).toBeInTheDocument();
    expect(screen.getByText(/WBDD-1 · 剩余可录 3/)).toBeInTheDocument();
    expect(mocks.demands.mock.calls.map(([, input]) => input.page)).toEqual([1, 2, 2]);
    expect(screen.queryByRole("button", { name: "加载更多需求单" })).toBeNull();
  });
  it("关闭按需读取开关时，原流程仍可自动遍历超过十页", async () => {
    vi.stubEnv("VITE_MAINTENANCE_LAZY_RECEIPTS", "false");
    try {
      mocks.demands.mockImplementation((_id, { page }) => Promise.resolve({ data: {
        rows: [{ source_order_id: `id-${page}`, order_no: `WBDD-${page}` }], total: 11,
      } }));
      render(<ReturnReceiptsSection projectId="p1" />);
      await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", { page: 11, page_size: 100 }));
    } finally {
      vi.unstubAllEnvs();
    }
  });
  it("关闭登记弹窗时取消尚未发出的搜索", async () => {
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = within(screen.getByRole("dialog"));
    const picker = dialog.getByLabelText(/维保需求单（可选/);
    const cancel = dialog.getByRole("button", { name: /取\s*消/ });
    fireEvent.mouseDown(picker);
    fireEvent.change(picker, { target: { value: "OLD-PN" } });
    fireEvent.click(cancel);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 350)); });
    expect(mocks.demands).not.toHaveBeenCalledWith("p1", expect.objectContaining({ q: "OLD-PN" }));
  });
  it("旧项目慢响应不会覆盖当前项目列表", async () => {
    const old = deferred<{ data: { items: typeof receipt[]; total: number } }>();
    mocks.search.mockImplementation((id) => id === "p1" ? old.promise : Promise.resolve({ data: { items: [{ ...receipt, pn: "NEW-PROJECT" }], total: 1 } }));
    const { rerender } = render(<ReturnReceiptsSection projectId="p1" />); rerender(<ReturnReceiptsSection projectId="p2" />);
    expect(await screen.findByText("NEW-PROJECT")).toBeInTheDocument();
    await act(async () => old.resolve({ data: { items: [receipt], total: 1 } })); expect(screen.queryByText("PN-1")).not.toBeInTheDocument();
  });
  it("加载失败不伪装空态，未关联汇总可筛选明细", async () => {
    mocks.search.mockRejectedValueOnce(new Error("down")); render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "重新加载" })); await screen.findByText("PN-1");
    const row = screen.getByText("未关联需求单", { selector: "td" }).closest("tr")!;
    fireEvent.click(within(row).getByRole("button", { name: "查看明细" }));
    await waitFor(() => expect(mocks.search).toHaveBeenLastCalledWith("p1", expect.objectContaining({ unassigned: true })));
  });
  it("历史失败可重试并展示数量以外的完整字段", async () => {
    mocks.audit.mockRejectedValueOnce(new Error("down")).mockResolvedValueOnce({ data: { items: [{ id: 1, project_id: "p1", action: "update", operated_by: "审计人员", operated_at: null, reason: "更换型号", before_json: { pn: "OLD-PN", note: "旧说明", project_id: "p0" }, after_json: { pn: "NEW-PN", note: null, project_id: "p1" } }] } });
    render(<ReturnReceiptsSection projectId="p1" />); fireEvent.click(await screen.findByRole("button", { name: "历史" }));
    fireEvent.click(await screen.findByRole("button", { name: "重新加载历史" }));
    expect(await screen.findByText("OLD-PN")).toBeInTheDocument(); expect(screen.getByText("NEW-PN")).toBeInTheDocument();
    expect(screen.getByText("旧说明")).toBeInTheDocument(); expect(screen.getByText("已清空 / 未填写")).toBeInTheDocument();
  });
  it("切换历史记录后旧请求不能覆盖新记录审计", async () => {
    const first = deferred<{ data: { items: unknown[] } }>();
    mocks.search.mockResolvedValue({ data: { items: [receipt, { ...receipt, receipt_id: "r2", pn: "PN-2" }], total: 2 } });
    mocks.audit.mockImplementation((id) => id === "r1" ? first.promise : Promise.resolve({ data: { items: [{ id: 2, project_id: "p1", action: "create", operated_by: "新记录操作人", reason: "新记录原因", before_json: null, after_json: null }] } }));
    render(<ReturnReceiptsSection projectId="p1" />);
    const history = await screen.findAllByRole("button", { name: "历史" });
    fireEvent.click(history[0]); fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(history[1]); expect(await screen.findByText("新记录原因")).toBeInTheDocument();
    await act(async () => first.resolve({ data: { items: [{ id: 1, project_id: "p1", action: "create", operated_by: "旧记录操作人", reason: "旧记录原因", before_json: null, after_json: null }] } }));
    expect(screen.queryByText("旧记录原因")).not.toBeInTheDocument(); expect(screen.getByText("新记录原因")).toBeInTheDocument();
  });
  it("需求单小数汇总保持源精度，不显示浮点尾差", async () => {
    mocks.summary.mockResolvedValue({ data: { ...summary, project_total_qty: "0.300", by_demand: [
      { source_order_id: "d1", order_no: "WBDD-1", qty: "0.100" },
      { source_order_id: "d2", order_no: "WBDD-2", qty: "0.200" },
    ] } });
    render(<ReturnReceiptsSection projectId="p1" />);
    await screen.findByText("PN-1");
    expect(screen.getAllByText("0.3")).toHaveLength(2);
    expect(screen.queryByText("0.30000000000000004")).not.toBeInTheDocument();
  });
  it("手工小数不会被静默取整或提交", async () => {
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    fireEvent.click(screen.getByText("选择测试返件"));
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "1.5" } });
    fireEvent.click(screen.getByRole("button", { name: /^登\s*记$/ }));
    expect(await screen.findByText("数量须为正整数，且不超过 99999999999")).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
    expect(screen.getByRole("spinbutton")).toHaveValue("1.5");
  });
  it("导入小数保留待审数量，无主数据原PN可修改其他字段", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, source: "rkd_import", qty: "0.500", part_id: null, condition: "其他来料件况", review_required: true }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    expect(screen.getByText("保留原返件 PN：PN-1")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "补充说明" } });
    fireEvent.click(screen.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalled());
    expect(mocks.update.mock.calls[0][1]).toMatchObject({ pn: "PN-1", part_id: null });
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("confirm_qty");
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("qty");
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("condition");
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("return_type");
  });
  it.each([
    [null, "待核对"],
    ["unused", "未使用备件退回"],
  ])("导入记录可补充或更正返还类型（原值 %s），不改件况和数量", async (returnType, label) => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, source: "rkd_import", return_type: returnType }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    expect(screen.getByRole("cell", { name: label })).toBeInTheDocument();
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByRole("radio", { name: "未使用备件退回" })).toHaveProperty("checked", !!returnType);
    expect(dialog.getByRole("radio", { name: "换下来的旧件返还" })).not.toBeChecked();
    fireEvent.click(dialog.getByRole("radio", { name: "换下来的旧件返还" }));
    fireEvent.change(dialog.getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "实物核对" } });
    fireEvent.click(dialog.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({
      return_type: "replaced", version: 3, reason: "实物核对",
    })));
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("condition");
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty("qty");
  });
  it("整机附属明细展开可查，原始数量不加进台账汇总", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, qty: "1.000", receipt_kind: "machine", components: [
      { row_id: "component-1", pn: "CHILD-PN", description: "附属内存", qty: "6.000", condition: "成品" },
    ] }], total: 1 } });
    mocks.summary.mockResolvedValue({ data: { ...summary, project_total_qty: "1.000", unassigned_qty: "1.000", by_demand: [] } });
    const { container } = render(<ReturnReceiptsSection projectId="p1" />);
    await screen.findByText("PN-1"); fireEvent.click(container.querySelector(".ant-table-row-expand-icon")!);
    expect(screen.getByText("整机附属明细（仅展示，不计入已返还数量）")).toBeInTheDocument();
    expect(screen.getByText("CHILD-PN")).toBeInTheDocument(); expect(screen.getByText("附属内存")).toBeInTheDocument();
    expect(screen.queryByText("7")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "修改" }));
    expect(screen.getByRole("spinbutton")).toBeDisabled();
    expect(screen.getByText("整机固定计 1 台，附属明细不累计")).toBeInTheDocument();
  });
  it("无管理权限仍可查看历史，但无登记、修改、作废或导入入口", async () => {
    localStorage.setItem("permissions", "{}"); render(<ReturnReceiptsSection projectId="p1" canImport />);
    expect(await screen.findByRole("button", { name: "历史" })).toBeInTheDocument();
    for (const name of ["登记返还", "修改", "作废", "导入入库单"]) expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  });
});

describe("返还台账姓名与 SN 展示", () => {
  it("显示账号姓名并优先展示逐件 SN，保留原凭据和备注", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, created_by: "13800000001", created_by_name: "合成登记人", serial_numbers: ["000007", "000008"], source_serial_number: "OLD-SN" }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    const name = await screen.findByText("合成登记人");
    const row = name.closest("tr")!;
    expect(within(row).queryByText("13800000001")).toBeNull();
    const serials = within(row).getByText(/000007\s+000008/);
    const cell = serials.closest("td")!;
    expect(cell.textContent).toContain("SN（2 个）000007\n000008");
    expect(cell.textContent!.indexOf("000007")).toBeLessThan(cell.textContent!.indexOf("旧凭据"));
    expect(within(cell).queryByText("OLD-SN")).toBeNull();
    expect(within(row).getByText("旧备注")).toBeTruthy();
  });

  it("导入记录展示来源 SN，未填姓名的数字账号不显示手机号", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, created_by: "13800000001", created_by_name: null, serial_numbers: [], source_serial_number: "000009" }], total: 1 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    expect(await screen.findByText("000009")).toBeTruthy();
    expect(screen.getByText("未填写姓名")).toBeTruthy();
    expect(screen.queryByText("13800000001")).toBeNull();
  });

  it("没有 SN 时回退凭据，再回退单号，旧姓名仍可显示", async () => {
    mocks.search.mockResolvedValue({ data: { items: [{ ...receipt, receipt_id: "evidence", pn: "PN-EVIDENCE" }, { ...receipt, receipt_id: "head", pn: "PN-HEAD", evidence_ref: null, head_no: "RKD-FALLBACK" }], total: 2 } });
    render(<ReturnReceiptsSection projectId="p1" />);
    expect(await screen.findByText("RKD-FALLBACK")).toBeTruthy();
    expect(screen.getByText("旧凭据")).toBeTruthy();
    expect(screen.getAllByText("实名用户")).toHaveLength(2);
  });
});

describe("D-31 需求单容量候选", () => {
  const candidate = (order_no: string, received_qty: string, remaining_qty: string) => ({
    source_order_id: order_no, order_no, order_date: null, demand_qty: "10.000",
    received_qty, remaining_qty, max_qty: remaining_qty, basis_state: "complete", is_current: false,
  });

  it("新增下拉过滤满额与超额，展示剩余且超量不会发送登记", async () => {
    const rows = [candidate("WBDD-AVAILABLE", "9.000", "1.000"), candidate("WBDD-FULL", "10.000", "0.000"), candidate("WBDD-OVER", "12.000", "0.000")];
    mocks.demands.mockResolvedValue({ data: { rows, total: rows.length } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.mouseDown(within(dialog).getByLabelText(/维保需求单（可选/));
    const available = await screen.findByText(/WBDD-AVAILABLE.*剩余可录 1/, { selector: ".ant-select-item-option-content" });
    expect(screen.queryByText(/WBDD-FULL/, { selector: ".ant-select-item-option-content" })).not.toBeInTheDocument();
    expect(screen.queryByText(/WBDD-OVER/, { selector: ".ant-select-item-option-content" })).not.toBeInTheDocument();
    fireEvent.click(available);
    fireEvent.click(within(dialog).getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.click(within(dialog).getByText("选择测试返件"));
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^登\s*记$/ }));
    expect(await within(dialog).findByText(/本次最多可录入 1，当前提交 2/)).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });
  it("编辑保留当前满额单并传 receipt_id，排除自身后超量被拦，减量可提交", async () => {
    mocks.demands.mockImplementation((_project: string, input: { receipt_id?: string }) => Promise.resolve({ data: {
      rows: input.receipt_id ? [{ ...candidate("WBDD-1", "12.000", "0.000"), source_order_id: "d1", is_current: true, max_qty: "2.000" }] : [], total: input.receipt_id ? 1 : 0,
    } }));
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "修改" }));
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(mocks.demands).toHaveBeenCalledWith("p1", expect.objectContaining({ receipt_id: "r1" })));
    fireEvent.mouseDown(within(dialog).getByLabelText(/维保需求单（可选/));
    expect(await screen.findByText(/WBDD-1.*剩余可录 0.*当前关联/, { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("修改原因（必填，留痕审计）"), { target: { value: "清点" } });
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "3" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存修改" }));
    expect(await within(dialog).findByText(/本次最多可录入 2，当前提交 3/)).toBeInTheDocument();
    expect(mocks.update).not.toHaveBeenCalled();
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "1" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith("r1", expect.objectContaining({ qty: 1, wbdd_no: "WBDD-1" })));
  });

  it("服务端容量 409 中文原文在表单中明确显示", async () => {
    const message = "需求单 WBDD-1 下单量 10，已收 9，本次最多还能录入 1，当前提交 2";
    mocks.demands.mockResolvedValue({ data: { rows: [candidate("WBDD-1", "5.000", "5.000")], total: 1 } });
    mocks.create.mockRejectedValue({ response: { status: 409, data: { detail: { code: "return_capacity_exceeded", message } } } });
    render(<ReturnReceiptsSection projectId="p1" />);
    fireEvent.click(await screen.findByRole("button", { name: "登记返还" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByRole("radio", { name: "未使用备件退回" }));
    fireEvent.click(within(dialog).getByText("选择测试返件"));
    fireEvent.change(within(dialog).getByRole("spinbutton"), { target: { value: "2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^登\s*记$/ }));
    expect(await within(dialog).findByText(message)).toBeInTheDocument();
  });

});
