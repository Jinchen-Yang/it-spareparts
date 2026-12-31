import { afterEach, expect, it, vi } from "vitest";
import { cleanupAntd, fireEvent, render, screen, waitFor, within } from "../../../test/antdRender";
import type { RepairOrder } from "../../../api/inspectionRepair";
import RepairOrdersPage from "../RepairOrdersPage";

const api = vi.hoisted(() => ({
  getRepairSession: vi.fn(), listRepairOrders: vi.fn(), applyRepairAction: vi.fn(),
}));
vi.mock("../../../api/inspectionRepair", () => api);

afterEach(async () => { await cleanupAntd(); vi.resetAllMocks(); });

const line = { pn: "PN-A", description: "同一备件", qty: 5, fixed: 0, unfixed: 0 };
const order: RepairOrder = {
  id: "WX-TEST", version: 1, creator: "sales", assignee: "engineer",
  mode: "internal", route: "managed", manager: "lead",
  createdAt: "2026-12-31T00:00:00Z", history: [],
  lines: [{ ...line, lineIndex: 0 }, { ...line, lineIndex: 1 }],
};

async function openOrder(start: RepairOrder, role = "technician") {
  api.getRepairSession.mockResolvedValue({ username: "engineer", roles: [role], technicians: [] });
  api.listRepairOrders.mockResolvedValueOnce([start]);
  render(<RepairOrdersPage />);
  fireEvent.click(await screen.findByRole("button", { name: start.id }));
  return within(await screen.findByRole("dialog"));
}

const saved = { ...order, version: 2, lines: [{ ...order.lines[0], fixed: 1 }, order.lines[1]] };
const fixedName = { name: "本次修好数量" };
function fill(input: HTMLElement, value: string) {
  fireEvent.change(input, { target: { value } });
  fireEvent.blur(input);
}

it.each([false, true])("登记结果成功后保留同 PN 另一行未提交的数字，下一次使用新版本（重试确认 %s）", async retry => {
  const drawer = await openOrder(order);
  if (retry) api.applyRepairAction.mockRejectedValueOnce({ response: { status: 503 } });
  const end = { ...saved, version: 3, lines: [saved.lines[0], { ...saved.lines[1], fixed: 3 }] };
  api.applyRepairAction.mockResolvedValueOnce(saved).mockResolvedValueOnce(end);
  api.listRepairOrders.mockResolvedValueOnce([saved]).mockResolvedValue([end]);
  const inputs = drawer.getAllByRole("spinbutton", fixedName);
  fill(inputs[0], "1");
  fill(inputs[1], "3");
  fireEvent.click(drawer.getAllByRole("button", { name: "登记维修结果" })[0]);
  if (retry) {
    fireEvent.click(await screen.findByRole("button", { name: "重试确认" }));
    await waitFor(() => expect(api.applyRepairAction.mock.calls[1]).toEqual(api.applyRepairAction.mock.calls[0]));
  }
  await screen.findByText("已登记维修结果");
  const after = drawer.getAllByRole("spinbutton", fixedName);
  expect(after[0]).toHaveValue("");
  expect(after[1]).toHaveValue("3");
  fireEvent.click(drawer.getAllByRole("button", { name: "登记维修结果" })[1]);
  expect(api.applyRepairAction).toHaveBeenLastCalledWith("technician",
    { type: "result", id: order.id, line: 1, fixed: 3, unfixed: 0 }, 2, expect.any(String));
});

