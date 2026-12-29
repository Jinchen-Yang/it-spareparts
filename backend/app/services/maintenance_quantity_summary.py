"""D-0079 当前累计数量。拆开查询需求、领用和返还，避免多对多重复计数。"""

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, load_only

from app.config import ACTIVE_STATUS, get_settings
from app.models.dimensions import DimPart
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.models.maintenance_bad_return import MaintenanceReturnObligation
from app.models.maintenance_doc_import import MaintenanceRkdReturnLine
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.models.master_data import ProductCategory
from app.services.maintenance_demand_issue_comparison import (
    project_order_candidates,
    resolve_issue_order,
    unresolved_issue_candidates,
)
from app.services.maintenance_return_request_summary import (
    DemandReturnSummary,
    ReturnSummaryError,
)
from app.services.maintenance_site_return_requirements import line_return_requirement

ZERO = Decimal(0)


@dataclass
class _Quantities:
    demand_qty: Decimal | None = ZERO
    issued_qty: Decimal = ZERO
    unused_qty: Decimal = ZERO
    required_qty: Decimal = ZERO
    exempt_qty: Decimal = ZERO
    replaced_qty: Decimal = ZERO
    unclassified_qty: Decimal = ZERO
    pending_requirement_qty: Decimal = ZERO
    unlinked_issue_qty: Decimal = ZERO
    unlinked_receipt_qty: Decimal = ZERO
    review_required_count: int = 0
    requirement_mismatch_count: int = 0
    ownership_conflicts: int = 0
    pending_order_count: int = 0

    @property
    def returned_qty(self) -> Decimal:
        """实收总数包括尚未分类的退回，只有已返旧件能抵扣应返旧件。"""
        return self.replaced_qty + self.unused_qty + self.unclassified_qty

    @property
    def remaining(self):
        if self.demand_qty is None or self.unclassified_qty or not self.unused_qty.is_finite():
            return None
        remaining = self.demand_qty - self.issued_qty - self.unused_qty
        return remaining if remaining >= ZERO else None

    @property
    def pending(self):
        if (self.unclassified_qty or self.pending_requirement_qty or self.requirement_mismatch_count
                or not self.replaced_qty.is_finite()
                or self.required_qty + self.exempt_qty != self.issued_qty):
            return None
        pending = self.required_qty - self.replaced_qty
        return pending if pending >= ZERO else None

    def include(self, order):
        # 本项目已关联整单的数量累加到未关联事实之上，不丢弃超量。
        if self.demand_qty is None or order.demand_qty is None:
            self.demand_qty = None
        else:
            self.demand_qty += order.demand_qty
        self.issued_qty += order.issued_qty
        self.unused_qty += order.unused_qty
        self.required_qty += order.required_qty
        self.exempt_qty += order.exempt_qty
        self.replaced_qty += order.replaced_qty
        self.unclassified_qty += order.unclassified_qty
        self.pending_requirement_qty += order.pending_requirement_qty
        self.review_required_count += order.review_required_count
        self.requirement_mismatch_count += order.requirement_mismatch_count
        self.ownership_conflicts += order.ownership_conflicts
        if order.pending and not order.ownership_conflicts:
            self.pending_order_count += 1

    def to_dict(self, *, demand_conflict=False, return_conflict=False) -> dict:
        remaining = None if demand_conflict else self.remaining
        pending = None if return_conflict else self.pending
        quantities = asdict(self)
        counts = {key: quantities.pop(key) for key in (
            "ownership_conflicts", "pending_order_count", "review_required_count", "requirement_mismatch_count",
        )}
        quantities.update(remaining_demand_qty=remaining, pending_return_qty=pending)
        return {
            **{key: format(value, ".3f") if value is not None and value.is_finite() else None
               for key, value in quantities.items()},
            **counts,
            "needs_review": bool(remaining is None or pending is None or self.review_required_count
                                 or self.ownership_conflicts or self.unlinked_receipt_qty or self.unlinked_issue_qty),
        }


