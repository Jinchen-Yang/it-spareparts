import { get, post, patch } from "./maintenanceOperations.fixtures";
import { describe, expect, it } from "vitest";
import {
  confirmMaintenanceBadReturnWarehouse,
  createMaintenanceBadReturnDraft,
  getReturnReceiptSummary,
  getReturnReceiptDemands,
  listMaintenancePartCategories,
  searchReturnReceipts,
  updateReturnReceipt,
  listMaintenanceReturnCategories,
  resolveMaintenanceReturnObligationCategory,
  searchMaintenanceBadReturns,
  searchMaintenanceReturnObligations,
  searchSiteIssues,
  submitMaintenanceBadReturn,
  markMaintenanceBadReturnInTransit,
  voidMaintenanceBadReturn,
} from "../maintenanceOperations";

describe("返还台账、品类与坏件", () => {
  it("品类字典只读，领用和返还筛选保留主数据库原文本及未知分类条件", () => {
    listMaintenancePartCategories();
    expect(get).toHaveBeenLastCalledWith("/parts/categories");
    searchSiteIssues({ project_id: "p1", category_major: " 硬盘 ", category_minor: "SAS", category_state: "unclassified" });
    expect(post).toHaveBeenLastCalledWith("/maintenance/site-issues/search", expect.objectContaining({
      category_major: " 硬盘 ", category_minor: "SAS", category_state: "unclassified",
    }));
    searchReturnReceipts("p1", { category_state: "unlinked" });
    expect(get).toHaveBeenLastCalledWith(expect.any(String), { params: expect.objectContaining({ category_state: "unlinked" }) });
    searchReturnReceipts("p1", { category_major: "  " });
    expect(get.mock.calls[get.mock.calls.length - 1]?.[1].params).not.toHaveProperty("category_major");
  });
  it("返还汇总使用项目级路由，含作废筛选显式传 all", () => {
    getReturnReceiptSummary("project/id");
    expect(get).toHaveBeenLastCalledWith(
      "/maintenance/projects/stable/project%2Fid/return-receipt-summary",
    );
    searchReturnReceipts("project/id", { line_status: "all" });
    expect(get).toHaveBeenLastCalledWith(
      "/maintenance/projects/stable/project%2Fid/return-receipts",
      { params: { page: 1, page_size: 50, line_status: "all" } },
    );
  });
  it("返还需求单候选使用正式项目端点且透传分页", () => {
    getReturnReceiptDemands("p/id", { page: 12, page_size: 100, q: " WBDD-1 " });
    expect(get).toHaveBeenCalledWith("/maintenance/projects/stable/p%2Fid/return-receipt-demands", { params: { page: 12, page_size: 100, q: "WBDD-1" } });
  });
  it("编辑返还候选透传当前 receipt_id 保留满额关联", () => {
    getReturnReceiptDemands("p1", { receipt_id: "r1", part_id: 12 });
    expect(get).toHaveBeenLastCalledWith("/maintenance/projects/stable/p1/return-receipt-demands", {
      params: { page: 1, page_size: 100, receipt_id: "r1", part_id: 12 },
    });
  });
  it("台账精确定位返还，转移重新核对原行及目标项目", () => {
    searchReturnReceipts("p1", { receipt_id: "r1" });
    expect(get).toHaveBeenLastCalledWith("/maintenance/projects/stable/p1/return-receipts", {
      params: { page: 1, page_size: 50, line_status: "active", receipt_id: "r1" },
    });
    getReturnReceiptDemands("p2", { receipt_id: "r1", transfer_from_project_id: "p1" });
    expect(get).toHaveBeenLastCalledWith("/maintenance/projects/stable/p2/return-receipt-demands", {
      params: { page: 1, page_size: 100, receipt_id: "r1", transfer_from_project_id: "p1" },
    });
  });
  it("台账清空与转移透传字段；未关联筛选独立编码", () => {
    localStorage.setItem("token", "original");
    updateReturnReceipt("receipt/id", { version: 3, reason: "转移", project_id: "p2", wbdd_no: null, condition: null, note: null, evidence_ref: null });
    expect(patch).toHaveBeenCalledWith("/maintenance/return-receipts/receipt%2Fid", { version: 3, reason: "转移", project_id: "p2", wbdd_no: null, condition: null, note: null, evidence_ref: null }, { headers: { Authorization: "Bearer original" } });
    searchReturnReceipts("p1", { unassigned: true });
    expect(get).toHaveBeenLastCalledWith("/maintenance/projects/stable/p1/return-receipts", { params: { page: 1, page_size: 50, line_status: "active", unassigned: true } });
  });
  it("坏件返还搜索与状态命令只传稳定 ID、版本、幂等键和业务证据", () => {
    searchMaintenanceReturnObligations({
      project_id: "project/1",
      q: "PN 敏感词",
      classifications: ["required", "pending_category"],
      active_only: true,
      page: 2,
    });
    searchMaintenanceBadReturns({
      project_id: "project/1",
      statuses: ["draft", "in_transit"],
      page: 3,
    });
    createMaintenanceBadReturnDraft({
      project_id: "project/1",
      idempotency_key: "return-draft-1",
      replaces_return_id: "return/original",
      lines: [{ obligation_id: "obligation/1", quantity: 2 }],
      note: "现场集中返件",
      reason: "建立返还草稿",
    });
    submitMaintenanceBadReturn("return/1", {
      project_id: "project/1",
      version: 1,
      idempotency_key: "return-submit-1",
      reason: "核对后提交",
    });
    markMaintenanceBadReturnInTransit("return/1", {
      project_id: "project/1",
      version: 2,
      idempotency_key: "return-transit-1",
      logistics_reference: "人工物流参考-1",
      reason: "现场已寄出",
    });
    confirmMaintenanceBadReturnWarehouse("return/1", {
      project_id: "project/1",
      version: 3,
      idempotency_key: "return-confirm-1",
      warehouse_reference: "仓库确认-1",
      inbound_reference: "RKD-001",
      reason: "仓库已验收",
    });
    voidMaintenanceBadReturn("return/1", {
      project_id: "project/1",
      version: 4,
      idempotency_key: "return-void-1",
      reason: "追加式作废错误返还单",
    });
    resolveMaintenanceReturnObligationCategory("obligation/1", {
      project_id: "project/1",
      version: 4,
      category_id: 9,
      idempotency_key: "category-1",
      reason: "按标准品类主数据判定",
    });

    expect(post).toHaveBeenNthCalledWith(
      1,
      "/maintenance/return-obligations/search",
      {
        project_id: "project/1",
        q: "PN 敏感词",
        classifications: ["required", "pending_category"],
        active_only: true,
        page: 2,
        page_size: 50,
      },
    );
    expect(post).toHaveBeenNthCalledWith(
      2,
      "/maintenance/bad-returns/search",
      {
        project_id: "project/1",
        statuses: ["draft", "in_transit"],
        page: 3,
        page_size: 20,
      },
    );
    expect(post).toHaveBeenNthCalledWith(
      3,
      "/maintenance/bad-returns",
      expect.objectContaining({
        idempotency_key: "return-draft-1",
        replaces_return_id: "return/original",
      }),
    );
    expect(post).toHaveBeenNthCalledWith(
      4,
      "/maintenance/bad-returns/return%2F1/submit",
      expect.objectContaining({ version: 1, idempotency_key: "return-submit-1" }),
    );
    expect(post).toHaveBeenNthCalledWith(
      5,
      "/maintenance/bad-returns/return%2F1/in-transit",
      expect.objectContaining({ logistics_reference: "人工物流参考-1" }),
    );
    expect(post).toHaveBeenNthCalledWith(
      6,
      "/maintenance/bad-returns/return%2F1/warehouse-confirm",
      expect.objectContaining({ warehouse_reference: "仓库确认-1", inbound_reference: "RKD-001" }),
    );
    expect(post).toHaveBeenNthCalledWith(
      7,
      "/maintenance/bad-returns/return%2F1/void",
      expect.objectContaining({ version: 4, idempotency_key: "return-void-1" }),
    );
    expect(post).toHaveBeenNthCalledWith(
      8,
      "/maintenance/return-obligations/obligation%2F1/resolve-category",
      expect.not.objectContaining({ exempt: expect.anything() }),
    );
    expect(get).not.toHaveBeenCalled();
  });

  it("管理员品类处理入口读取标准品类稳定编号", () => {
    listMaintenanceReturnCategories();

    expect(get).toHaveBeenCalledOnce();
    expect(get).toHaveBeenCalledWith("/maintenance/return-categories");
  });
});
