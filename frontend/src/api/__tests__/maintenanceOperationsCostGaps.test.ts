import { get, post, patch } from "./maintenanceOperations.fixtures";
import { describe, expect, it } from "vitest";
import {
  listMaintenanceCostGaps,
  listMaintenanceProjectOperations,
  recomputeMaintenanceCostGaps,
  updateMaintenanceCostGap,
} from "../maintenanceOperations";

describe("缺价回填与金额精度", () => {
  it("读取并按版本回填一个项目的缺价领用行", () => {
    listMaintenanceCostGaps("project/1", { page: 2, page_size: 20 });
    updateMaintenanceCostGap("project/1", {
      line_id: "line-9",
      version: 7,
      unit_cost_ex_tax: 12.5,
      evidence: "采购单 PO-1",
      reason: "核对采购发票",
    });

    expect(get).toHaveBeenCalledWith(
      "/maintenance/projects/stable/project%2F1/cost-gaps",
      { params: { page: 2, page_size: 20 } },
    );
    expect(patch).toHaveBeenCalledWith(
      "/maintenance/projects/stable/project%2F1/cost-gaps",
      {
        line_id: "line-9",
        version: 7,
        unit_cost_ex_tax: 12.5,
        evidence: "采购单 PO-1",
        reason: "核对采购发票",
      },
    );
  });

  it("零元人工回填请求保留成本 0 和证据，不把 0 当成空值", () => {
    updateMaintenanceCostGap("project/1", {
      line_id: "line-free",
      version: 3,
      unit_cost_ex_tax: 0,
      evidence: "厂家免费更换确认单 FREE-001",
      reason: "有证据的免费更换",
    });

    expect(patch).toHaveBeenCalledWith(
      "/maintenance/projects/stable/project%2F1/cost-gaps",
      {
        line_id: "line-free",
        version: 3,
        unit_cost_ex_tax: 0,
        evidence: "厂家免费更换确认单 FREE-001",
        reason: "有证据的免费更换",
      },
    );
  });

  it("按稳定项目重新匹配后到的系统价格证据", () => {
    recomputeMaintenanceCostGaps("project/1", {
      reason: "重新匹配后到采购或销售价格证据",
    });

    expect(post).toHaveBeenCalledWith(
      "/maintenance/projects/stable/project%2F1/cost-gaps/recompute",
      { reason: "重新匹配后到采购或销售价格证据" },
    );
  });

  it("在 API 边界把 Decimal 字符串转成有限 number，非法值降级为 null", async () => {
    post.mockResolvedValueOnce({
      data: {
        rows: [{
          project_id: "project-1",
          project_code: "XM-1",
          display_name: "项目一",
          project_manager_id: null,
          lifecycle_status: "ongoing",
          is_active: true,
          version: 1,
          contracts: [{
            project_contract_id: "pc-1",
            contract_id: "c-1",
            contract_no: "HT-1",
            contract_amount: "1000.50",
            contract_amount_basis: "inc_tax",
            contract_status: "已生效",
            status_mapping_state: "mapped",
            included_in_total: true,
            is_effective: true,
            amount_status: "available",
            received_amount: "600.25",
          }],
          metrics: {
            total_contract_amount: "1000.50",
            known_contract_amount: "   ",
            contract_amount_basis: "inc_tax",
            contract_amount_complete: true,
            received_amount: "9007199254740991.1",
            site_requisition_known_cost: "300.10",
            site_requisition_known_cost_ex_tax: "265.58",
            site_requisition_known_cost_inc_tax: "300.10",
            site_requisition_priced_cost_ex_tax: "265.58",
            site_requisition_priced_cost_inc_tax: "300.10",
            sales_estimate_cost_ex_tax: "88.50",
            sales_estimate_cost_inc_tax: "100.00",
            sales_estimate_lines: "2",
            cost_progress_includes_sales_estimate: true,
            cost_progress_label: "priced_cost_including_sales_estimate",
            approved_expense: "99.90",
            approved_expense_ex_tax: "88.41",
            approved_expense_inc_tax: "99.90",
            actual_project_cost_known: "400.00",
            actual_project_cost_known_ex_tax: "353.99",
            actual_project_cost_known_inc_tax: "400.00",
            cost_progress_basis: "inc_tax",
            cost_complete: true,
            missing_cost_lines: 0,
          },
          reminder_count: 0,
          as_of: "2026-08-08",
        }],
        total: 1,
        page: 1,
        page_size: 24,
        as_of: "2026-08-08",
        data_version: "v1",
      },
    });

    const { data } = await listMaintenanceProjectOperations();

    expect(data.rows[0].contracts[0].contract_amount).toBe(1000.5);
    expect(data.rows[0].contracts[0].contract_amount_basis).toBe("inc_tax");
    expect(data.rows[0].contracts[0].received_amount).toBe(600.25);
    expect(data.rows[0].metrics.site_requisition_known_cost).toBe(300.1);
    expect(data.rows[0].metrics.site_requisition_known_cost_ex_tax).toBe(265.58);
    expect(data.rows[0].metrics.site_requisition_known_cost_inc_tax).toBe(300.1);
    expect(data.rows[0].metrics.site_requisition_priced_cost_ex_tax).toBe(265.58);
    expect(data.rows[0].metrics.site_requisition_priced_cost_inc_tax).toBe(300.1);
    expect(data.rows[0].metrics.sales_estimate_cost_ex_tax).toBe(88.5);
    expect(data.rows[0].metrics.sales_estimate_cost_inc_tax).toBe(100);
    expect(data.rows[0].metrics.sales_estimate_lines).toBe(2);
    expect(data.rows[0].metrics.cost_progress_includes_sales_estimate).toBe(true);
    expect(data.rows[0].metrics.cost_progress_label).toBe("priced_cost_including_sales_estimate");
    expect(data.rows[0].metrics.approved_expense_ex_tax).toBe(88.41);
    expect(data.rows[0].metrics.approved_expense_inc_tax).toBe(99.9);
    expect(data.rows[0].metrics.actual_project_cost_known_ex_tax).toBe(353.99);
    expect(data.rows[0].metrics.actual_project_cost_known_inc_tax).toBe(400);
    expect(data.rows[0].metrics.cost_progress_basis).toBe("inc_tax");
    expect(data.rows[0].metrics.known_contract_amount).toBeNull();
    expect(data.rows[0].metrics.received_amount).toBeNull();
  });
  it("成本回填成功响应在 API 边界保留并归一化单位成本和金额双值", async () => {
    patch.mockResolvedValueOnce({
      data: {
        issue_line_id: "line-9",
        version: 8,
        unit_cost: "113.00",
        cost_amount: "226.00",
        unit_cost_ex_tax: "100.00",
        unit_cost_inc_tax: "113.00",
        cost_amount_ex_tax: "200.00",
        cost_amount_inc_tax: "226.00",
        cost_source: "manual",
        manual_applied: true,
        resolution: "manual",
      },
    });

    const { data } = await updateMaintenanceCostGap("project-1", {
      line_id: "line-9",
      version: 7,
      unit_cost_ex_tax: 100,
      evidence: "采购发票",
      reason: "人工核对",
    });

    expect(data).toEqual(expect.objectContaining({
      unit_cost: 113,
      cost_amount: 226,
      unit_cost_ex_tax: 100,
      unit_cost_inc_tax: 113,
      cost_amount_ex_tax: 200,
      cost_amount_inc_tax: 226,
    }));
  });
});
