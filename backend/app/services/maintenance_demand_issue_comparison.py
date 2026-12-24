"""Read-only WBDD comparison for the existing project-scoped issue search."""

from collections import defaultdict
from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.config import ACTIVE_STATUS
from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    MaintenanceDemandDeleteIntentItem,
    MaintenanceDemandTombstone,
)
from app.models.maintenance_project_operations import MaintenanceSiteIssue, MaintenanceSiteIssueLine
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment


_ACTUAL_STATUSES = ("confirmed", "corrected")
_VOID_DEMAND_STATUSES = {"已取消", "已作废", "作废"}


def _comparison(status, *, order_no=None, basis=None, demand=None, issued=None):
    difference = demand - issued if status == "matched" else None
    return {
        "status": status,
        "match_basis": basis,
        "demand_order_no": order_no,
        "demand_quantity": format(demand, "f") if demand is not None else None,
        "issued_quantity": format(issued, "f") if issued is not None else None,
        "difference": format(difference, "f") if difference is not None else None,
    }


def _has_reference(value):
    return bool(value and value.strip())


def _uses_wbdd_line(source, line):
    return source != "site_issue_v2" and line.delivery_line_id is None and _has_reference(line.source_line_id)


def project_order_candidates(project_ids):
    """同号判定同时考虑本项目的删除快照，不能把已删单的领用转嫁到另一单。"""
    order = FMaintenanceOrder
    assignment = MaintenanceSourceOrderAssignment
    tombstone = MaintenanceDemandTombstone
    item = MaintenanceDemandDeleteIntentItem
    snapshot_project = item.snapshot_json["active_project_assignment"]["project_id"].as_string()
    project_id = func.coalesce(assignment.project_id, snapshot_project)
    return select(
        order.id, order.raw_order_id, order.order_no, order.data_status,
        tombstone.source_order_id.is_not(None).label("voided"), project_id.label("project_id"),
    ).select_from(order).outerjoin(assignment, and_(
        assignment.source_order_id == order.raw_order_id, assignment.is_active.is_(True),
    )).outerjoin(tombstone, and_(
        tombstone.source_order_id == order.raw_order_id, tombstone.restored_at.is_(None),
    )).outerjoin(item, and_(
        item.intent_id == tombstone.delete_intent_id, item.source_order_id == order.raw_order_id,
    )).where(project_id.in_(project_ids))


def _load_orders(db, project_id, source_ids, order_numbers):
    order = FMaintenanceOrder
    anchored_numbers = select(order.order_no).where(order.raw_order_id.in_(source_ids))
    return db.execute(project_order_candidates([project_id]).where(or_(
        order.raw_order_id.in_(source_ids), order.order_no.in_(order_numbers), order.order_no.in_(anchored_numbers),
    ))).all()


def _order_reference(line):
    return line.warehouse_demand_order_id or line.source_order_id


def resolve_issue_order(line, source, orders_by_id, orders_by_number, exact_lines):
    if line.demand_link_pending:
        if not orders_by_number.get(line.demand_order_no):
            return "demand_not_found", None, None
        return "ambiguous_order_reference", None, None
    reference = _order_reference(line)
    if _has_reference(reference):
        order = orders_by_id.get(reference)
        if order is None:
            if orders_by_number.get(line.demand_order_no):
                return "conflicting_reference", None, None
            return "demand_not_found", None, None
        if _has_reference(line.demand_order_no) and line.demand_order_no != order.order_no:
            return "conflicting_reference", None, None
    elif _has_reference(line.demand_order_no):
        candidates = orders_by_number.get(line.demand_order_no, ())
        if len(candidates) != 1:
            return ("ambiguous_order_reference" if candidates else "demand_not_found"), None, None
        order = candidates[0]
    else:
        return "missing_order_reference", None, None

    if _uses_wbdd_line(source, line):
        exact = exact_lines.get(line.source_line_id)
        if exact is None:
            return "demand_not_found", None, None
        if exact.order_id != order.id or exact.part_id != line.part_id:
            return "conflicting_reference", None, None
        return "matched", order, "wbdd_line"
    return "matched", order, "order_and_part"


def unresolved_issue_candidates(line, orders_by_id, orders_by_number):
    """只用于暂停有歧义的同单同型号结论，不分配实际数量。"""
    candidates = list(orders_by_number.get(line.demand_order_no, ()))
    by_id = orders_by_id.get(_order_reference(line))
    if by_id is not None:
        candidates.append(by_id)
    return candidates


def _group_demand(order, demand_lines):
    active = [line.qty for line in demand_lines if line.is_active]
    known = bool(active) and all(qty is not None and qty.is_finite() and qty >= 0 for qty in active)
    quantity = sum(active, Decimal(0)) if known else None
    if order.voided or order.data_status in _VOID_DEMAND_STATUSES:
        return "order_voided", quantity
    if order.data_status != ACTIVE_STATUS:
        return "demand_not_effective", quantity
    if not demand_lines:
        return "part_not_found", None
    if not active:
        return "line_voided", None
    if not known:
        return "invalid_demand_quantity", None
    return "matched", quantity


