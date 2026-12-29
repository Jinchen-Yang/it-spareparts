import { get, post } from "./maintenanceOperations.fixtures";
import { describe, expect, it } from "vitest";
import {
  getMaintenanceProjectWorkspace,
  listMaintenanceProjectOperations,
} from "../maintenanceOperations";

describe("双税价与税口径", () => {
  it("工作台边界同时归一化领用与审批报销的含税、未税双值", async () => {
    get.mockResolvedValueOnce({
      data: {
        project: {
          project_id: "project-1",
          project_code: "XM-1",
          display_name: "项目一",
          project_manager_id: null,
          lifecycle_status: "ongoing",
          is_active: true,
          version: 1,
          contracts: [],
          metrics: {
            total_contract_amount: null,
            known_contract_amount: null,
            contract_amount_basis: "inc_tax",
            contract_amount_complete: true,
            received_amount: null,
            site_requisition_known_cost: "33.30",
            site_requisition_known_cost_ex_tax: "29.47",
            site_requisition_known_cost_inc_tax: "33.30",
            site_requisition_priced_cost_ex_tax: "29.47",
            site_requisition_priced_cost_inc_tax: "33.30",
            sales_estimate_cost_ex_tax: "8.41",
            sales_estimate_cost_inc_tax: "9.50",
            sales_estimate_lines: "1",
            cost_progress_includes_sales_estimate: true,
            cost_progress_label: "priced_cost_including_sales_estimate",
            approved_expense: "8.80",
            approved_expense_ex_tax: "7.79",
            approved_expense_inc_tax: "8.80",
            actual_project_cost_known: "42.10",
            actual_project_cost_known_ex_tax: "37.26",
            actual_project_cost_known_inc_tax: "42.10",
            cost_progress_basis: "inc_tax",
            cost_complete: true,
            missing_cost_lines: 0,
          },
          reminder_count: 0,
          as_of: "2026-08-08",
        },
        collection_snapshots: {
          rows: [{
            collection_id: "collection-1",
            project_contract_id: "pc-1",
            contract_no: "HT-1",
            report_month: "2026-08-01",
            cumulative_amount: "18.80",
            receipt_reference: "RECEIPT-1",
            status: "confirmed",
            remark: null,
            version: 1,
          }],
          total: 1,
          page: 1,
          page_size: 20,
        },
        requisitions: {
          rows: [{
            line_id: "line-1",
            order_no: "WBDD-1",
            order_date: "2026-08-01",
            contract_no: null,
            pn: "PN-1",
            description: null,
            quantity: "3.5",
            unit_cost: "9.50",
            cost_amount: "33.25",
            unit_cost_ex_tax: "8.41",
            unit_cost_inc_tax: "9.50",
            cost_amount_ex_tax: "29.42",
            cost_amount_inc_tax: "33.25",
            cost_source: "sales_window",
            cost_evidence_kind: "sales_estimate",
            cost_is_estimate: true,
            cost_source_label: "估算（销售前后 7 天数量加权）",
            cost_status: "available",
          }, {
            line_id: "line-restricted",
            order_no: "WBDD-RESTRICTED",
            order_date: "2026-08-01",
            contract_no: null,
            pn: "PN-RESTRICTED",
            description: null,
            quantity: "1",
            unit_cost: "999",
            cost_amount: "999",
            unit_cost_ex_tax: "999",
            unit_cost_inc_tax: "999",
            cost_amount_ex_tax: "999",
            cost_amount_inc_tax: "999",
            cost_source: "sales_window",
            cost_evidence_kind: "sales_estimate",
            cost_is_estimate: true,
            cost_source_label: "不应泄露的销售价格来源",
            cost_status: "restricted",
          }],
          total: 2,
          page: 1,
          page_size: 20,
        },
        approved_expenses: {
          rows: [{
            expense_id: "expense-1",
            expense_date: "2026-08-02",
            contract_no: null,
            category: "差旅",
            reason: null,
            amount: "8.80",
            amount_ex_tax: "7.79",
            amount_inc_tax: "8.80",
            approval_status: "approved",
          }],
          total: 1,
          page: 1,
          page_size: 20,
        },
        reminders: [],
        workbook_preview: {
          protocol_version: "2.0",
          sheets: [],
          latest_tracking_month: null,
          last_exported_at: null,
          data_version: "v1",
        },
        as_of: "2026-08-08",
        data_version: "v1",
      },
    });

    const { data } = await getMaintenanceProjectWorkspace("project-1");

    expect(data.requisitions.rows[0]).toEqual(expect.objectContaining({
      quantity: 3.5,
      unit_cost: 9.5,
      cost_amount: 33.25,
      unit_cost_ex_tax: 8.41,
      unit_cost_inc_tax: 9.5,
      cost_amount_ex_tax: 29.42,
      cost_amount_inc_tax: 33.25,
      cost_source: "sales_window",
      cost_evidence_kind: "sales_estimate",
      cost_is_estimate: true,
      cost_source_label: "估算（销售前后 7 天数量加权）",
    }));
    expect(data.requisitions.rows[1]).toEqual(expect.objectContaining({
      unit_cost: null,
      cost_amount: null,
      unit_cost_ex_tax: null,
      unit_cost_inc_tax: null,
      cost_amount_ex_tax: null,
      cost_amount_inc_tax: null,
      cost_source: null,
      cost_evidence_kind: null,
      cost_is_estimate: null,
      cost_source_label: null,
    }));
    expect(data.approved_expenses.rows[0].amount).toBe(8.8);
    expect(data.approved_expenses.rows[0].amount_ex_tax).toBe(7.79);
    expect(data.approved_expenses.rows[0].amount_inc_tax).toBe(8.8);
    expect(data.project.metrics.actual_project_cost_known_ex_tax).toBe(37.26);
    expect(data.project.metrics.actual_project_cost_known_inc_tax).toBe(42.1);
    expect(data.project.metrics.site_requisition_priced_cost_ex_tax).toBe(29.47);
    expect(data.project.metrics.site_requisition_priced_cost_inc_tax).toBe(33.3);
    expect(data.project.metrics.sales_estimate_cost_ex_tax).toBe(8.41);
    expect(data.project.metrics.sales_estimate_cost_inc_tax).toBe(9.5);
    expect(data.project.metrics.sales_estimate_lines).toBe(1);
    expect(data.project.metrics.cost_progress_includes_sales_estimate).toBe(true);
    expect(data.project.metrics.cost_progress_label).toBe("priced_cost_including_sales_estimate");
    expect(data.collection_snapshots.rows[0].cumulative_amount).toBe(18.8);
  });

  it("未知或缺失的合同额和成本进度税口径在 API 边界降级为 null", async () => {
    post.mockResolvedValueOnce({
      data: {
        rows: [{
          project_id: "project-guard",
          project_code: "XM-GUARD",
          display_name: "税口径守卫",
          project_manager_id: null,
          lifecycle_status: "ongoing",
          is_active: true,
          version: 1,
          contracts: [{
            project_contract_id: "pc-guard",
            contract_id: "c-guard",
            contract_no: "HT-GUARD",
            contract_amount: "1000",
            contract_amount_basis: "ex_tax",
            contract_status: "已生效",
            status_mapping_state: "mapped",
            included_in_total: true,
            is_effective: true,
            amount_status: "available",
            received_amount: "0",
          }],
          metrics: {
            total_contract_amount: "1000",
            known_contract_amount: "1000",
            contract_amount_basis: "unknown",
            contract_amount_complete: true,
            received_amount: "0",
            site_requisition_known_cost: "0",
            site_requisition_known_cost_ex_tax: "0",
            site_requisition_known_cost_inc_tax: "0",
            approved_expense: "0",
            approved_expense_ex_tax: "0",
            approved_expense_inc_tax: "0",
            actual_project_cost_known: "0",
            actual_project_cost_known_ex_tax: "0",
            actual_project_cost_known_inc_tax: "0",
            cost_progress_basis: "ex_tax",
            cost_complete: true,
            missing_cost_lines: 0,
          },
          reminder_count: 0,
          as_of: "2026-08-09",
        }],
        total: 1,
        page: 1,
        page_size: 24,
        as_of: "2026-08-09",
        data_version: "guard-v1",
      },
    });

    const { data } = await listMaintenanceProjectOperations();

    expect(data.rows[0].contracts[0].contract_amount_basis).toBeNull();
    expect(data.rows[0].metrics.contract_amount_basis).toBeNull();
    expect(data.rows[0].metrics.cost_progress_basis).toBeNull();
  });
});