def _order_index(db, project_ids, selected):
    """只在项目墙聚合需求。整单读侧复用 D-31 的基数，取同号候选不受分页影响。"""
    stmt = project_order_candidates(project_ids)
    if selected is not None:
        stmt = stmt.where(or_(
            FMaintenanceOrder.raw_order_id.in_(selected),
            FMaintenanceOrder.order_no.in_({s.order_no for s in selected.values() if s.order_no}),
        ))
    else:
        line = FMaintenanceLine
        orders = stmt.subquery()
        receipt = MaintenanceRkdReturnLine
        source = orders.outerjoin(line, and_(
            line.order_id == orders.c.id, line.is_active.is_(True),
        ))
        group_by = list(orders.c)
        if get_settings().maintenance_batch_receipt_conflicts:
            # 每张原单只连接一行，避免实收笔数放大需求量。归属两端都等于本项目
            # 才能排除跨项目冲突；范围外的实收只参与判定，不返回其项目或数量。
            owners = select(
                receipt.source_order_id,
                func.min(receipt.project_id).label("first_project"),
                func.max(receipt.project_id).label("last_project"),
            ).where(
                receipt.line_status == "active", receipt.source_order_id.is_not(None),
            ).group_by(receipt.source_order_id).subquery()
            source = source.outerjoin(owners, owners.c.source_order_id == orders.c.raw_order_id)
            group_by.extend((owners.c.first_project, owners.c.last_project))
            conflict = func.coalesce(or_(
                owners.c.first_project != orders.c.project_id,
                owners.c.last_project != orders.c.project_id,
            ), False)
        else:
            conflict = select(1).where(
                receipt.source_order_id == orders.c.raw_order_id,
                receipt.project_id != orders.c.project_id, receipt.line_status == "active",
            ).exists()
        stmt = select(
            orders, conflict.label("ownership_conflict"),
            func.sum(func.coalesce(line.qty, ZERO)).label("quantity"),
            func.min(line.qty).label("minimum"),
            func.count(line.id).label("line_count"),
        ).select_from(source).group_by(*group_by)

    by_id = defaultdict(dict)
    by_number = defaultdict(lambda: defaultdict(list))
    totals = {}
    for order in db.execute(stmt):
        pid = order.project_id
        by_id[pid][order.raw_order_id] = order
        if order.order_no:
            by_number[pid][order.order_no].append(order)
        if order.voided or order.data_status != ACTIVE_STATUS:
            continue
        if selected is not None:
            summary = selected.get(order.raw_order_id)
            if summary is None or summary.project_id != pid:
                continue
            demand = summary.demand_qty
        else:
            demand = order.quantity
            if (not order.line_count or not demand.is_finite()
                    or (order.minimum is not None and order.minimum < ZERO)):
                demand = None
        totals[pid, order.raw_order_id] = _Quantities(
            demand, ownership_conflicts=int(selected is None and order.ownership_conflict),
        )
    return by_id, by_number, totals


@dataclass
class PartActuals:
    # 未解析到备件主键的退回只在异常行显示原文，不能通过 PN 文本关联。
    groups: dict[tuple[str | None, int | None, str | None], _Quantities] = field(default_factory=dict)
    unresolved: set[tuple[str, int]] = field(default_factory=set)
    conflicts: set[str] = field(default_factory=set)


def _actuals(db, project_ids, *, projects=None, selected=None, review=None, parts: PartActuals | None = None):
    """Project totals include unlinked facts. Order totals require a proven link."""
    by_id, by_number, totals = _order_index(db, project_ids, selected)

    if review is not None:
        review.orders = {key: (by_id[pid][key].order_no, total) for (pid, key), total in totals.items()}

    def target(project_id, order, part_id=None, pn=None):
        linked = order is not None and (project_id, order.raw_order_id) in totals
        if parts is not None:
            key = (order.raw_order_id if linked else None, part_id, pn if part_id is None else None)
            if key not in parts.groups:
                parts.groups[key] = _Quantities(demand_qty=None)
            return parts.groups[key], linked
        if linked:
            return totals[project_id, order.raw_order_id], True
        return (projects[project_id] if projects is not None else None), False

    issue, line = MaintenanceSiteIssue, MaintenanceSiteIssueLine
    obligation, demand = MaintenanceReturnObligation, FMaintenanceLine
    issues = select(
        issue.project_id, issue.source, MaintenanceProject.no_return_default,
        line, ProductCategory, obligation, demand.order_id, demand.part_id,
    ).select_from(line).join(issue, issue.issue_id == line.issue_id).join(
        MaintenanceProject, MaintenanceProject.project_id == issue.project_id,
    ).outerjoin(DimPart, DimPart.id == line.part_id).outerjoin(
        ProductCategory, ProductCategory.id == DimPart.category_id,
    ).outerjoin(obligation, and_(
        obligation.issue_id == issue.issue_id, obligation.delivery_line_id == line.delivery_line_id,
        obligation.issue_line_id == line.issue_line_id, obligation.is_active.is_(True),
    )).outerjoin(demand, demand.raw_line_id == line.source_line_id).where(
        issue.project_id.in_(project_ids), issue.status_mapping_state == "mapped",
        issue.normalized_status.in_(("confirmed", "corrected")), line.is_active.is_(True),
    ).options(load_only(
        line.issue_line_id, line.source_order_id, line.source_line_id, line.demand_order_no,
        line.demand_link_pending, line.warehouse_demand_order_id, line.delivery_line_id, line.part_id, line.is_active, line.quantity, line.no_return,
    ))
    receipt = MaintenanceRkdReturnLine
    receipts = select(
        receipt.project_id, receipt.source_order_id, receipt.return_type, func.sum(receipt.qty),
        func.count().filter(receipt.review_required.is_(True)),
    ).where(receipt.project_id.in_(project_ids), receipt.line_status == "active").group_by(
        receipt.project_id, receipt.source_order_id, receipt.return_type,
    )
    if parts is not None:
        receipts = receipts.add_columns(receipt.part_id, receipt.pn).group_by(receipt.part_id, receipt.pn)
    if review is not None:
        issues = issues.add_columns(func.coalesce(issue.display_no, issue.issue_no), line.pn)
        receipts = receipts.add_columns(
            receipt.rkd_line_id, receipt.head_no, receipt.pn,
        ).group_by(receipt.rkd_line_id)
    if selected is not None:
        issues = issues.where(or_(
            line.source_order_id.in_(selected),
            line.warehouse_demand_order_id.in_(selected),
            line.demand_order_no.in_({s.order_no for s in selected.values() if s.order_no}),
        ))
        receipts = receipts.where(receipt.source_order_id.in_(selected))

    for row in db.execute(issues.execution_options(yield_per=500)):
        pid, source, default, actual, category, frozen, exact_order_id, _, *detail = row
        exact = {actual.source_line_id: row} if exact_order_id is not None else {}
        status, order, _ = resolve_issue_order(actual, source, by_id[pid], by_number[pid], exact)
        if parts is not None and order is None:
            parts.unresolved.update(
                (candidate.raw_order_id, actual.part_id)
                for candidate in unresolved_issue_candidates(actual, by_id[pid], by_number[pid])
            )
        total, linked = target(pid, order, actual.part_id)
        if total is None:
            continue
        requirement = line_return_requirement(actual, category, frozen, default)
        mismatch = frozen is not None and frozen.source_quantity != actual.quantity
        total.requirement_mismatch_count += int(mismatch)
        total.issued_qty += actual.quantity
        total.required_qty += Decimal(requirement["required_quantity"])
        total.exempt_qty += Decimal(requirement["exempt_quantity"])
        total.pending_requirement_qty += Decimal(requirement["pending_quantity"])
        if not linked:
            total.unlinked_issue_qty += actual.quantity

        if review is not None:
            review.issue(actual, *detail, order.raw_order_id if linked else None, status, requirement, mismatch)

    for pid, source_id, kind, qty, pending_count, *detail in db.execute(receipts):
        part_id, pn = detail if parts is not None else (None, None)
        total, linked = target(pid, by_id[pid].get(source_id), part_id, pn)
        if total is None:
            continue
        total.review_required_count += pending_count
        if review is not None:
            review.receipt(*detail, source_id if linked else None, qty, kind, pending_count, bool(source_id))
        if kind == "unused":
            total.unused_qty += qty
        elif kind == "replaced":
            total.replaced_qty += qty
        else:
            total.unclassified_qty += qty
        if not linked:
            total.unlinked_receipt_qty += qty

    return totals


