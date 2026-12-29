"""项目、单据及未归属桶共用的成本聚合。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    MaintenanceManualCostOverride,
)
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services import maintenance_cost_quality
from app.services.query_filters import active_orders
from app.services.maintenance_board.rules import order_date_in_window, restricted


def cost_bundle(
    db: Session,
    *,
    window: tuple[date, date],
    project_id: str | None = None,
    unassigned_only: bool = False,
    can_cost: bool,
    allowed_project_ids: set[str] | None = None,
) -> dict:
    """「已知申请估算成本（含税）」actual/estimated/missing/coverage/quality（§4.3）。

    口径与 services/maintenance_cost_quality 完全一致；缺价不按 0——missing_lines
    单列、quality=incomplete（前端显示「不完整/已知下限」）。
    """
    if not can_cost:
        return restricted()
    stmt = (
        select(*cost_columns())
        .select_from(FMaintenanceLine)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .outerjoin(
            MaintenanceManualCostOverride,
            and_(
                MaintenanceManualCostOverride.line_id == FMaintenanceLine.id,
                MaintenanceManualCostOverride.active.is_(True),
            ),
        )
        .where(order_date_in_window(window), FMaintenanceLine.is_active.is_(True))
    )
    stmt = scope_stmt(
        stmt,
        project_id=project_id,
        unassigned_only=unassigned_only,
        allowed_project_ids=allowed_project_ids,
    )
    stmt = active_orders(stmt, FMaintenanceOrder)
    return bundle_from_row(*db.execute(stmt).one())


def cost_columns():
    """成本五件套的聚合列（复用于全局/逐项目分组查询，口径单一）。

    2026-08-19：合并人工成本覆盖——主表 cost_source='none' 但存在
    maintenance_manual_cost_override 的行，按 override 含税金额×数量计入
    actual 成本（ACTUAL_SOURCES 含 'manual'）；否则人工回填只影响 03 面板，
    看板成本率会漏算。调用方须 outerjoin override（line_id 唯一，不翻倍）。
    """
    return _cost_columns_for_basis("inc")


def _cost_columns_for_basis(basis: str):
    """Aggregate one normalized tax basis with active-manual/net-qty semantics."""
    normalized_amount = (
        FMaintenanceLine.cost_amount_inc_tax
        if basis == "inc"
        else FMaintenanceLine.cost_amount_ex_tax
    )
    manual_unit = (
        MaintenanceManualCostOverride.unit_cost_inc_tax
        if basis == "inc"
        else MaintenanceManualCostOverride.unit_cost_ex_tax
    )
    amount, actual_known, estimated_known, _missing = (
        maintenance_cost_quality.sql_normalized_line_cost(
            source_column=FMaintenanceLine.cost_source,
            tax_basis_column=FMaintenanceLine.cost_tax_basis,
            legacy_amount_column=FMaintenanceLine.cost_amount,
            normalized_amount_column=normalized_amount,
            normalized_basis=basis,
            anomaly_flags_column=FMaintenanceLine.anomaly_flags,
            qty_column=FMaintenanceLine.qty,
            return_qty_column=FMaintenanceLine.return_qty,
            manual_unit_cost_column=manual_unit,
            manual_active_column=MaintenanceManualCostOverride.active,
        )
    )
    return (
        func.coalesce(func.sum(case((actual_known, amount), else_=0)), 0),
        func.coalesce(func.sum(case((estimated_known, amount), else_=0)), 0),
        func.count(case((actual_known, 1))),
        func.count(case((estimated_known, 1))),
        func.count(FMaintenanceLine.id),
    )


def _normalized_inc_cost_tier_predicates():
    """Boss board 含税成本统一复用 normalized-inc 严格质量真值。"""
    return maintenance_cost_quality.sql_normalized_tax_tier_predicates(
        FMaintenanceLine.cost_source,
        FMaintenanceLine.cost_tax_basis,
        FMaintenanceLine.cost_amount,
        FMaintenanceLine.cost_amount_inc_tax,
        normalized_basis="inc",
        anomaly_flags_column=FMaintenanceLine.anomaly_flags,
    )


def bundle_from_row(
    actual, estimated, actual_lines, estimated_lines, total_lines
) -> dict:
    line_count = int(total_lines)
    # 没有有效明细时，SUM 的 0 只是 SQL 单位元，不是“真实成本为 0”。这既可能
    # 是空项目，也可能是有 WBDD 单头但明细被作废/未导入；两者都必须不可判定。
    known = None if line_count == 0 else (actual or 0) + (estimated or 0)
    known_lines = int(actual_lines) + int(estimated_lines)
    missing_lines = max(0, line_count - known_lines)
    coverage = round(known_lines / line_count * 100, 1) if line_count else None
    if line_count == 0 or missing_lines:
        quality = "incomplete"
    elif estimated_lines:
        quality = "contains_estimate"
    else:
        quality = "actual_only"
    return {
        # 有缺价行时数值只是“已知下限”，不是完整 ready。保留 value 让前端
        # 展示已知金额与缺口，但完全缺价时不得再被解释成真实 0。
        "state": "partial" if quality == "incomplete" else "ready",
        "value": {
            "actual_amount": actual,
            "estimated_amount": estimated,
            "known_amount": known,
            "missing_lines": missing_lines,
            "coverage_pct": coverage,
            "quality": quality,
        },
        "as_of": None,
    }


def cost_bundles_by_project(
    db: Session, *, window: tuple[date, date], project_ids: list[str], can_cost: bool
) -> dict:
    """本页全部项目的成本五件套：**一次分组查询**（M3-4 禁 N+1）。"""
    if not can_cost:
        return {pid: restricted() for pid in project_ids}
    if not project_ids:
        return {}
    active = and_(
        MaintenanceSourceOrderAssignment.source_order_id
        == FMaintenanceOrder.raw_order_id,
        MaintenanceSourceOrderAssignment.is_active.is_(True),
    )
    statement = (
        select(MaintenanceSourceOrderAssignment.project_id, *cost_columns())
        .select_from(FMaintenanceLine)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .outerjoin(
            MaintenanceManualCostOverride,
            and_(
                MaintenanceManualCostOverride.line_id == FMaintenanceLine.id,
                MaintenanceManualCostOverride.active.is_(True),
            ),
        )
        .join(MaintenanceSourceOrderAssignment, active)
        .where(
            MaintenanceSourceOrderAssignment.project_id.in_(project_ids),
            order_date_in_window(window),
            FMaintenanceLine.is_active.is_(True),
        )
        .group_by(MaintenanceSourceOrderAssignment.project_id)
    )
    rows = db.execute(active_orders(statement, FMaintenanceOrder)).all()
    found = {row[0]: bundle_from_row(*row[1:]) for row in rows}
    # 本页无成本行的项目也要给出恒定形状（0 行 → incomplete，不是缺字段）
    empty = bundle_from_row(0, 0, 0, 0, 0)
    return {pid: found.get(pid, empty) for pid in project_ids}


def order_cost_bundles(db: Session, order_ids: list[int], *, can_cost: bool) -> dict:
    """本页全部单据的成本五件套与行数：**一次分组查询**。"""
    if not order_ids:
        return {}
    if not can_cost:
        counts = db.execute(
            select(FMaintenanceLine.order_id, func.count(FMaintenanceLine.id))
            .where(
                FMaintenanceLine.order_id.in_(order_ids),
                FMaintenanceLine.is_active.is_(True),
            )
            .group_by(FMaintenanceLine.order_id)
        ).all()
        line_counts = {oid: int(n) for oid, n in counts}
        return {oid: (restricted(), line_counts.get(oid, 0)) for oid in order_ids}
    rows = db.execute(
        select(FMaintenanceLine.order_id, *cost_columns())
        .outerjoin(
            MaintenanceManualCostOverride,
            and_(
                MaintenanceManualCostOverride.line_id == FMaintenanceLine.id,
                MaintenanceManualCostOverride.active.is_(True),
            ),
        )
        .where(
            FMaintenanceLine.order_id.in_(order_ids),
            FMaintenanceLine.is_active.is_(True),
        )
        .group_by(FMaintenanceLine.order_id)
    ).all()
    found = {row[0]: (bundle_from_row(*row[1:]), int(row[5])) for row in rows}
    empty = (bundle_from_row(0, 0, 0, 0, 0), 0)
    return {oid: found.get(oid, empty) for oid in order_ids}


def scope_stmt(
    stmt,
    *,
    project_id: str | None,
    unassigned_only: bool,
    allowed_project_ids: set[str] | None = None,
):
    """按项目归属收敛语句：项目桶 / 未归属桶 / 全局。"""
    active = and_(
        MaintenanceSourceOrderAssignment.source_order_id
        == FMaintenanceOrder.raw_order_id,
        MaintenanceSourceOrderAssignment.is_active.is_(True),
    )
    if unassigned_only:
        return stmt.outerjoin(MaintenanceSourceOrderAssignment, active).where(
            MaintenanceSourceOrderAssignment.assignment_id.is_(None)
        )
    if project_id:
        return stmt.join(MaintenanceSourceOrderAssignment, active).where(
            MaintenanceSourceOrderAssignment.project_id == project_id
        )
    if allowed_project_ids is not None:
        return stmt.join(MaintenanceSourceOrderAssignment, active).where(
            MaintenanceSourceOrderAssignment.project_id.in_(allowed_project_ids or {""})
        )
    return stmt


def card_cost_ex_tax(
    db: Session, window: tuple[date, date], project_ids: list[str]
) -> dict[str, dict]:
    """备件成本（未税）——与含税卡片复用同一严格成本五件套。"""
    if not project_ids:
        return {}
    active = and_(
        MaintenanceSourceOrderAssignment.source_order_id
        == FMaintenanceOrder.raw_order_id,
        MaintenanceSourceOrderAssignment.is_active.is_(True),
    )
    statement = (
        select(
            MaintenanceSourceOrderAssignment.project_id,
            *_cost_columns_for_basis("ex"),
        )
        .select_from(FMaintenanceLine)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .outerjoin(
            MaintenanceManualCostOverride,
            and_(
                MaintenanceManualCostOverride.line_id == FMaintenanceLine.id,
                MaintenanceManualCostOverride.active.is_(True),
            ),
        )
        .join(MaintenanceSourceOrderAssignment, active)
        .where(
            MaintenanceSourceOrderAssignment.project_id.in_(project_ids),
            order_date_in_window(window),
            FMaintenanceLine.is_active.is_(True),
        )
        .group_by(MaintenanceSourceOrderAssignment.project_id)
    )
    rows = db.execute(active_orders(statement, FMaintenanceOrder)).all()
    return {row[0]: bundle_from_row(*row[1:]) for row in rows}
