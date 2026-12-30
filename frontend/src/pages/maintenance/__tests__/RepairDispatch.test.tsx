import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "../../../test/antdRender";
import type { RepairOrder, RepairRole } from "../../../api/inspectionRepair";

const api = vi.hoisted(() => ({
  getRepairSession: vi.fn(),
  listRepairOrders: vi.fn(),
  listRepairReturnCandidates: vi.fn(),
  applyRepairAction: vi.fn(),
  downloadFixedDispositionWorkbook: vi.fn(),
}));

vi.mock("../../../api/inspectionRepair", () => api);
vi.mock("../../../api/search", () => ({ suggestParts: async () => [] }));

import RepairOrdersPage from "../RepairOrdersPage";

const lead = { username: "lead", displayName: "委内甲" };
const engineer = { username: "eng", displayName: "工程师乙" };
const tracker = { username: "tracker", displayName: "跟进丙" };
const alternate = { username: "alternate", displayName: "委内丁" };
const internal: RepairOrder = {
  id: "WX-20261231-001", version: 7, createdAt: "2026-12-31T00:10:00Z",
  creator: "sales", creatorName: "销售甲", mode: "internal", route: "managed",
  manager: lead.username, managerName: lead.displayName, stage: "awaiting_engineer",
  lines: [{ pn: "IN-001", description: "", qty: 5, fixed: 0, unfixed: 0 }],
  history: [],
};
const external: RepairOrder = {
  id: "WX-20261231-002", version: 4, createdAt: "2026-12-31T00:12:00Z",
  creator: "sales", creatorName: "销售甲", mode: "external", route: "external",
  assignee: tracker.username, assigneeName: tracker.displayName, stage: "in_progress",
  lines: [{ pn: "OUT-002", description: "", qty: 3, fixed: 1, unfixed: 0 }],
  history: [],
};
const legacyUnstaffed: RepairOrder = {
  ...external, route: "assigned", stage: "needs_dispatch",
  assignee: "former", assigneeName: "原承办人",
};

function openPage(role: RepairRole, username: string, orders: RepairOrder[]) {
  api.getRepairSession.mockResolvedValue({
    username, displayName: username, roles: [role], technicians: [engineer],
    managers: [lead, alternate], trackers: [tracker, engineer],
  });
  api.listRepairOrders.mockResolvedValue(orders);
  render(<RepairOrdersPage />);
}

async function viewOrder(id: string) {
  fireEvent.click(await screen.findByRole("button", { name: id }));
  return within(await screen.findByRole("dialog"));
}

async function choose(name: RegExp, user: typeof lead) {
  const drawer = within(screen.getByRole("dialog"));
  fireEvent.mouseDown(drawer.getByRole("combobox", { name }));
  fireEvent.click(await screen.findByText(`${user.displayName}（${user.username}）`, {
    selector: ".ant-select-item-option-content",
  }));
}

