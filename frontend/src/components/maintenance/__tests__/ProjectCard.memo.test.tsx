import { fireEvent, screen } from "../../../test/antdRender";
import { expect, it, vi } from "vitest";
import {
  getBoardProjects, page, renderPage, row, searchBoardProjects,
} from "../../../pages/maintenance/__tests__/MaintenanceHomePage.fixtures";

const probe = vi.hoisted(() => vi.fn());
vi.mock("../MaintenanceQuantityProgress", () => ({
  default: () => { probe(); return null; },
}));

it("项目墙输入草稿不重绘已有卡片，提交后同一项目仍显示最新数据", async () => {
  getBoardProjects.mockResolvedValue(page([row("p1", "原项目")]));
  searchBoardProjects.mockResolvedValue(page([row("p1", "新项目")]));
  renderPage();
  await screen.findByText("原项目");
  const box = screen.getByLabelText("项目关键词");
  const baseline = probe.mock.calls.length;
  expect(baseline).toBeGreaterThan(0);
  for (const text of ["a", "ab", "abc"]) {
    fireEvent.change(box, { target: { value: text } });
    expect(box).toHaveValue(text);
  }
  expect(probe).toHaveBeenCalledTimes(baseline);
  expect(getBoardProjects).toHaveBeenCalledTimes(1);
  expect(searchBoardProjects).not.toHaveBeenCalled();

  fireEvent.keyDown(box, { key: "Enter", code: "Enter", keyCode: 13 });
  expect(await screen.findByText("新项目")).toBeInTheDocument();
  expect(searchBoardProjects).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("原项目")).toBeNull();
});
