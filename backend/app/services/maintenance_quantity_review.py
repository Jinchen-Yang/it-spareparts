"""数量核对下钻。仅收集本次已授权的单项目记录，不另建一份待办状态。"""

from collections import Counter
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config, permissions
from app.models.maintenance_doc_import import MaintenanceRkdReturnLine
from app.models.maintenance_project import MaintenanceProject
from app.security import FULL_SCOPE_ROLES, UserContext
from app.services.maintenance_project_assignments import owned_project_ids
from app.services.maintenance_quantity_summary import _Quantities, project_quantities
from app.services.maintenance_source_health import source_health


def quantity_review_scope(db: Session, ctx: UserContext) -> set[str] | None:
    """按项目直达权限批量判断原单可见范围，展示板可见并不代表有权看原单。"""
    if config.ENABLE_RBAC and not permissions.page_permission_allowed(
        role=ctx.role, permission_map=ctx.permissions, page_key="page_maintenance",
    ):
        return set()
    if ctx.role in FULL_SCOPE_ROLES:
        return None
    projects = owned_project_ids(ctx)
    if ctx.salesperson_name:
        projects = projects.union(select(MaintenanceProject.project_id).where(
            MaintenanceProject.salesperson == ctx.salesperson_name,
        ))
    return set(db.scalars(projects))


def _row(kind, key, number, pn, order_id, qty, reasons, *, project_id=None):
    return {
        "kind": kind, "id": key, "number": number, "pn": pn, "order_id": order_id,
        "qty": format(qty, "f") if qty is not None and qty.is_finite() else None,
        "reasons": reasons, "project_id": project_id,
    }


def _excess(total):
    reasons = []
    if (total.demand_qty is not None and total.unused_qty.is_finite()
            and total.issued_qty + total.unused_qty > total.demand_qty):
        reasons.append("excess_demand")
    if (total.replaced_qty.is_finite() and not total.pending_requirement_qty
            and total.replaced_qty > total.required_qty):
        reasons.append("excess_return")
    return reasons


class _Review:
    """汇总时记录来源，在知道整单是否超量后再决定展示哪些行。"""

    project: _Quantities
    orders: dict[str, tuple[str | None, _Quantities]]

    def __init__(self):
        self.lines = []

    def issue(self, line, number, pn, order_id, status, requirement, mismatch):
        reasons = []
        if not order_id:
            reasons.append("unlinked_issue" if status == "missing_order_reference" else "issue_conflict")
        if Decimal(requirement["pending_quantity"]):
            reasons.append("requirement")
        if mismatch:
            reasons.append("requirement_mismatch")
        row = _row("issue", line.issue_line_id, number, pn, order_id, line.quantity, reasons)
        row["warehouse"] = bool(line.delivery_line_id)
        self.lines.append((row, {"excess_demand", "excess_return"}))

    def receipt(self, key, number, pn, order_id, qty, kind, pending, has_reference):
        reasons = []
        if not order_id:
            reasons.append("receipt_conflict" if has_reference else "unlinked_receipt")
        if kind not in {"unused", "replaced"}:
            reasons.append("classification")
        if pending:
            reasons.append("quantity")
        if not qty.is_finite():
            reasons.append("invalid_receipt")
        related = {"unused": "excess_demand", "replaced": "excess_return"}.get(kind)
        self.lines.append((_row("receipt", key, number, pn, order_id, qty, reasons), {related}))

    def rows(self, db, project_id, allowed, can_view_issues):
        rows = []
        excess = {}
        conflicts = []
        for key, (number, total) in self.orders.items():
            excess[key] = _excess(total)
            reasons = list(excess[key])
            if not total.demand_qty:
                reasons.append("demand_basis")
            if total.ownership_conflicts:
                conflicts.append(key)
                reasons.append("ownership")
            if reasons:
                rows.append(_row("demand", key, number, None, key, total.demand_qty, reasons))
        if self.project.demand_qty is None and all(t.demand_qty is not None for _, t in self.orders.values()):
            rows.append(_row("sync", project_id, None, None, None, None, ["missing_source"]))
        elif not self.orders and (self.project.issued_qty or self.project.unused_qty):
            rows.append(_row("sync", project_id, None, None, None, None, ["missing_demand"]))
        # 当前无权访问的原项目只提示归属冲突，不暴露项目号、实收行或数量。
        if conflicts:
            r = MaintenanceRkdReturnLine
            stmt = select(
                r.project_id, r.rkd_line_id, r.head_no, r.pn, r.source_order_id, r.qty,
            ).where(r.source_order_id.in_(conflicts), r.line_status == "active", r.project_id != project_id)
            if allowed is not None:
                stmt = stmt.where(r.project_id.in_(allowed))
            for pid, key, number, pn, order_id, qty in db.execute(stmt):
                rows.append(_row("receipt", key, number, pn, order_id, qty, ["ownership"], project_id=pid))
        hidden = False
        excess[None] = _excess(self.project)
        for row, related in self.lines:
            row["reasons"].extend(code for code in excess[row["order_id"]] if code in related)
            if not row["reasons"]:
                continue
            if row["kind"] == "issue" and not can_view_issues:
                hidden = True
                continue
            rows.append(row)
        if hidden:
            rows.append(_row("restricted", project_id, None, None, None, None, ["restricted"]))
        numbers = Counter(number for number, _ in self.orders.values() if number)
        for row in rows:
            row["order_no"] = self.orders[row["order_id"]][0] if row["order_id"] else None
            row["duplicate_order_no"] = numbers[row["order_no"]] > 1
        return sorted(rows, key=lambda row: (row["order_no"] or "", row["kind"], row["id"]))


def project_quantity_review(db: Session, project_id: str, *, allowed, can_view_issues: bool) -> dict:
    review = _Review()
    ready = source_health(db)["sources"]["wbdd"]["readiness"] != "not_imported"
    project_quantities(db, [project_id], wbdd_ready=ready, review=review)
    return {"rows": review.rows(db, project_id, allowed, can_view_issues)}
