"""Legacy delivery evidence sent by site issue and correction events."""

from __future__ import annotations

from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)


def _site_issue_return_payload(
    issue: MaintenanceSiteIssue,
    lines: list[MaintenanceSiteIssueLine],
) -> dict:
    """Expose only stable return-obligation inputs, never inventory mutations."""

    return {
        "schema_version": "maintenance-return-obligation-interface-v1",
        "project_id": issue.project_id,
        "issue_id": issue.issue_id,
        "issue_no": issue.issue_no,
        "issue_date": issue.issue_date.isoformat(),
        "receiver": issue.receiver,
        "issued_by": issue.issued_by,
        "site_location": issue.site_location,
        "lines": [
            {
                "issue_line_id": line.issue_line_id,
                "delivery_line_id": line.delivery_line_id,
                "source_order_id": line.source_order_id,
                "source_line_id": line.source_line_id,
                "part_id": line.part_id,
                "pn": line.pn,
                "serial_number": line.serial_number,
                "no_return": line.no_return,
                "quantity": format(line.quantity, ".3f"),
            }
            for line in lines
            if line.delivery_line_id is not None
        ],
    }
