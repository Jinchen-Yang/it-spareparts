import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "../../../test/antdRender";
import type { RepairOrder } from "../../../api/inspectionRepair";
import { SupervisorOrderEditor } from "../repairOrders/SupervisorOrderEditor";

vi.mock("../../../api/search", () => ({ suggestParts: async () => [] }));

const pending: RepairOrder = {
  id: "WX-20261230-001", version: 4, createdAt: "2026-12-30T09:20:00Z",
  creator: "legacy", mode: "external", route: "assigned",
  assignee: "former", assigneeName: "原承办人", stage: "pending_disposition",
  lines: [{ pn: "OLD", description: "", qty: 2, fixed: 0, unfixed: 2 }], history: [],
};

async function edit(order: RepairOrder) {
  const onAction = vi.fn().mockResolvedValue(true);
  render(<SupervisorOrderEditor order={order} technicians={[{ username: "other", displayName: "接续人" }]}
    busy={false} onAction={onAction} onClose={vi.fn()} onRefresh={vi.fn()} />);
  return { editor: within(await screen.findByRole("dialog")), onAction };
}

describe("历史单更正", () => {
  afterEach(cleanup);

  it.each(["pending_disposition", "completed"] as const)("全部出结果后保留承办人，仍能改备注（%s）", async stage => {
    const order: RepairOrder = stage === "completed" ? {
      ...pending, stage, lines: [{ ...pending.lines[0], dispositions: [{ kind: "company", result: "unfixed", qty: 2 }] }],
    } : pending;
    const { editor, onAction } = await edit(order);
    expect(editor.queryByRole("combobox", { name: "编辑承接人" })).toBeNull();
    expect(editor.getByDisplayValue("原承办人")).toHaveAttribute("readonly");
    expect(editor.queryByText(/请改派其他人员/)).toBeNull();
    fireEvent.change(editor.getByRole("textbox", { name: "备注" }), { target: { value: "补充备注" } });
    fireEvent.click(editor.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(onAction).toHaveBeenCalledTimes(1));
    expect(onAction.mock.calls[0][0]).toMatchObject({ type: "edit", note: "补充备注", assignee: "former" });
  });

  it("更正后没有待办余量时，不连同更正操作改派", async () => {
    const { editor, onAction } = await edit({
      ...pending, stage: "needs_dispatch", lines: [{ ...pending.lines[0], unfixed: 1 }],
    });
    fireEvent.mouseDown(editor.getByRole("combobox", { name: "编辑承接人" }));
    fireEvent.click(await screen.findByText("接续人（other）", { selector: ".ant-select-item-option-content" }));
    fireEvent.change(editor.getByRole("spinbutton", { name: "第 1 条没修好" }), { target: { value: "2" } });
    fireEvent.click(editor.getByRole("button", { name: "保存修改" }));
    expect(await editor.findByText(/已登记全部结果/)).toBeTruthy();
    expect(onAction).not.toHaveBeenCalled();
    // 离岗的原承接人已不在下拉菜单里，仍可撤销本次改派并保留其他更正。
    fireEvent.click(editor.getByRole("button", { name: "保留原承接人" }));
    fireEvent.click(editor.getByRole("button", { name: "保存修改" }));
    await waitFor(() => expect(onAction).toHaveBeenCalledWith(expect.objectContaining({
      assignee: "former", lines: [expect.objectContaining({ unfixed: 2 })],
    }), pending.version));
  });
});
