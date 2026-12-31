import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "../../../test/antdRender";
import type { RepairOrder, RepairRole } from "../../../api/inspectionRepair";
import RepairOrdersPage from "../RepairOrdersPage";

const api = vi.hoisted(() => ({
  getRepairSession: vi.fn(), listRepairOrders: vi.fn(), listRepairReturnCandidates: vi.fn(),
  applyRepairAction: vi.fn(), downloadFixedDispositionWorkbook: vi.fn(),
}));

vi.mock("../../../api/inspectionRepair", () => api);
vi.mock("../../../api/search", () => ({ suggestParts: async () => [] }));

const lead = { username: "lead", displayName: "总管甲" };
const replacement = { username: "new", displayName: "接替乙" };
const tech = { username: "tech", displayName: "工程师丙" };
const line = { pn: "HANDOFF-1", description: "", qty: 4, fixed: 1, unfixed: 0 };
const order: RepairOrder = {
  id: "WX-20261231-100", version: 1, mode: "internal", route: "managed", stage: "in_progress",
  manager: lead.username, managerName: lead.displayName, assignee: tech.username, assigneeName: tech.displayName,
  creator: "sales", createdAt: "2026-12-31T00:01:00Z", lines: [line], history: [],
};
const unavailable = { response: { status: 422, data: { detail: "请选择具备相应维修权限的实名账号" } } };

function session(role: RepairRole) {
  return {
    username: role === "manager" ? lead.username : role === "technician" ? tech.username : role,
    displayName: "测试", roles: [role], technicians: [tech], managers: [lead], trackers: [tech],
  };
}

function open(role: RepairRole, orders: RepairOrder[] = [order]) {
  api.getRepairSession.mockResolvedValue(session(role));
  api.listRepairOrders.mockResolvedValue(orders);
  render(<RepairOrdersPage />);
}

async function select(name: RegExp, user: typeof lead) {
  fireEvent.mouseDown(screen.getByRole("combobox", { name }));
  fireEvent.click(await screen.findByText(`${user.displayName}（${user.username}）`, {
    selector: ".ant-select-item-option-content",
  }));
}

async function detail() {
  fireEvent.click(await screen.findByRole("button", { name: order.id }));
  return within(await screen.findByRole("dialog"));
}

