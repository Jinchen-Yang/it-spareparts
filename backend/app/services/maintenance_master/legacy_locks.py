"""全项目补价和项目内领用事实的行锁与写入前校验。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    MaintenanceManualCostOverride,
)
from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.plans import CostRefill


def _lock_global_refill_rows(
    db: Session,
    *,
    line_ids: list[int],
    allowed_project_ids: set[str] | None,
    prelocked_project_ids: set[str] | None = None,
) -> tuple[
    dict[int, FMaintenanceLine],
    dict[int, MaintenanceManualCostOverride],
    dict[int, str],
]:
    """Canonical lock order: orders -> assignments -> lines -> overrides.

    Order and assignment rows use source-order order (their global key); detail
    facts use ascending ``line_id``.  The plan's Excel row order never
    influences lock acquisition.  This also matches demand void/delete and
    source-assignment writers, so those paths cannot form an order/assignment
    inversion with a global refill.
    """

    from app.services import maintenance_demands

    requested = sorted(set(line_ids))
    if len(requested) != len(line_ids):
        raise WorkbookError("duplicate_line", "全局备件表重复引用同一备件行")
    if not requested:
        return {}, {}, {}
    edges = list(db.execute(
        select(
            FMaintenanceLine.id,
            FMaintenanceLine.order_id,
            FMaintenanceOrder.raw_order_id,
        )
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .where(FMaintenanceLine.id.in_(requested))
        .order_by(FMaintenanceLine.id)
    ).all())
    if {line_id for line_id, _order_id, _source_id in edges} != set(requested):
        raise WorkbookError(
            "project_scope_denied",
            "工作簿包含已不存在或不在当前可见项目范围的备件行，请重新下载",
        )

    expected_source_by_order = {
        order_id: source_id for _line_id, order_id, source_id in edges
    }
    locked_orders = list(db.scalars(
        select(FMaintenanceOrder)
        .where(FMaintenanceOrder.id.in_(expected_source_by_order))
        .order_by(FMaintenanceOrder.raw_order_id, FMaintenanceOrder.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all())
    if (
        {order.id for order in locked_orders} != set(expected_source_by_order)
        or any(
            order.raw_order_id != expected_source_by_order[order.id]
            for order in locked_orders
        )
    ):
        raise WorkbookError(
            "project_scope_denied",
            "工作簿包含已不存在或已变化的维保需求单，请重新下载",
        )

    source_ids = sorted(expected_source_by_order.values())
    assignments = list(db.scalars(
        select(MaintenanceSourceOrderAssignment)
        .where(
            MaintenanceSourceOrderAssignment.source_order_id.in_(source_ids),
            MaintenanceSourceOrderAssignment.is_active.is_(True),
        )
        .order_by(MaintenanceSourceOrderAssignment.source_order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all())
    assignment_by_source = {
        assignment.source_order_id: assignment for assignment in assignments
    }
    if (
        set(assignment_by_source) != set(source_ids)
        or (
            allowed_project_ids is not None
            and any(
                assignment.project_id not in allowed_project_ids
                for assignment in assignments
            )
        )
        or (
            prelocked_project_ids is not None
            and any(
                assignment.project_id not in prelocked_project_ids
                for assignment in assignments
            )
        )
    ):
        raise WorkbookError(
            "project_scope_denied",
            "工作簿包含已改派或不在当前可见项目范围的备件行，请重新下载",
        )

    lines = list(db.scalars(
        select(FMaintenanceLine)
        .where(
            FMaintenanceLine.id.in_(requested),
            FMaintenanceLine.is_active.is_(True),
        )
        .order_by(FMaintenanceLine.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all())
    lines_by_id = {line.id: line for line in lines}
    expected_order_by_line = {
        line_id: order_id for line_id, order_id, _source_id in edges
    }
    if (
        set(lines_by_id) != set(requested)
        or any(
            line.order_id != expected_order_by_line[line_id]
            for line_id, line in lines_by_id.items()
        )
    ):
        raise WorkbookError(
            "project_scope_denied",
            "工作簿包含已不存在或已作废的备件行，请重新下载",
        )

    overrides = list(db.scalars(
        select(MaintenanceManualCostOverride)
        .where(MaintenanceManualCostOverride.line_id.in_(requested))
        .order_by(MaintenanceManualCostOverride.line_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all())
    overrides_by_line = {override.line_id: override for override in overrides}

    # Re-read the complete join after all three lock layers.  This catches an
    # assignment/tombstone change that committed between validation and apply.
    from app.services.query_filters import active_orders

    scoped_statement = (
        select(FMaintenanceLine.id)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .join(
            MaintenanceSourceOrderAssignment,
            (MaintenanceSourceOrderAssignment.source_order_id
             == FMaintenanceOrder.raw_order_id)
            & MaintenanceSourceOrderAssignment.is_active.is_(True),
        )
        .where(
            FMaintenanceLine.id.in_(requested),
            FMaintenanceLine.is_active.is_(True),
            maintenance_demands.active_demand_condition(),
        )
    )
    scoped_statement = active_orders(scoped_statement, FMaintenanceOrder)
    if allowed_project_ids is not None:
        scoped_statement = scoped_statement.where(
            MaintenanceSourceOrderAssignment.project_id.in_(allowed_project_ids)
        )
    scoped_ids = set(db.scalars(scoped_statement).all())
    if scoped_ids != set(requested):
        raise WorkbookError(
            "project_scope_denied",
            "工作簿包含已改派、已删除或不在当前可见项目范围的备件行，请重新下载",
        )
    source_by_line = {
        line_id: source_id for line_id, _order_id, source_id in edges
    }
    project_by_line = {
        line_id: assignment_by_source[source_id].project_id
        for line_id, source_id in source_by_line.items()
    }
    return lines_by_id, overrides_by_line, project_by_line


def _lock_v1_site_rows(
    db: Session,
    *,
    project_id: str,
    issue_line_ids: list[str],
) -> dict[str, MaintenanceSiteIssueLine]:
    """Lock V1 06 identities and prove their live URL-project ownership."""

    requested = sorted(set(issue_line_ids))
    if len(requested) != len(issue_line_ids):
        raise WorkbookError("duplicate_line", "项目总表重复引用同一领用行")
    if not requested:
        return {}

    edges = list(db.execute(
        select(
            MaintenanceSiteIssueLine.issue_line_id,
            MaintenanceSiteIssueLine.issue_id,
        )
        .where(MaintenanceSiteIssueLine.issue_line_id.in_(requested))
        .order_by(MaintenanceSiteIssueLine.issue_line_id)
    ).all())
    if {line_id for line_id, _issue_id in edges} != set(requested):
        raise WorkbookError(
            "project_scope_denied",
            "工作簿包含已不存在或不属于当前项目的领用行，请重新下载",
        )
    expected_issue_by_line = dict(edges)
    issue_ids = sorted(set(expected_issue_by_line.values()))
    issues = list(db.scalars(
        select(MaintenanceSiteIssue)
        .where(MaintenanceSiteIssue.issue_id.in_(issue_ids))
        .order_by(MaintenanceSiteIssue.issue_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all())
    if (
        {issue.issue_id for issue in issues} != set(issue_ids)
        or any(issue.project_id != project_id for issue in issues)
    ):
        raise WorkbookError(
            "project_scope_denied",
            "工作簿包含不属于当前项目的领用事实，请重新下载",
        )

    lines = list(db.scalars(
        select(MaintenanceSiteIssueLine)
        .where(
            MaintenanceSiteIssueLine.issue_line_id.in_(requested),
            MaintenanceSiteIssueLine.is_active.is_(True),
        )
        .order_by(MaintenanceSiteIssueLine.issue_line_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all())
    lines_by_id = {line.issue_line_id: line for line in lines}
    if (
        set(lines_by_id) != set(requested)
        or any(
            line.issue_id != expected_issue_by_line[line.issue_line_id]
            for line in lines
        )
    ):
        raise WorkbookError(
            "project_scope_denied",
            "工作簿包含已作废或归属已变化的领用事实，请重新下载",
        )
    return lines_by_id


def _global_refill_matches_override(
    refill: CostRefill,
    override: MaintenanceManualCostOverride | None,
) -> bool:
    if override is None or not override.active:
        return False
    if refill.unit_cost_ex_tax is None:
        return override.reason == refill.reason
    return (
        override.unit_cost_ex_tax == refill.unit_cost_ex_tax
        and override.unit_cost_inc_tax == refill.unit_cost_inc_tax
        and override.reason == refill.reason
    )
