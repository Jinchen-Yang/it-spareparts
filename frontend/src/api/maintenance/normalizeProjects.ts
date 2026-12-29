import type { MaintenanceCapabilities } from "../../components/maintenance/maintenancePermissions";
import { readMaintenanceCapabilities } from "../../components/maintenance/maintenancePermissions";
import { finiteNumberOrNull } from "./numbers";
import type {
  MaintenanceContractSummary,
  MaintenanceOperationsMetrics,
  MaintenanceProjectOperationsSummary,
  MaintenanceProjectOperationsDirectory,
  MaintenanceProjectWorkspace,
} from "./projectTypes";

function incTaxBasisOrNull(value: unknown): "inc_tax" | null {
  return value === "inc_tax" ? "inc_tax" : null;
}

function normalizeContract(
  contract: MaintenanceContractSummary,
  visibility: MaintenanceCapabilities,
): MaintenanceContractSummary {
  const amountRestricted = !visibility.canViewContract
    || contract.amount_status === "restricted";
  return {
    ...contract,
    contract_amount: amountRestricted ? null : finiteNumberOrNull(contract.contract_amount),
    contract_amount_basis: incTaxBasisOrNull(contract.contract_amount_basis),
    received_amount: amountRestricted ? null : finiteNumberOrNull(contract.received_amount),
  };
}

function normalizeMetrics(
  metrics: MaintenanceOperationsMetrics,
  visibility: MaintenanceCapabilities,
): MaintenanceOperationsMetrics {
  // Completeness is a business fact, not an authorization signal.  In particular,
  // cost_complete is null when expense facts are hidden even though site-issue cost
  // and its evidence remain legitimately visible to a cost-only account.
  const contractRestricted = !visibility.canViewContract;
  const costRestricted = !visibility.canViewCost;
  const expenseRestricted = !visibility.canViewExpense;
  const aggregateCostRestricted = costRestricted || expenseRestricted;
  return {
    ...metrics,
    total_contract_amount: contractRestricted
      ? null : finiteNumberOrNull(metrics.total_contract_amount),
    known_contract_amount: contractRestricted
      ? null : finiteNumberOrNull(metrics.known_contract_amount),
    contract_amount_basis: incTaxBasisOrNull(metrics.contract_amount_basis),
    received_amount: finiteNumberOrNull(metrics.received_amount),
    collection_progress_pct: contractRestricted
      ? null : finiteNumberOrNull(metrics.collection_progress_pct),
    site_requisition_known_cost: costRestricted
      ? null : finiteNumberOrNull(metrics.site_requisition_known_cost),
    site_requisition_known_cost_ex_tax: costRestricted
      ? null : finiteNumberOrNull(metrics.site_requisition_known_cost_ex_tax),
    site_requisition_known_cost_inc_tax: costRestricted
      ? null : finiteNumberOrNull(metrics.site_requisition_known_cost_inc_tax),
    site_requisition_priced_cost_ex_tax: costRestricted
      ? null : finiteNumberOrNull(metrics.site_requisition_priced_cost_ex_tax),
    site_requisition_priced_cost_inc_tax: costRestricted
      ? null : finiteNumberOrNull(metrics.site_requisition_priced_cost_inc_tax),
    sales_estimate_cost_ex_tax: costRestricted
      ? null : finiteNumberOrNull(metrics.sales_estimate_cost_ex_tax),
    sales_estimate_cost_inc_tax: costRestricted
      ? null : finiteNumberOrNull(metrics.sales_estimate_cost_inc_tax),
    sales_estimate_lines: costRestricted
      ? null : finiteNumberOrNull(metrics.sales_estimate_lines),
    cost_progress_includes_sales_estimate: costRestricted
      ? null
      : typeof metrics.cost_progress_includes_sales_estimate === "boolean"
        ? metrics.cost_progress_includes_sales_estimate
        : null,
    cost_progress_label: costRestricted
      ? null
      : typeof metrics.cost_progress_label === "string"
        ? metrics.cost_progress_label
        : null,
    approved_expense: expenseRestricted
      ? null : finiteNumberOrNull(metrics.approved_expense),
    approved_expense_ex_tax: expenseRestricted
      ? null : finiteNumberOrNull(metrics.approved_expense_ex_tax),
    approved_expense_inc_tax: expenseRestricted
      ? null : finiteNumberOrNull(metrics.approved_expense_inc_tax),
    actual_project_cost_known: aggregateCostRestricted
      ? null : finiteNumberOrNull(metrics.actual_project_cost_known),
    actual_project_cost_known_ex_tax: aggregateCostRestricted
      ? null : finiteNumberOrNull(metrics.actual_project_cost_known_ex_tax),
    actual_project_cost_known_inc_tax: aggregateCostRestricted
      ? null : finiteNumberOrNull(metrics.actual_project_cost_known_inc_tax),
    cost_progress_basis: incTaxBasisOrNull(metrics.cost_progress_basis),
    cost_rate_lower_bound_pct: !visibility.canViewFinancial
      ? null : finiteNumberOrNull(metrics.cost_rate_lower_bound_pct),
    cost_status: visibility.canViewFinancial ? metrics.cost_status : null,
    cost_complete: aggregateCostRestricted ? null : metrics.cost_complete,
    missing_cost_lines: costRestricted
      ? null : finiteNumberOrNull(metrics.missing_cost_lines),
  };
}