describe("维修分库与实名派工", () => {
  beforeEach(() => {
    api.listRepairReturnCandidates.mockResolvedValue({ items: [], total: 0 });
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
  });

  it("空名单授权后刷新维修单，建单能选择新总管并提交", async () => {
    const session = { username: "sales", displayName: "销售甲", roles: ["sales"], technicians: [], trackers: [] };
    api.getRepairSession.mockResolvedValueOnce({ ...session, managers: [] });
    openPage("sales", "sales", []);
    const refresh = await screen.findByRole("button", { name: "刷新维修单" });
    expect(api.getRepairSession).toHaveBeenCalledTimes(1);
    api.getRepairSession.mockResolvedValue({ ...session, managers: [lead] });
    api.applyRepairAction.mockResolvedValue(internal);
    fireEvent.click(refresh);
    await waitFor(() => expect(api.getRepairSession).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole("button", { name: "创建维修单" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "创建维修单" }));
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.change(dialog.getByLabelText("备件 PN"), { target: { value: "IN-001" } });
    fireEvent.click(dialog.getByRole("radio", { name: "委内维修" }));
    await choose(/委内总管/, lead);
    fireEvent.click(dialog.getByRole("button", { name: "创建维修单" }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("sales", expect.objectContaining({
      type: "create", manager: lead.username, mode: "internal",
    }), undefined, expect.any(String)));
  });

  it("刷新维修单后不保留已撤权的总管和跟进人", async () => {
    openPage("sales", "sales", []);
    const refresh = await screen.findByRole("button", { name: "刷新维修单" });
    api.getRepairSession.mockResolvedValue({
      username: "sales", displayName: "销售甲", roles: ["sales"], technicians: [], managers: [], trackers: [],
    });
    fireEvent.click(refresh);
    await waitFor(() => expect(api.getRepairSession).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole("button", { name: "创建维修单" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "创建维修单" }));
    const dialog = within(await screen.findByRole("dialog"));
    for (const [mode, label] of [["委内维修", "委内总管"], ["委外维修", "委外跟进人"]]) {
      fireEvent.click(dialog.getByRole("radio", { name: mode }));
      expect(await dialog.findByText(new RegExp(`暂无可选的${label}`))).toBeTruthy();
    }
    expect(api.applyRepairAction).not.toHaveBeenCalled();
  });

  it.each([
    { roles: ["technician", "supervisor"], expected: "supervisor" },
    { roles: ["technician", "tracker"], expected: "technician" },
  ])("刷新维修单发现销售角色撤销，切换到 $expected 并以新角色重读订单", async ({ roles, expected }) => {
    openPage("sales", "sales", [internal]);
    expect(await screen.findByRole("button", { name: internal.id })).toBeTruthy();
    api.getRepairSession.mockResolvedValue({
      username: "sales", displayName: "销售甲", roles, technicians: [], managers: [], trackers: [],
    });
    api.listRepairOrders.mockResolvedValue([{ ...external, assignee: "sales" }]);
    fireEvent.click(screen.getByRole("button", { name: "刷新维修单" }));
    expect(await screen.findByRole("button", { name: external.id })).toBeTruthy();
    expect(api.listRepairOrders).toHaveBeenLastCalledWith(expected, expect.any(AbortSignal));
    expect(screen.queryByRole("button", { name: internal.id })).toBeNull();
    if (expected === "technician") expect(screen.queryByRole("button", { name: "创建维修单" })).toBeNull();
  });

  it("刷新维修单被拒绝时清除原列表与建单入口，不回读无权查询的旧单", async () => {
    openPage("sales", "sales", [internal]);
    expect(await screen.findByRole("button", { name: internal.id })).toBeTruthy();
    api.getRepairSession.mockRejectedValueOnce({ response: { status: 403, data: { detail: "无权访问检测与维修" } } });
    fireEvent.click(screen.getByRole("button", { name: "刷新维修单" }));
    expect(await screen.findByText(/无权访问检测与维修/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: internal.id })).toBeNull();
    expect(screen.queryByRole("button", { name: "创建维修单" })).toBeNull();
    expect(api.listRepairOrders).toHaveBeenCalledTimes(1);
  });

  it("销售从委内切到委外后仅提交跟进人，回读清除旧筛选，并定位第 21 张新单", async () => {
    openPage("sales", "sales", [internal]);
    const created = { ...external, lines: [{ ...external.lines[0], qty: 1, fixed: 0 }] };
    const newer = Array.from({ length: 20 }, (_, i) => ({ ...external, id: `WX-20261231-${120 - i}` }));
    api.applyRepairAction.mockImplementationOnce(async () => {
      api.listRepairOrders.mockResolvedValue([internal, ...newer, created]);
      return created;
    });
    fireEvent.click(await screen.findByRole("button", { name: /^委内库/ }));
    fireEvent.change(screen.getByLabelText("搜索维修单"), { target: { value: "IN-001" } });
    fireEvent.click(await screen.findByRole("button", { name: "创建维修单" }));
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.change(dialog.getByLabelText("备件 PN"), { target: { value: "OUT-002" } });
    fireEvent.click(dialog.getByRole("radio", { name: "委内维修" }));
    await choose(/委内总管/, lead);
    fireEvent.click(dialog.getByRole("radio", { name: "委外维修" }));
    expect(dialog.queryByRole("combobox", { name: /委内总管/ })).toBeNull();
    await choose(/委外跟进人/, tracker);
    fireEvent.click(dialog.getByRole("button", { name: "创建维修单" }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("sales", {
      type: "create", mode: "external", assignee: tracker.username, note: "",
      lines: [{ pn: "OUT-002", description: "", qty: 1 }],
    }, undefined, expect.any(String)));
    expect(await screen.findByRole("button", { name: created.id })).toBeTruthy();
    expect(screen.getByLabelText("搜索维修单")).toHaveValue("");
    expect(screen.queryByRole("button", { name: newer[0].id })).toBeNull();
    expect(screen.getByRole("button", { name: /^委外库/ })).toHaveAttribute("aria-pressed", "true");
    expect(api.listRepairReturnCandidates).not.toHaveBeenCalled();
  });

  it("总池按实际维修方式分库，独立查找两库的单据", async () => {
    openPage("supervisor", "supervisor", [internal, external]);
    const internalFilter = await screen.findByRole("button", { name: /^委内库/ });
    expect(internalFilter).toHaveAccessibleName(/委内库.*1 单.*待派 1 单.*待处理 5 件/);
    expect(screen.getByRole("button", { name: /^委外库/ })).toHaveAccessibleName(/待派 0 单.*待处理 2 件/);
    fireEvent.click(internalFilter);
    expect(screen.getByRole("button", { name: internal.id })).toBeTruthy();
    expect(screen.queryByRole("button", { name: external.id })).toBeNull();
    expect(screen.getByRole("row", { name: /委内甲/ })).toHaveTextContent("待派工程师");
    fireEvent.click(screen.getByRole("button", { name: /^委外库/ }));
    expect(screen.getByRole("button", { name: external.id })).toBeTruthy();
    expect(screen.queryByRole("button", { name: internal.id })).toBeNull();
    expect(screen.getByRole("row", { name: /跟进丙/ })).toHaveTextContent("维修中");
  });

  it("分析按当前库统计各阶段，待派、二修缺岗、已派和旧公共池不混计", async () => {
    const retry: RepairOrder = {
      ...internal, id: "WX-20261231-003", manager: null, managerName: null,
      stage: "needs_dispatch", repairSource: { orderId: internal.id, line: 0 },
    };
    const legacy: RepairOrder = {
      ...internal, id: "WX-20261231-004", mode: "external", route: "pool",
      manager: null, managerName: null, stage: "pool",
    };
    openPage("supervisor", "supervisor", [internal, external, retry, legacy]);
    fireEvent.click(await screen.findByRole("tab", { name: "分析" }));
    fireEvent.click(await screen.findByRole("button", { name: /^委外库/ }));
    expect(screen.getByRole("button", { name: "查看待领取的 1 张维修单" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "查看维修中的 1 张维修单" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: /^委内库/ }));
    expect(screen.getByRole("button", { name: "查看待补派的 1 张维修单" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "查看维修中的 0 张维修单" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "查看待领取的 0 张维修单" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "查看待派工程师的 1 张维修单" }));
    const drawer = within(await screen.findByRole("dialog"));
    expect(drawer.getByRole("button", { name: internal.id })).toBeTruthy();
    expect(drawer.queryByRole("button", { name: retry.id })).toBeNull();
  });

  it("旧公共池仍能自领，已指派的旧单继续出现在本人任务", async () => {
    const oldPool: RepairOrder = {
      ...internal, route: "pool", manager: null, managerName: null, stage: "pool",
    };
    const inFlight: RepairOrder = {
      ...external, route: "assigned", assignee: engineer.username, assigneeName: engineer.displayName,
    };
    openPage("technician", engineer.username, [oldPool, inFlight]);
    api.applyRepairAction.mockImplementationOnce(async () => {
      const claimed: RepairOrder = {
        ...oldPool, route: "claimed", stage: "in_progress", version: 8, assignee: engineer.username,
      };
      api.listRepairOrders.mockResolvedValue([claimed, inFlight]);
      return claimed;
    });
    fireEvent.click(await screen.findByRole("button", { name: /^公共池/ }));
    expect(screen.queryByRole("button", { name: inFlight.id })).toBeNull();
    expect(screen.getByRole("button", { name: oldPool.id })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "领取任务" }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("technician", {
      type: "claim", id: oldPool.id,
    }, oldPool.version, expect.any(String)));
    expect(await screen.findByRole("button", { name: inFlight.id })).toBeTruthy();
    expect(screen.getByRole("button", { name: oldPool.id })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "领取任务" })).toBeNull();
  });

  it.each([false, true])("委内总管派发本人任务，退回状态 %s，派工不覆盖既有结果", async returned => {
    const task: RepairOrder = {
      ...internal, returned, stage: returned ? "returned" : "awaiting_engineer",
      lines: [{ ...internal.lines[0], fixed: returned ? 2 : 0 }],
    };
    openPage("manager", lead.username, [task]);
    api.applyRepairAction.mockImplementationOnce(async () => {
      const assigned: RepairOrder = {
        ...task, version: 8, assignee: engineer.username, assigneeName: engineer.displayName,
        stage: "in_progress", returned: false,
      };
      api.listRepairOrders.mockResolvedValue([assigned]);
      return assigned;
    });
    fireEvent.click(await screen.findByRole("tab", { name: "我的任务" }));
    const drawer = await viewOrder(task.id);
    expect(drawer.queryByRole("button", { name: /领取任务|登记维修结果|编辑维修单/ })).toBeNull();
    expect(drawer.getByText(returned ? /待处理 3 件/ : /待处理 5 件/)).toBeTruthy();
    await choose(/维修工程师/, engineer);
    fireEvent.click(drawer.getByRole("button", { name: returned ? "重新分配任务" : "分配任务" }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("manager", {
      type: "assign", id: task.id, assignee: engineer.username,
    }, task.version, expect.any(String)));
  });

  it.each([false, true])("主管能更换总管或补派二修缺岗，不能直派工程师，二修 %s", async retry => {
    const task: RepairOrder = retry ? {
      ...internal, stage: "needs_dispatch", manager: null, managerName: null,
      repairSource: { orderId: "WX-20261230-001", line: 1 },
    } : internal;
    openPage("supervisor", "supervisor", [task]);
    api.applyRepairAction.mockResolvedValue({
      ...task, stage: "awaiting_engineer", version: 8, manager: alternate.username, managerName: alternate.displayName,
    });
    const drawer = await viewOrder(task.id);
    if (retry) expect(drawer.getByText(/WX-20261230-001.*第 2 条/)).toBeTruthy();
    expect(drawer.queryByRole("combobox", { name: /工程师|维修人员/ })).toBeNull();
    await choose(/委内总管/, alternate);
    fireEvent.click(drawer.getByRole("button", { name: retry ? "分配总管" : "更换总管" }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("supervisor", {
      type: "dispatch", id: internal.id, manager: alternate.username,
    }, internal.version, expect.any(String)));
  });

  it("委外退回建单人后可重新指定跟进人", async () => {
    const returned: RepairOrder = {
      ...external, stage: "returned", returned: true, assignee: null, assigneeName: null,
    };
    openPage("sales", "sales", [returned]);
    api.applyRepairAction.mockResolvedValue({ ...external, version: 5 });
    const drawer = await viewOrder(returned.id);
    await choose(/委外跟进人/, tracker);
    fireEvent.click(drawer.getByRole("button", { name: "重新分配任务" }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("sales", {
      type: "assign", id: returned.id, assignee: tracker.username,
    }, returned.version, expect.any(String)));
  });

  it("维修主管的待分配包括二修缺岗、委外与旧单退回，委内工程师退回只交给总管", async () => {
    const retry: RepairOrder = {
      ...internal, id: "WX-20261231-003", manager: null, managerName: null,
      stage: "needs_dispatch", repairSource: { orderId: internal.id, line: 0 },
    };
    const returned: RepairOrder = {
      ...external, stage: "returned", returned: true, assignee: null, assigneeName: null,
    };
    const old: RepairOrder = { ...returned, id: "WX-20261231-004", route: "assigned" };
    openPage("supervisor", "supervisor", [retry, returned, old, { ...internal, stage: "returned", returned: true }]);
    fireEvent.click(await screen.findByRole("tab", { name: "我的任务" }));
    expect(await screen.findByRole("button", { name: "待我分配 3" })).toHaveAttribute("aria-pressed", "true");
    for (const visible of [retry, returned, old]) {
      expect(screen.getByRole("button", { name: visible.id })).toBeTruthy();
    }
    expect(screen.queryByRole("button", { name: internal.id })).toBeNull();
  });

  it.each([tracker, engineer])("旧单补派由主管更正承接人，保留部分结果，委外可选 $displayName", async candidate => {
    openPage("supervisor", "supervisor", [legacyUnstaffed]);
    api.applyRepairAction.mockResolvedValue({ ...legacyUnstaffed, version: 5, assignee: candidate.username });
    fireEvent.click(await screen.findByRole("tab", { name: "我的任务" }));
    const row = within(await screen.findByRole("row", { name: /待补派/ }));
    expect(row.getByText("维修主管")).toBeTruthy();
    fireEvent.click(row.getByRole("button", { name: "改派承接人" }));
    const editor = within(await screen.findByRole("dialog"));
    await choose(/编辑承接人/, candidate);
    fireEvent.click(editor.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("supervisor", expect.objectContaining({
      type: "edit", id: legacyUnstaffed.id, mode: "external", assignee: candidate.username,
      lines: [expect.objectContaining({ qty: 3, fixed: 1, unfixed: 0 })],
    }), legacyUnstaffed.version, expect.any(String)));
  });

  it("旧单补派只归维修主管，建单人仍可查本人单但不显示分配入口", async () => {
    openPage("sales", "sales", [legacyUnstaffed]);
    const row = within(await screen.findByRole("row", { name: /待补派/ }));
    expect(row.getByText("维修主管")).toBeTruthy();
    expect(row.queryByRole("button", { name: /分配|改派/ })).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "我的任务" }));
    fireEvent.click(screen.getByRole("button", { name: "待我分配 0" }));
    expect(screen.queryByRole("button", { name: legacyUnstaffed.id })).toBeNull();
  });

  it("旧单补派可从详情更正，改为委内后不允许沿用只有委外权限的人员", async () => {
    openPage("supervisor", "supervisor", [legacyUnstaffed]);
    const drawer = await viewOrder(legacyUnstaffed.id);
    expect(drawer.getByText(/已无法接单.*维修主管/)).toBeTruthy();
    fireEvent.click(drawer.getByRole("button", { name: "编辑维修单" }));
    const assignee = await screen.findByRole("combobox", { name: "编辑承接人" });
    const editor = within(assignee.closest<HTMLElement>('[role="dialog"]')!);
    fireEvent.mouseDown(assignee);
    fireEvent.click(await screen.findByText("跟进丙（tracker）", { selector: ".ant-select-item-option-content" }));
    fireEvent.click(editor.getByRole("radio", { name: "委内" }));
    expect(editor.getByRole("button", { name: "保存修改" })).toBeDisabled();
    expect(api.applyRepairAction).not.toHaveBeenCalled();
    fireEvent.mouseDown(editor.getByRole("combobox", { name: "编辑承接人" }));
    fireEvent.click(await screen.findByText("工程师乙（eng）", { selector: ".ant-select-item-option-content" }));
    expect(editor.getByRole("button", { name: "保存修改" })).toBeEnabled();
  });

  it("旧单补派委外退回后主管可选跟进人重新派发", async () => {
    const returned: RepairOrder = {
      ...legacyUnstaffed, stage: "returned", returned: true, assignee: null, assigneeName: null,
    };
    openPage("supervisor", "supervisor", [returned]);
    api.applyRepairAction.mockResolvedValue({ ...returned, version: 5, assignee: tracker.username });
    const drawer = await viewOrder(returned.id);
    await choose(/委外跟进人/, tracker);
    fireEvent.click(drawer.getByRole("button", { name: "重新分配任务" }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("supervisor", {
      type: "assign", id: returned.id, assignee: tracker.username,
    }, returned.version, expect.any(String)));
  });

  it("跟进人可以登记剩余件数，修好和没修好的合计仍受任务剩余量限制", async () => {
    openPage("tracker", tracker.username, [external]);
    api.applyRepairAction.mockResolvedValue({ ...external, version: 5 });
    fireEvent.click(await screen.findByRole("tab", { name: "我的任务" }));
    const drawer = await viewOrder(external.id);
    const fixed = drawer.getByRole("spinbutton", { name: "本次修好数量" });
    const unfixed = drawer.getByRole("spinbutton", { name: "本次没修好数量" });
    const save = drawer.getByRole("button", { name: "登记维修结果" });
    fireEvent.change(fixed, { target: { value: "2" } });
    fireEvent.change(unfixed, { target: { value: "1" } });
    expect(save).toBeDisabled();
    fireEvent.change(fixed, { target: { value: "1" } });
    fireEvent.click(save);
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("tracker", {
      type: "result", id: external.id, line: 0, fixed: 1, unfixed: 1,
    }, external.version, expect.any(String)));
  });

  it.each([
    { role: "technician", username: engineer.username, owner: "委内总管", task: {
      ...internal, stage: "in_progress", assignee: engineer.username, assigneeName: engineer.displayName,
    } },
    { role: "tracker", username: tracker.username, owner: "建单人", task: external },
  ] as const)("$role 退回时说明剩余任务交给$owner，提交当前版本", async ({ role, username, owner, task }) => {
    openPage(role, username, [task]);
    api.applyRepairAction.mockResolvedValue({ id: task.id, version: task.version + 1, lines: [] });
    fireEvent.click(await screen.findByRole("tab", { name: "我的任务" }));
    const drawer = await viewOrder(task.id);
    fireEvent.click(drawer.getByRole("button", { name: new RegExp(`退回${owner}`) }));
    expect(api.applyRepairAction).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: `确认退回${owner}` }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith(role, {
      type: "return", id: task.id,
    }, task.version, expect.any(String)));
  });

  it("列表版本冲突时同序号换了 PN，不可拿旧行的修好件数直接提交", async () => {
    const task: RepairOrder = {
      ...internal, stage: "in_progress", assignee: engineer.username, assigneeName: engineer.displayName,
      lines: [...internal.lines, { ...internal.lines[0], pn: "IN-NEW" }],
    };
    const latest = { ...task, version: 8, lines: [task.lines[1]] };
    openPage("technician", engineer.username, [task]);
    api.applyRepairAction.mockImplementationOnce(async () => {
      api.listRepairOrders.mockResolvedValue([latest]);
      throw { response: { status: 409, data: { detail: "维修单已变化，请刷新后重试" } } };
    });
    fireEvent.click(await screen.findByRole("tab", { name: "我的任务" }));
    const drawer = await viewOrder(task.id);
    const old = within(drawer.getByRole("region", { name: "任务条 1 IN-001" }));
    fireEvent.change(old.getByRole("spinbutton", { name: "本次修好数量" }), { target: { value: "2" } });
    fireEvent.click(old.getByRole("button", { name: "登记维修结果" }));
    const next = within(await screen.findByRole("region", { name: "任务条 1 IN-NEW" }));
    expect(next.getByRole("spinbutton", { name: "本次修好数量" })).not.toHaveValue("2");
    expect(next.getByRole("button", { name: "登记维修结果" })).toBeDisabled();
    expect(api.applyRepairAction).toHaveBeenCalledTimes(1);
  });

  it("主管调整委内任务量时不能用更正修改派工、维修方式或抢填首笔结果", async () => {
    const task: RepairOrder = {
      ...internal, lines: [{ ...internal.lines[0], sourceReceiptId: "old-source", sourceVersion: 3 }],
    };
    openPage("supervisor", "supervisor", [task]);
    api.applyRepairAction.mockResolvedValue({ ...task, version: 8 });
    fireEvent.click(await screen.findByRole("button", { name: /^编\s*辑$/ }));
    const editor = within(await screen.findByRole("dialog"));
    expect(editor.queryByRole("combobox", { name: "编辑承接人" })).toBeNull();
    expect(editor.queryByRole("radio", { name: /委外/ })).toBeNull();
    for (const kind of ["修好", "没修好"]) {
      const result = editor.queryByRole("spinbutton", { name: `第 1 条${kind}` });
      if (result) expect(result).toBeDisabled();
    }
    fireEvent.change(editor.getByRole("spinbutton", { name: "第 1 条任务数量" }), { target: { value: "8" } });
    fireEvent.click(editor.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(api.applyRepairAction).toHaveBeenCalledWith("supervisor", expect.objectContaining({
      type: "edit", id: task.id, mode: "internal",
      lines: [expect.objectContaining({ qty: 8, fixed: 0, unfixed: 0, sourceReceiptId: "old-source", sourceVersion: 3 })],
    }), task.version, expect.any(String)));
  });
});
