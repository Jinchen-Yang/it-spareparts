import type { MaintenanceQuantities } from "../api/maintenanceReturnRequestSummary";

export const quantities: MaintenanceQuantities = {
  demand_qty: "10.000", issued_qty: "6.000", unused_qty: "1.500", remaining_demand_qty: "2.500",
  required_qty: "5.000", exempt_qty: "1.000", replaced_qty: "2.000", pending_return_qty: "3.000",
  unclassified_qty: "0.000", pending_requirement_qty: "0.000", unlinked_issue_qty: "0.000",
  unlinked_receipt_qty: "0.000", needs_review: false,
};
