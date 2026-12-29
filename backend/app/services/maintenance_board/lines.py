"""需求单项目归属与明细行证据。"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    MaintenanceManualCostOverride,
)
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.security import UserContext
from app.services import maintenance_boss_facts, maintenance_cost_quality
from app.services.maintenance_board.rules import can_view_cost, ready, restricted


def project_exists(db: Session, *, project_id: str) -> bool:
    """项目主档是否存在（含归档）。不存在的 id 一律 404，不返回空列表冒充成功。"""
    return (
        db.execute(
            select(func.count(MaintenanceProject.project_id)).where(
                MaintenanceProject.project_id == project_id
            )
        ).scalar_one()
        > 0
    )


def order_exists(db: Session, *, source_order_id: str) -> bool:
    return (
        db.execute(
            select(func.count(FMaintenanceOrder.id)).where(
                FMaintenanceOrder.raw_order_id == source_order_id
            )
        ).scalar_one()
        > 0
    )


def order_project_id(db: Session, *, source_order_id: str) -> str | None:
    """单据当前的活跃归属项目；未归属返回 None（供 API 层做范围校验）。"""
    return db.execute(
        select(MaintenanceSourceOrderAssignment.project_id)
        .join(
            FMaintenanceOrder,
            FMaintenanceOrder.raw_order_id
            == MaintenanceSourceOrderAssignment.source_order_id,
        )
        .where(
            FMaintenanceOrder.raw_order_id == source_order_id,
            MaintenanceSourceOrderAssignment.is_active.is_(True),
        )
    ).scalar_one_or_none()


def order_lines(
    db: Session,
    *,
    user_ctx: UserContext,
    source_order_id: str,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    """PN 证据行：流转状态列原样，成本列按权限包信封。"""
    can_cost = can_view_cost(user_ctx)
    order = db.execute(
        select(FMaintenanceOrder).where(
            FMaintenanceOrder.raw_order_id == source_order_id
        )
    ).scalar_one_or_none()
    if order is None:
        return {"rows": [], "total": 0, "page": page, "page_size": page_size}
    total = int(
        db.execute(
            select(func.count(FMaintenanceLine.id)).where(
                FMaintenanceLine.order_id == order.id,
                FMaintenanceLine.is_active.is_(True),
            )
        ).scalar_one()
    )
    rows = (
        db.execute(
            select(FMaintenanceLine)
            .where(
                FMaintenanceLine.order_id == order.id,
                FMaintenanceLine.is_active.is_(True),
            )
            .order_by(FMaintenanceLine.line_no, FMaintenanceLine.raw_line_id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    line_ids = [line.id for line in rows]
    overrides = {
        override.line_id: override
        for override in db.scalars(
            select(MaintenanceManualCostOverride).where(
                MaintenanceManualCostOverride.line_id.in_(line_ids or {-1}),
                MaintenanceManualCostOverride.active.is_(True),
            )
        )
    }
    pools = maintenance_boss_facts.pool_membership(
        db, {ln.pn_std for ln in rows if ln.pn_std}
    )
    # 认不出型号时不断言「不在池」（铁律 5）：in_pool=None 表示无法判断
    no_pool = {"in_pool": False, "pool_name": None, "pool_status": None}
    unknown_pool = {"in_pool": None, "pool_name": None, "pool_status": None}
    out = []
    for ln in rows:
        out.append(
            {
                "raw_line_id": ln.raw_line_id,
                "pn_std": ln.pn_std,
                "pn_raw": ln.pn_raw,
                # 归档池在前端是黄色警示（plan §4.5）
                "pool": (
                    pools.get(ln.pn_std, dict(no_pool))
                    if ln.pn_std
                    else dict(unknown_pool)
                ),
                "description": ln.description,
                "qty": ln.qty,
                "return_qty": ln.return_qty,
                # 14 个流转状态列原样（铁律 3：不计算、不标注）
                "purchase_qty": ln.purchase_qty,
                "purchased_qty": ln.purchased_qty,
                "pending_purchase_qty": ln.pending_purchase_qty,
                "direct_ship_qty": ln.direct_ship_qty,
                "warehouse_need_qty": ln.warehouse_need_qty,
                "warehouse_shipped_qty": ln.warehouse_shipped_qty,
                "supplied_qty": ln.supplied_qty,
                "pending_supply_qty": ln.pending_supply_qty,
                "returned_qty": ln.returned_qty,
                "pending_return_qty": ln.pending_return_qty,
                "consumed_qty": ln.consumed_qty,
                "demand_pending_return_qty": ln.demand_pending_return_qty,
                "change_warehouse_purchase_qty": ln.change_warehouse_purchase_qty,
                "return_old_part": ln.return_old_part,
                # D-0050：个别调整发货仓原文（可能是仓库名，不等于布尔标记）
                "adjust_warehouse_raw": ln.adjust_warehouse_raw,
                "serial_numbers": ln.serial_numbers,
                **_line_costs(ln, overrides.get(ln.id), can_cost=can_cost),
            }
        )
    return {"rows": out, "total": total, "page": page, "page_size": page_size}


def _line_costs(
    ln: FMaintenanceLine, override: MaintenanceManualCostOverride | None, *, can_cost: bool,
) -> dict:
    """成本与取价来源同属成本数据组，无权限时所有字段都返回 restricted。"""
    inc = maintenance_cost_quality.normalized_line_cost(
        source=ln.cost_source,
        tax_basis=ln.cost_tax_basis,
        legacy_amount=ln.cost_amount,
        normalized_amount=ln.cost_amount_inc_tax,
        normalized_basis="inc",
        anomaly_flags=ln.anomaly_flags,
        qty=ln.qty,
        return_qty=ln.return_qty,
        manual_unit_cost=(override.unit_cost_inc_tax if override else None),
        manual_active=override is not None,
    )
    ex = maintenance_cost_quality.normalized_line_cost(
        source=ln.cost_source,
        tax_basis=ln.cost_tax_basis,
        legacy_amount=ln.cost_amount,
        normalized_amount=ln.cost_amount_ex_tax,
        normalized_basis="ex",
        anomaly_flags=ln.anomaly_flags,
        qty=ln.qty,
        return_qty=ln.return_qty,
        manual_unit_cost=(override.unit_cost_ex_tax if override else None),
        manual_active=override is not None,
    )
    resolved_source = inc["source"] if inc["tier"] != "missing" else None

    def cost_stat(value, tier):
        if not can_cost:
            return restricted()
        envelope = ready(value)
        if tier == "missing":
            envelope["state"] = "partial"
        return envelope

    return {
        "known_apply_cost_inc_tax": (cost_stat(inc["amount"], inc["tier"])),
        "unit_cost_ex_tax": cost_stat(
            (
                override.unit_cost_ex_tax
                if ex["source"] == "manual" and override
                else ln.unit_cost_ex_tax
                if ex["tier"] != "missing"
                else None
            ),
            ex["tier"],
        ),
        "unit_cost_inc_tax": cost_stat(
            (
                override.unit_cost_inc_tax
                if inc["source"] == "manual" and override
                else ln.unit_cost_inc_tax
                if inc["tier"] != "missing"
                else None
            ),
            inc["tier"],
        ),
        "cost_source": cost_stat(resolved_source, inc["tier"]),
        "confidence": cost_stat(
            "high" if resolved_source == "manual" else ln.confidence,
            inc["tier"],
        ),
    }