describe("维修授权变更与历史流转", () => {
  beforeEach(() => {
    api.listRepairReturnCandidates.mockResolvedValue({ items: [{
      receiptId: "R1", pn: "HANDOFF-1", version: 1, headNo: "REF-1", availableQty: 0,
    }], total: 1 });
  });

  afterEach(() => { cleanup(); vi.resetAllMocks(); });

  it.each(["委内", "委外"])("建单人选提交后失权，%s重新选人仍保留 PN、件数和备注", async mode => {
    open("sales", []);
    const internal = mode === "委内";
    const label = internal ? /委内总管/ : /委外跟进人/;
    const person = internal ? lead : tech;
    api.applyRepairAction.mockRejectedValueOnce(unavailable).mockResolvedValueOnce(order);
    fireEvent.click(await screen.findByRole("button", { name: "创建维修单" }));
    const editor = within(screen.getByRole("dialog"));
    fireEvent.change(editor.getByLabelText("备件 PN"), { target: { value: "HANDOFF-1" } });
    fireEvent.change(editor.getByLabelText("数量"), { target: { value: "107" } });
    fireEvent.change(editor.getByLabelText("备注"), { target: { value: "保留备注" } });
    fireEvent.click(editor.getByRole("radio", { name: `${mode}维修` }));
    await select(label, person);
    api.getRepairSession.mockResolvedValue({ ...session("sales"), managers: [replacement], trackers: [replacement] });
    const save = editor.getByRole("button", { name: "创建维修单" });
    fireEvent.click(save);
    await waitFor(() => expect(api.getRepairSession).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(save).toBeEnabled());
    expect(editor.queryByText(person.username, { selector: ".ant-select-selection-item" })).toBeNull();
    expect(editor.getByLabelText("数量")).toHaveValue("107");
    await select(label, replacement);
    fireEvent.click(save);
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenLastCalledWith("sales", expect.objectContaining({
      type: "create", mode: internal ? "internal" : "external", note: "保留备注",
      ...(internal ? { manager: replacement.username } : { assignee: replacement.username }),
      lines: [expect.objectContaining({ pn: "HANDOFF-1", qty: 107 })],
    }), undefined, expect.any(String)));
  });

  it("委内退回后派工遇 422，清空失效工程师，允许直接换人", async () => {
    open("manager", [{ ...order, stage: "returned", returned: true, assignee: null, assigneeName: null }]);
    const drawer = await detail();
    api.applyRepairAction.mockRejectedValueOnce(unavailable).mockResolvedValueOnce(order);
    api.getRepairSession.mockResolvedValue({ ...session("manager"), technicians: [replacement] });
    await select(/选择维修工程师/, tech);
    const save = drawer.getByRole("button", { name: "重新分配任务" });
    fireEvent.click(save);
    await waitFor(() => expect(api.getRepairSession).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(drawer.queryByText("tech", { selector: ".ant-select-selection-item" })).toBeNull());
    expect(save).toBeDisabled();
    await select(/选择维修工程师/, replacement);
    fireEvent.click(save);
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenLastCalledWith("manager",
      { type: "assign", id: order.id, assignee: replacement.username }, 1, expect.any(String)));
  });

  it("工程师退回前说明总管无法接单时的补派责任", async () => {
    open("technician");
    const drawer = await detail();
    fireEvent.click(drawer.getByRole("button", { name: "退回委内总管" }));
    expect(await screen.findByText(/总管.*无法接单.*建单人或维修主管.*补派/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "继续办理" }));
    expect(api.applyRepairAction).not.toHaveBeenCalled();
  });

  it("待去向的当前负责人是去向管理员，已完成标记末任承办人，二修只展示返回的关联单号", async () => {
    const done: RepairOrder = {
      ...order, id: "WX-20261231-101", stage: "completed", lines: [{
        ...line, fixed: 0, unfixed: 4, dispositions: [
          { kind: "retry", result: "unfixed", qty: 2, retryOrderId: "WX-20261231-102" },
          { kind: "retry", result: "unfixed", qty: 2 },
        ],
      }],
    };
    open("sales", [{ ...order, stage: "pending_disposition", lines: [{ ...line, fixed: 4 }] }, done]);
    expect(await screen.findByRole("row", { name: /待定去向.*去向管理员/ })).toBeTruthy();
    expect(screen.getByRole("row", { name: /已完成.*末任.*工程师丙/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: done.id }));
    const drawer = within(await screen.findByRole("dialog"));
    expect(drawer.getByText(/二次维修.*WX-20261231-102/)).toBeTruthy();
    expect(drawer.getAllByText(/二次维修/)).toHaveLength(2);
    expect(drawer.queryByText(/undefined|null|WX-20261231-103/)).toBeNull();
  });

  it("同一返还明细反复引用至 100 条后不能再添加，移除后恢复", async () => {
    open("supervisor", []);
    fireEvent.click(await screen.findByRole("button", { name: "创建维修单" }));
    const editor = within(screen.getByRole("dialog"));
    const addSource = await editor.findByRole("button", { name: "添加返还 REF-1 HANDOFF-1" });
    const addManual = editor.getByRole("button", { name: /添加手工任务条/ });
    act(() => { for (let n = 0; n < 100; ++n) fireEvent.click(addSource); });
    expect(editor.getByText("任务条 100")).toBeTruthy();
    expect(addSource).toBeDisabled();
    expect(addManual).toBeDisabled();
    expect(editor.getByText(/最多 100 条/)).toBeTruthy();
    const finalHeading = editor.getByText("任务条 100").parentElement!;
    fireEvent.click(within(finalHeading).getByRole("button", { name: "移除第 100 条明细" }));
    expect(addSource).toBeEnabled();
    expect(addManual).toBeEnabled();
  }, 30000);

  it("主管更正 100 条时不能追加任务条，件数仍可超过 100", async () => {
    open("supervisor", [{ ...order, lines: Array.from({ length: 100 }, () => ({ ...line, qty: 123 })) }]);
    fireEvent.click(await screen.findByRole("button", { name: /^编\s*辑$/ }));
    const editor = within(screen.getByRole("dialog"));
    expect(editor.getByText("添加任务条").closest("button")).toBeDisabled();
    expect(editor.getByText(/最多 100 条/)).toBeTruthy();
    const finalLine = editor.getByText("任务条 100").closest("section")!;
    expect(within(finalLine).getByLabelText("第 100 条任务数量")).toHaveValue("123");
  }, 30000);
});