it("去向管理员处理后首条消失，保留原行号和同一任务另一类结果的草稿", async () => {
  const first = { ...line, lineIndex: 3, qty: 1, fixed: 1 };
  const second = { ...line, lineIndex: 8, fixed: 2, unfixed: 3 };
  const start = { ...order, lines: [first, second] };
  const next = { ...start, version: 2, lines: [second] };
  const end = { ...next, version: 3, lines: [{ ...second, qty: 4, fixed: 1 }] };
  api.applyRepairAction.mockResolvedValueOnce(next).mockResolvedValueOnce(end);
  const drawer = await openOrder(start, "admin");
  api.listRepairOrders.mockResolvedValueOnce([next]).mockResolvedValue([end]);
  const shops = drawer.getAllByRole("combobox");
  const numbers = drawer.getAllByRole("spinbutton");
  for (const [index, input] of shops.entries()) {
    fireEvent.mouseDown(input);
    const choices = await screen.findAllByText("电商", { selector: ".ant-select-item-option-content" });
    fireEvent.click(choices[choices.length - 1]);
    fill(numbers[index], index === 2 ? "2" : "1");
  }
  fireEvent.click(drawer.getAllByRole("button", { name: "登记去向" })[0]);
  await drawer.findByText("共 1 条");
  const buttons = drawer.getAllByRole("button", { name: "登记去向" });
  expect(buttons[0]).toBeEnabled();
  fireEvent.click(buttons[0]);
  await waitFor(() => expect(api.applyRepairAction).toHaveBeenLastCalledWith("admin", {
    type: "dispose", id: order.id, line: 8, result: "fixed", kind: "shop", qty: 1,
  }, 2, expect.any(String)));
  await drawer.findByText("修好 · 待分 1 件");
  expect(drawer.getByRole("spinbutton", { name: "修好件去向数量" })).toHaveValue("");
  expect(drawer.getByRole("spinbutton", { name: "没修好件去向数量" })).toHaveValue("2");
  expect(drawer.getAllByRole("button", { name: "登记去向" })[1]).toBeEnabled();
});

it.each(["版本冲突", "回读跳版", "回读行不匹配"])("%s时清空旧行草稿并说明原因", async scenario => {
  const drawer = await openOrder(order);
  const changed = scenario === "回读行不匹配"
    ? { ...saved, lines: [saved.lines[0], { ...saved.lines[1], pn: "PN-B" }] }
    : { ...saved, version: 3 };
  api.listRepairOrders.mockResolvedValue([changed]);
  if (scenario === "版本冲突") api.applyRepairAction.mockRejectedValueOnce({
    response: { status: 409, data: { detail: "维修单已变化" } },
  });
  else api.applyRepairAction.mockResolvedValueOnce(saved);
  const inputs = drawer.getAllByRole("spinbutton", fixedName);
  fill(inputs[0], "1");
  fill(inputs[1], "3");
  fireEvent.click(drawer.getAllByRole("button", { name: "登记维修结果" })[0]);
  expect(await screen.findByText(/未提交.*已清空/)).toBeInTheDocument();
  expect(drawer.getAllByRole("spinbutton", fixedName)[1]).toHaveValue("");
  expect(api.applyRepairAction).toHaveBeenCalledTimes(1);
});


it("结果登记成功但回读失败时，详情内提示已清空并只允许重读", async () => {
  const drawer = await openOrder(order);
  api.applyRepairAction.mockResolvedValueOnce(saved);
  api.listRepairOrders.mockRejectedValueOnce(new Error()).mockResolvedValueOnce([saved]);
  const inputs = drawer.getAllByRole("spinbutton", fixedName);
  fill(inputs[0], "1");
  fill(inputs[1], "3");
  fireEvent.click(drawer.getAllByRole("button", { name: "登记维修结果" })[0]);
  await drawer.findByText(/未提交.*已清空/);
  expect(drawer.getAllByRole("spinbutton", fixedName)[1]).toBeDisabled();
  fireEvent.click(drawer.getByRole("button", { name: "重新加载人员和维修单" }));
  await waitFor(() => expect(drawer.getAllByRole("spinbutton", fixedName)[1]).toBeEnabled());
  expect(drawer.getAllByRole("spinbutton", fixedName)[1]).toHaveValue("");
  expect(api.applyRepairAction).toHaveBeenCalledTimes(1);
});