def project_part_actuals(db: Session, project_id: str):
    """D-0080 只改变归组粒度，原单认定、冻结义务和两类返还使用 D-0079 的同一条读取路径。"""
    parts = PartActuals()
    with db.no_autoflush:
        orders = _actuals(db, [project_id], parts=parts)
    parts.conflicts = {oid for (_, oid), order in orders.items() if order.ownership_conflicts}
    return parts


def project_quantities(db: Session, project_ids: list[str], *, wbdd_ready: bool, review=None) -> dict[str, dict]:
    if not project_ids:
        return {}
    projects = {pid: _Quantities(ZERO if wbdd_ready else None) for pid in project_ids}
    with db.no_autoflush:
        orders = _actuals(db, project_ids, projects=projects, review=review)
    # 逐单核对后再汇总，某单超返不能冲掉另一单的待返。
    demand_conflicts, return_conflicts = set(), set()
    for (pid, _), order in orders.items():
        projects[pid].include(order)
        if order.remaining is None or not order.demand_qty:
            demand_conflicts.add(pid)
        if order.pending is None or order.ownership_conflicts:
            return_conflicts.add(pid)
    if review is not None:
        review.project = projects[project_ids[0]]
    return {
        pid: total.to_dict(demand_conflict=pid in demand_conflicts, return_conflict=pid in return_conflicts)
        for pid, total in projects.items()
    }


def serialize_with_quantities(db: Session, summaries: dict[str, DemandReturnSummary]) -> dict[str, dict]:
    """Enrich authorized UI rows only. Leave the capacity and snapshot contracts unchanged."""
    selected = {key: s for key, s in summaries.items() if s.effective and s.received_qty is not None}
    totals = {}
    if selected:
        try:
            with db.no_autoflush:
                totals = _actuals(db, {s.project_id for s in selected.values()}, selected=selected)
        except SQLAlchemyError as exc:
            raise ReturnSummaryError("summary_unavailable") from exc
    results = {}
    for key, summary in summaries.items():
        total = totals.get((summary.project_id, key))
        progress = None
        # 两次查询之间若刚有收货写入，避免显示与本次整单实收不一致的分类合计。
        if total and total.unused_qty + total.replaced_qty + total.unclassified_qty == summary.received_qty:
            total.pending_order_count = int(bool(total.pending))
            progress = total.to_dict(demand_conflict=not total.demand_qty)
        results[key] = {**summary.to_dict(), "quantity_summary": progress}
    return results
