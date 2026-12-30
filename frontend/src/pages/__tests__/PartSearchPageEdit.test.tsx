import {
  fetchOverview, masterCategories, masterEdit, deferred, item, ovFix, editorState, curLoc, nav, clickAndFlush, renderAt,
} from "./PartSearchPage.fixtures";
import { renderWithoutMotion as render } from "../../test/antdRender";
import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import InlinePartEditModal from "../../components/parts/InlinePartEditModal";

describe("通用号 PN 查看与详情编辑", () => {
  const parentWithSubstitute = {
    ...ovFix(),
    substitutes: [{
      pn_std: "SUB-001", description: "旧描述", source: "manual", relation: "互替",
      via: null, stock_qty: 3,
    }],
  };
  const targetOverview = {
    ...ovFix(99, "SUB-001"),
    part: {
      ...ovFix(99, "SUB-001").part,
      description: "目标型号描述",
      category_major: "服务器配件",
      category_minor: "磁盘",
    },
  };

  it("管理员点击通用号 PN 只进入目标型号，修改入口位于目标详情的描述旁", async () => {
    fetchOverview.mockImplementation(async (key: any) =>
      key.pn_std === "SUB-001" ? targetOverview : parentWithSubstitute);

    renderAt("/parts?part_id=42");
    const viewButton = await screen.findByRole("button", { name: "查看型号 SUB-001" });
    expect(screen.queryByRole("button", { name: "编辑备件 SUB-001" })).toBeNull();
    await clickAndFlush(viewButton);

    await waitFor(() => expect(fetchOverview).toHaveBeenCalledWith({ pn_std: "SUB-001" }));
    await waitFor(() => expect(curLoc.search).toContain("part_id=99"));
    expect(await screen.findByText("目标型号描述")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "修改型号 SUB-001 的描述和品类" })).toBeInTheDocument();
    expect(screen.queryByText("就地编辑备件 SUB-001")).toBeNull();
    expect(masterEdit).not.toHaveBeenCalled();
  });

  it("有主数据权限的人从详情描述旁修改，保存后刷新当前型号而不跳回父型号", async () => {
    fetchOverview.mockImplementation(async (key: any) =>
      key.pn_std === "SUB-001" ? targetOverview : parentWithSubstitute);
    masterCategories.mockResolvedValue({
      data: {
        categories: [{ code: "01", name: "存储设备", children: [{ code: "0101", name: "硬盘" }] }],
      },
    });
    masterEdit.mockResolvedValue({
      data: {
        id: 99, pn_std: "SUB-001",
        updated: ["description", "category_major", "category_minor"],
        locked_fields: ["description", "category_major", "category_minor"],
      },
    });

    renderAt("/parts?part_id=42");
    const viewButton = await screen.findByRole("button", { name: "查看型号 SUB-001" });
    expect(viewButton.closest(".ant-table")).toHaveClass("ant-table-scroll-horizontal");
    expect(within(screen.getByRole("region", { name: "更多价格统计" })).getByText("平均销售价"))
      .toBeVisible();
    expect(viewButton).toHaveAttribute("type", "button");
    viewButton.focus();
    expect(viewButton).toHaveFocus();
    await clickAndFlush(viewButton);

    await waitFor(() => expect(curLoc.search).toContain("part_id=99"));
    const editButton = await screen.findByRole("button", { name: "修改型号 SUB-001 的描述和品类" });
    expect(editButton).toHaveAttribute("type", "button");
    editButton.focus();
    expect(editButton).toHaveFocus();
    fireEvent.click(editButton);

    await screen.findByText("就地编辑备件 SUB-001");
    await waitFor(() => expect(fetchOverview).toHaveBeenCalledWith({ pn_std: "SUB-001" }));
    fireEvent.change(screen.getByLabelText("描述"), { target: { value: "新描述：2TB SAS 企业盘" } });

    fireEvent.mouseDown(within(screen.getByRole("dialog")).getByLabelText("一级品类"));
    await screen.findByRole("option", { name: "存储设备" });
    const majorOption = screen.getAllByText("存储设备")
      .find((node) => node.closest(".ant-select-item-option"));
    fireEvent.click(majorOption!.closest(".ant-select-item-option")!);
    fireEvent.mouseDown(within(screen.getByRole("dialog")).getByLabelText("二级品类"));
    await screen.findByRole("option", { name: "硬盘" });
    const minorOption = screen.getAllByText("硬盘")
      .find((node) => node.closest(".ant-select-item-option"));
    fireEvent.click(minorOption!.closest(".ant-select-item-option")!);
    fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));

    await waitFor(() => expect(masterEdit).toHaveBeenCalledWith({
      part_id: 99,
      pn_std: "SUB-001",
      base_snapshot: editorState(targetOverview.part),
      description: "新描述：2TB SAS 企业盘",
      category_major: "存储设备",
      category_minor: "硬盘",
    }, "admin-token"));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "就地编辑备件 SUB-001" })).toBeNull());
    expect(curLoc.search).toContain("part_id=99");
    expect(curLoc.search).not.toContain("pn=SUB-001");
    expect(fetchOverview.mock.calls.filter(([key]) => key.part_id === 99)).toHaveLength(1);
  });

  it("采购账号有主数据编辑权限时，在详情描述旁看到同一修改入口", async () => {
    localStorage.setItem("role", "purchaser");
    localStorage.setItem("permissions", JSON.stringify({ page_master_data: true }));
    fetchOverview.mockImplementation(async (key: any) =>
      key.pn_std === "SUB-001" ? targetOverview : parentWithSubstitute);

    renderAt("/parts?part_id=42");
    const viewButton = await screen.findByRole("button", { name: "查看型号 SUB-001" });
    expect(screen.queryByRole("button", { name: "编辑备件 SUB-001" })).toBeNull();
    await clickAndFlush(viewButton);

    await waitFor(() => expect(fetchOverview).toHaveBeenCalledWith({ pn_std: "SUB-001" }));
    await waitFor(() => expect(curLoc.search).toContain("part_id=99"));
    expect(screen.getByRole("button", { name: "修改型号 SUB-001 的描述和品类" })).toBeInTheDocument();
    expect(screen.queryByText("就地编辑备件 SUB-001")).toBeNull();
    expect(masterEdit).not.toHaveBeenCalled();
  });

  it("没有主数据编辑权限的人可查看型号，但详情描述旁没有修改入口", async () => {
    localStorage.setItem("role", "sales");
    localStorage.setItem("permissions", JSON.stringify({ page_master_data: false }));
    fetchOverview.mockImplementation(async (key: any) =>
      key.pn_std === "SUB-001" ? targetOverview : parentWithSubstitute);

    renderAt("/parts?part_id=42");
    await clickAndFlush(await screen.findByRole("button", { name: "查看型号 SUB-001" }));

    await waitFor(() => expect(curLoc.search).toContain("part_id=99"));
    expect(await screen.findByText("目标型号描述")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "修改型号 SUB-001 的描述和品类" })).toBeNull();
  });

  it("当前登录周期无主数据权限时，篡改 localStorage 后重渲染也不会点亮修改入口", async () => {
    localStorage.setItem("role", "sales");
    localStorage.setItem("permissions", JSON.stringify({ page_master_data: false }));
    fetchOverview.mockResolvedValue(targetOverview);

    renderAt("/parts?part_id=99");
    expect(await screen.findByText("目标型号描述")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "修改型号 SUB-001 的描述和品类" })).toBeNull();

    localStorage.setItem("permissions", JSON.stringify({ page_master_data: true }));
    fireEvent.change(screen.getByPlaceholderText(/输入型号/), {
      target: { value: "触发无关重渲染" },
    });

    expect(screen.queryByRole("button", { name: "修改型号 SUB-001 的描述和品类" })).toBeNull();
  });

  it("没有主数据编辑权限时，即使父级误传可编辑也不会加载或提交", () => {
    localStorage.setItem("role", "purchaser");
    localStorage.setItem("permissions", JSON.stringify({ page_master_data: false }));

    render(
      <InlinePartEditModal
        open
        canEdit
        contextKey="parent-42"
        pn="SUB-001"
        onClose={vi.fn()}
        onSaved={vi.fn()}
      />,
    );

    expect(screen.queryByRole("dialog", { name: "就地编辑备件 SUB-001" })).toBeNull();
    expect(fetchOverview).not.toHaveBeenCalled();
    expect(masterCategories).not.toHaveBeenCalled();
    expect(masterEdit).not.toHaveBeenCalled();
  });

  it("编辑器打开后 token 先切换，role 尚未更新时保存仍会失败关闭", async () => {
    fetchOverview.mockResolvedValue(targetOverview);

    render(
      <InlinePartEditModal
        open
        canEdit
        contextKey="parent-42"
        pn="SUB-001"
        onClose={vi.fn()}
        onSaved={vi.fn()}
      />,
    );

    await screen.findByDisplayValue("目标型号描述");
    fireEvent.change(screen.getByLabelText("描述"), { target: { value: "不应提交" } });
    localStorage.setItem("token", "purchaser-token");
    fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));

    expect(masterEdit).not.toHaveBeenCalled();
  });

  it("旧型号保存迟到时，不会关闭或刷新后来打开的编辑会话", async () => {
    const delayedSave = deferred<{ data: {
      id: number; pn_std: string; updated: string[]; locked_fields: string[];
    } }>();
    const secondOverview = {
      ...ovFix(100, "SUB-002"),
      part: {
        ...ovFix(100, "SUB-002").part,
        description: "第二型号描述",
        category_major: "服务器配件",
        category_minor: "磁盘",
      },
    };
    fetchOverview.mockImplementation(async (key: any) =>
      key.pn_std === "SUB-002" ? secondOverview : targetOverview);
    masterEdit.mockReturnValueOnce(delayedSave.promise);
    const onClose = vi.fn();
    const onSaved = vi.fn();

    const view = render(
      <InlinePartEditModal
        open
        canEdit
        contextKey="parent-42"
        pn="SUB-001"
        onClose={onClose}
        onSaved={onSaved}
      />,
    );
    await screen.findByDisplayValue("目标型号描述");
    fireEvent.change(screen.getByLabelText("描述"), { target: { value: "型号一新描述" } });
    fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(masterEdit).toHaveBeenCalled());

    view.rerender(
      <InlinePartEditModal
        open
        canEdit
        contextKey="parent-42"
        pn="SUB-002"
        onClose={onClose}
        onSaved={onSaved}
      />,
    );
    expect(await screen.findByRole("dialog", { name: "就地编辑备件 SUB-002" })).toBeInTheDocument();
    await screen.findByDisplayValue("第二型号描述");

    delayedSave.resolve({
      data: {
        id: 99,
        pn_std: "SUB-001",
        updated: ["description"],
        locked_fields: ["description"],
      },
    });
    await act(async () => { await delayedSave.promise; });

    expect(screen.getByRole("dialog", { name: "就地编辑备件 SUB-002" })).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("保存期间切换父型号，旧响应不会把页面带回原父型号", async () => {
    const delayedSave = deferred<{ data: {
      id: number; pn_std: string; updated: string[]; locked_fields: string[];
    } }>();
    const secondParent = {
      ...ovFix(77, "PARENT-2"),
      part: { ...ovFix(77, "PARENT-2").part, description: "第二父型号" },
    };
    fetchOverview.mockImplementation(async (key: any) => {
      if (key.pn_std === "SUB-001") return targetOverview;
      if (key.part_id === 77) return secondParent;
      return parentWithSubstitute;
    });
    masterEdit.mockReturnValueOnce(delayedSave.promise);

    renderAt("/parts?part_id=42");
    await clickAndFlush(await screen.findByRole("button", { name: "查看型号 SUB-001" }));
    await waitFor(() => expect(curLoc.search).toContain("part_id=99"));
    fireEvent.click(await screen.findByRole("button", { name: "修改型号 SUB-001 的描述和品类" }));
    await screen.findByDisplayValue("目标型号描述");
    fireEvent.change(screen.getByLabelText("描述"), { target: { value: "迟到保存" } });
    fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(masterEdit).toHaveBeenCalled());

    act(() => nav("/parts?part_id=77"));
    expect(await screen.findByText("第二父型号")).toBeInTheDocument();
    expect(screen.queryByRole("dialog", { name: "就地编辑备件 SUB-001" })).toBeNull();

    delayedSave.resolve({
      data: {
        id: 99,
        pn_std: "SUB-001",
        updated: ["description"],
        locked_fields: ["description"],
      },
    });
    await act(async () => { await delayedSave.promise; });

    expect(curLoc.search).toContain("part_id=77");
    expect(screen.getByText("第二父型号")).toBeInTheDocument();
    expect(fetchOverview.mock.calls.filter(([key]) => key.part_id === 77)).toHaveLength(1);
  });

  it("保存成功后的当前型号刷新迟到时，离开详情页不会复活旧型号", async () => {
    const delayedRefresh = deferred<typeof targetOverview>();
    let targetRefreshes = 0;
    fetchOverview.mockImplementation(async (key: any) => {
      if (key.pn_std === "SUB-001") return targetOverview;
      if (key.part_id === 99) {
        targetRefreshes += 1;
        return delayedRefresh.promise;
      }
      if (key.part_id === 42) return parentWithSubstitute;
      return ovFix(key.part_id);
    });

    renderAt("/parts?part_id=42");
    await clickAndFlush(await screen.findByRole("button", { name: "查看型号 SUB-001" }));
    await waitFor(() => expect(curLoc.search).toContain("part_id=99"));
    fireEvent.click(await screen.findByRole("button", { name: "修改型号 SUB-001 的描述和品类" }));
    await screen.findByDisplayValue("目标型号描述");
    fireEvent.change(screen.getByLabelText("描述"), { target: { value: "已保存但刷新未回" } });
    fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));
    await waitFor(() => expect(targetRefreshes).toBe(1));

    act(() => nav("/parts"));
    await screen.findByText("搜索并点击型号查看全景");
    delayedRefresh.resolve(targetOverview);
    await act(async () => { await delayedRefresh.promise; });

    expect(curLoc.search).toBe("");
    expect(screen.queryByText("型号全景：")).toBeNull();
  });
});