def compare_issue_lines(
    db: Session,
    *,
    project_id: str,
    issues: list[MaintenanceSiteIssue],
    lines: list[MaintenanceSiteIssueLine],
) -> dict[str, dict]:
    issue_by_id = {issue.issue_id: issue for issue in issues}
    comparisons = {}
    visible = []
    for line in lines:
        issue = issue_by_id[line.issue_id]
        if not line.is_active or issue.normalized_status not in _ACTUAL_STATUSES:
            comparisons[line.issue_line_id] = _comparison("not_actual")
        elif not (_has_reference(_order_reference(line)) or _has_reference(line.demand_order_no)):
            comparisons[line.issue_line_id] = _comparison("missing_order_reference")
        else:
            visible.append((line, issue.source))
    if not visible:
        return comparisons

    source_ids = {_order_reference(line) for line, _ in visible if _has_reference(_order_reference(line))}
    order_numbers = {line.demand_order_no for line, _ in visible if _has_reference(line.demand_order_no)}
    part_ids = {line.part_id for line, _ in visible}
    issue_line = MaintenanceSiteIssueLine
    issue = MaintenanceSiteIssue
    demand_line = FMaintenanceLine

    with db.no_autoflush:
        orders = _load_orders(db, project_id, source_ids, order_numbers)
        orders_by_id = {order.raw_order_id: order for order in orders}
        orders_by_number = defaultdict(list)
        for order in orders:
            if _has_reference(order.order_no):
                orders_by_number[order.order_no].append(order)

        actual = db.execute(select(
            issue_line.issue_line_id, issue_line.source_order_id, issue_line.source_line_id,
            issue_line.warehouse_demand_order_id,
            issue_line.demand_order_no, issue_line.demand_link_pending, issue_line.delivery_line_id, issue_line.part_id,
            issue_line.quantity, issue.source,
        ).join(issue, issue.issue_id == issue_line.issue_id).where(
            issue.project_id == project_id, issue.normalized_status.in_(_ACTUAL_STATUSES),
            issue_line.is_active.is_(True), issue_line.part_id.in_(part_ids),
            or_(issue_line.source_order_id.in_(orders_by_id), issue_line.demand_order_no.in_(orders_by_number),
                issue_line.warehouse_demand_order_id.in_(orders_by_id)),
        )).all() if orders else []

        exact_ids = {line.source_line_id for line, source in visible if _uses_wbdd_line(source, line)}
        exact_ids.update(line.source_line_id for line in actual if _uses_wbdd_line(line.source, line))
        order_ids = {order.id for order in orders}
        demands = db.execute(select(
            demand_line.raw_line_id, demand_line.order_id, demand_line.part_id, demand_line.is_active, demand_line.qty,
        ).where(or_(
            and_(demand_line.order_id.in_(order_ids), demand_line.part_id.in_(part_ids)),
            demand_line.raw_line_id.in_(exact_ids),
        ))).all() if orders else []

    exact_lines = {line.raw_line_id: line for line in demands if line.raw_line_id in exact_ids}
    demand_by_group = defaultdict(list)
    for line in demands:
        if line.order_id in order_ids and line.part_id in part_ids:
            demand_by_group[line.order_id, line.part_id].append(line)

    issued_by_group = defaultdict(Decimal)
    actual_groups = {}
    groups_with_unresolved_issues = set()
    for line in actual:
        _, order, _ = resolve_issue_order(line, line.source, orders_by_id, orders_by_number, exact_lines)
        if order is not None:
            group = (order.id, line.part_id)
            actual_groups[line.issue_line_id] = group
            issued_by_group[group] += line.quantity
            continue
        # An unresolved row with a candidate order might affect that group's total.
        # Do not turn the known subset into a correction recommendation.
        groups_with_unresolved_issues.update(
            (candidate.id, line.part_id)
            for candidate in unresolved_issue_candidates(line, orders_by_id, orders_by_number)
        )

    group_comparisons = {}
    for line, source in visible:
        status, order, basis = resolve_issue_order(line, source, orders_by_id, orders_by_number, exact_lines)
        if order is None:
            comparisons[line.issue_line_id] = _comparison(status)
            continue
        group = (order.id, line.part_id)
        if actual_groups.get(line.issue_line_id) != group:
            comparisons[line.issue_line_id] = _comparison("demand_not_found")
            continue
        if group not in group_comparisons:
            group_comparisons[group] = _group_demand(order, demand_by_group[group])
        status, demand = group_comparisons[group]
        if status == "matched" and group in groups_with_unresolved_issues:
            status = "group_has_unresolved_issues"
        comparisons[line.issue_line_id] = _comparison(
            status, order_no=order.order_no, basis=basis, demand=demand, issued=issued_by_group[group],
        )
    return comparisons
