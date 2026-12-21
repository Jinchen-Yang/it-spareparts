"""Bind non-delivery issue references under the project's existing write locks."""

from collections import defaultdict

from sqlalchemy import or_, select, tuple_

from app.config import ACTIVE_STATUS
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.models.maintenance_project_operations import (
    MaintenanceProjectOperationAudit,
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services.maintenance_demand_issue_comparison import project_order_candidates


def demand_candidates_by_number(db, project_id, numbers, *, unnumbered_ids=()):
    grouped = defaultdict(list)
    numbers = {number for number in numbers if number}
    ids = {raw_id for raw_id in unnumbered_ids if raw_id}
    if numbers or ids:
        for row in db.execute(project_order_candidates([project_id]).where(or_(
            FMaintenanceOrder.order_no.in_(numbers), FMaintenanceOrder.raw_order_id.in_(ids),
        ))):
            # ID 不能替代已印出的单号。只有数据库中确实未编号的单才进入空号候选。
            grouped[row.order_no if (row.order_no or "").strip() else None].append(row)
    return grouped


def active_identity(candidates, requested_id=None):
    if requested_id:
        candidates = [row for row in candidates if row.raw_order_id == requested_id]
    if len(candidates) == 1:
        row = candidates[0]
        if not row.voided and row.data_status == ACTIVE_STATUS:
            return row.raw_order_id
    return None


def retained_source_line(db, line, source_order_id, part_id):
    """A header re-selection preserves only a matching stable detail."""
    if not line or not line.source_line_id or not source_order_id:
        return None
    return db.scalar(select(FMaintenanceLine.raw_line_id).join(
        FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id,
    ).where(
        FMaintenanceLine.raw_line_id == line.source_line_id,
        FMaintenanceLine.part_id == part_id,
        FMaintenanceOrder.raw_order_id == source_order_id,
    ))


def flag_legacy_issue_orders(db, *, incoming, remounted, locked_projects, operated_by, batch_id):
    """Keep a number-only legacy reference on the old project during rename/remount.

    Called inside the same per-order savepoint as the upsert. Never change the
    historical printed number, project or any delivery-backed identity.
    """
    if not locked_projects:
        return
    changing = {
        (row.project_id, row.order_no)
        for row in db.execute(project_order_candidates(locked_projects).where(
            FMaintenanceOrder.raw_order_id.in_(incoming)
        ))
        if row.order_no and not row.voided and (
            row.raw_order_id in remounted or incoming[row.raw_order_id] != row.order_no
        )
    }
    if not changing:
        return
    # 与迁移一致，仅凭历史单号无法证明原始关联，即使改号前当前项目只有一单。
    issue, line = MaintenanceSiteIssue, MaintenanceSiteIssueLine
    rows = db.execute(
        select(issue, line).join(line, line.issue_id == issue.issue_id).where(
            tuple_(issue.project_id, line.demand_order_no).in_(list(changing)),
            issue.source.in_(("workbook", "legacy", "page_manual", "direct_api")),
            issue.normalized_status.in_(("confirmed", "corrected")),
            line.is_active.is_(True), line.delivery_line_id.is_(None),
            line.source_line_id.is_(None), line.source_order_id.is_(None), line.demand_link_pending.is_(False),
        ).order_by(issue.issue_id, line.issue_line_id).with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    touched = set()
    for header, detail in rows:
        if header.issue_id not in touched:
            header.version += 1
            touched.add(header.issue_id)
        detail.demand_link_pending = True
        detail.version += 1
        db.add(MaintenanceProjectOperationAudit(
            project_id=header.project_id, entity_type="site_issue_line",
            entity_id=detail.issue_line_id, action="review_demand_identity",
            before_json={"demand_order_no": detail.demand_order_no, "source_order_id": None,
                         "demand_link_pending": False, "version": detail.version - 1},
            after_json={"demand_order_no": detail.demand_order_no, "source_order_id": detail.source_order_id,
                        "demand_link_pending": detail.demand_link_pending,
                        "version": detail.version, "batch_id": str(batch_id)},
            reason="需求单改号或改挂前标记仅有单号的领用行待核对", operated_by=operated_by,
        ))
    if touched:
        db.flush()