function normalizeProjectSummary(
  project: MaintenanceProjectOperationsSummary,
  visibility: MaintenanceCapabilities,
): MaintenanceProjectOperationsSummary {
  return {
    ...project,
    manual_source_order_count: Number.isInteger(project.manual_source_order_count)
      && project.manual_source_order_count >= 0
      ? project.manual_source_order_count
      : 0,
    contracts: Array.isArray(project.contracts)
      ? project.contracts.map((contract) => normalizeContract(contract, visibility))
      : [],
    metrics: normalizeMetrics(project.metrics, visibility),
  };
}

export function normalizeOperationsDirectory(
  data: MaintenanceProjectOperationsDirectory,
): MaintenanceProjectOperationsDirectory {
  if (!data || !Array.isArray(data.rows)) return data;
  const visibility = readMaintenanceCapabilities();
  return {
    ...data,
    rows: data.rows.map((project) => normalizeProjectSummary(project, visibility)),
  };
}

export function normalizeWorkspace(data: MaintenanceProjectWorkspace): MaintenanceProjectWorkspace {
  if (!data?.project) return data;
  const visibility = readMaintenanceCapabilities();
  const project = normalizeProjectSummary(data.project, visibility);
  const costRestricted = !visibility.canViewCost;
  const contractRestricted = !visibility.canViewContract;
  const expenseRestricted = !visibility.canViewExpense;
  return {
    ...data,
    project,
    collection_snapshots: {
      ...data.collection_snapshots,
      rows: Array.isArray(data.collection_snapshots?.rows)
        ? data.collection_snapshots.rows.map((row) => ({
          ...row,
          cumulative_amount: contractRestricted
            ? null : finiteNumberOrNull(row.cumulative_amount),
          receipt_reference: contractRestricted ? null : row.receipt_reference,
          remark: contractRestricted ? null : row.remark,
        }))
        : [],
    },
    requisitions: {
      ...data.requisitions,
      rows: Array.isArray(data.requisitions?.rows)
        ? data.requisitions.rows.map((row) => {
          const rowCostRestricted = costRestricted || row.cost_status === "restricted";
          return {
            ...row,
            quantity: finiteNumberOrNull(row.quantity),
            unit_cost: rowCostRestricted ? null : finiteNumberOrNull(row.unit_cost),
            cost_amount: rowCostRestricted ? null : finiteNumberOrNull(row.cost_amount),
            unit_cost_ex_tax: rowCostRestricted
              ? null : finiteNumberOrNull(row.unit_cost_ex_tax),
            unit_cost_inc_tax: rowCostRestricted
              ? null : finiteNumberOrNull(row.unit_cost_inc_tax),
            cost_amount_ex_tax: rowCostRestricted
              ? null : finiteNumberOrNull(row.cost_amount_ex_tax),
            cost_amount_inc_tax: rowCostRestricted
              ? null : finiteNumberOrNull(row.cost_amount_inc_tax),
            cost_source: rowCostRestricted ? null : row.cost_source,
            cost_evidence_kind: rowCostRestricted
              ? null : (row.cost_evidence_kind ?? null),
            cost_is_estimate: rowCostRestricted
              ? null
              : typeof row.cost_is_estimate === "boolean"
                ? row.cost_is_estimate
                : null,
            cost_source_label: rowCostRestricted
              ? null : (row.cost_source_label ?? null),
            cost_status: rowCostRestricted ? "restricted" : row.cost_status,
          };
        })
        : [],
    },
    approved_expenses: expenseRestricted
      ? { ...data.approved_expenses, rows: [], total: 0 }
      : {
        ...data.approved_expenses,
        rows: Array.isArray(data.approved_expenses?.rows)
          ? data.approved_expenses.rows.map((row) => ({
            ...row,
            amount: finiteNumberOrNull(row.amount),
            amount_ex_tax: finiteNumberOrNull(row.amount_ex_tax),
            amount_inc_tax: finiteNumberOrNull(row.amount_inc_tax),
          }))
          : [],
      },
  };
}
