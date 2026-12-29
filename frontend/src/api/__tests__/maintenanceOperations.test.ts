import { get, post } from "./maintenanceOperations.fixtures";
import { describe, expect, it } from "vitest";
import {
  archiveMaintenanceProjectManager,
  assignMaintenanceProjectManager,
  getMaintenanceProjectWorkspace,
  listMaintenanceProjectOperations,
  searchMaintenanceManagerAccounts,
} from "../maintenanceOperations";

describe("维保项目目录、负责人和工作台", () => {
  it("搜索词仅通过 POST body 发送，不进入请求 URL", () => {
    listMaintenanceProjectOperations({ page: 2, page_size: 24, q: "移动" });

    expect(post).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledWith("/maintenance/projects/stable/operations/search", {
      page: 2,
      page_size: 24,
      q: "移动",
      include_inactive: false,
    });
    expect(get).not.toHaveBeenCalled();
  });

  it("无搜索词也把全部筛选放在 POST body，不使用查询串", () => {
    listMaintenanceProjectOperations({
      page: 2,
      page_size: 24,
      owner_scope: "me",
      task_type: "项目经理月度更新",
      task_status: "pending",
      due_from: "2026-08-01",
      due_to: "2026-08-31",
    });

    expect(post).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledWith("/maintenance/projects/stable/operations/search", {
      page: 2,
      page_size: 24,
      q: "",
      include_inactive: false,
      owner_scope: "me",
      task_type: "项目经理月度更新",
      task_status: "pending",
      due_from: "2026-08-01",
      due_to: "2026-08-31",
    });
    expect(get).not.toHaveBeenCalled();
  });
  it("把 AbortSignal 交给 POST 请求，不混入业务 body", () => {
    const controller = new AbortController();

    listMaintenanceProjectOperations(
      { q: "项目" },
      { signal: controller.signal },
    );

    expect(post).toHaveBeenCalledWith(
      "/maintenance/projects/stable/operations/search",
      { q: "项目", include_inactive: false },
      { signal: controller.signal },
    );
  });

  it("负责人候选只用 POST 搜索，映射和归档均带版本与原因", () => {
    searchMaintenanceManagerAccounts({ q: " 王经理 ", page_size: 30 });
    assignMaintenanceProjectManager("project/1", {
      user_id: 9,
      expected_assignment_id: "assignment-1",
      expected_assignment_version: 2,
      sync_salesperson: true,
      reason: "项目交接",
    });
    archiveMaintenanceProjectManager("assignment/1", {
      version: 3,
      reason: "暂停负责关系",
    });

    expect(post).toHaveBeenNthCalledWith(
      1,
      "/maintenance/project-manager-assignments/search",
      { q: "王经理", page: 1, page_size: 30 },
    );
    expect(post).toHaveBeenNthCalledWith(
      2,
      "/maintenance/projects/stable/project%2F1/manager-assignment",
      {
        user_id: 9,
        expected_assignment_id: "assignment-1",
        expected_assignment_version: 2,
        sync_salesperson: true,
        reason: "项目交接",
      },
    );
    expect(post).toHaveBeenNthCalledWith(
      3,
      "/maintenance/project-manager-assignments/assignment%2F1/archive",
      { version: 3, reason: "暂停负责关系" },
    );
  });

  it("按稳定项目 ID 加载一份工作台快照", () => {
    getMaintenanceProjectWorkspace("project/危险");

    expect(get).toHaveBeenCalledWith(
      "/maintenance/projects/stable/project%2F%E5%8D%B1%E9%99%A9/workspace",
      { params: {} },
    );
  });

  it("工作台请求透传三类独立服务端分页", () => {
    getMaintenanceProjectWorkspace("project-1", {
      collection_page: 2,
      collection_page_size: 10,
      requisition_page: 3,
      requisition_page_size: 50,
      expense_page: 4,
      expense_page_size: 100,
    });

    expect(get).toHaveBeenCalledWith(
      "/maintenance/projects/stable/project-1/workspace",
      { params: {
        collection_page: 2,
        collection_page_size: 10,
        requisition_page: 3,
        requisition_page_size: 50,
        expense_page: 4,
        expense_page_size: 100,
      } },
    );
  });
});
