"""按项目批量聚合实收、费用、采购与销售归属。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services.query_filters import active_orders
from app.services.maintenance_board.rules import order_date_in_window


def card_receipt_rates(
    db: Session,
    project_ids: list[str],
    *,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, dict]:
    """Effective receipt quantity / confirmed actual issue quantity in one window."""
    from app.services.maintenance_return_metrics import project_totals, rate_pct

    totals = project_totals(
        db, project_ids=project_ids, date_from=date_from, date_to=date_to,
    )
    result = {}
    for pid in project_ids:
        facts = totals.get(pid, {})
        issued = facts.get("issued_qty", Decimal("0"))
        returned = facts.get("returned_qty", Decimal("0"))
        result[pid] = {
            "returned_qty": format(returned, ".3f") if returned.is_finite() else None,
            "issued_qty": format(issued, ".3f"),
            "rate_pct": rate_pct(returned, issued) if returned.is_finite() else None,
            "state": "ready" if returned.is_finite() and issued > 0 else "basis_incomplete",
        }
    return result


def card_salesperson_modes(db: Session, project_ids: list[str]) -> dict[str, str]:
    """每项目 XSDD 需求单销售众数（2026-08-21 客户反馈：卡片显示销售）。

    台账 salesperson 缺省时的兜底口径，与总表导出 `_project_order_salesperson`
    一致；查询实现在 maintenance_source_assignments.salesperson_modes_by_project
    （与维保负责人自动回填共用同一口径），此处只做转发。
    """
    from app.services import maintenance_source_assignments

    return maintenance_source_assignments.salesperson_modes_by_project(db, project_ids)


def card_expense_and_requisition_costs(
    db: Session, project_ids: list[str], *, as_of: date | None = None,
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """卡片「报销成本 / 已领用成本」（2026-08-22 客户反馈：上卡彩色展示）。

    报销 = 归因表 mapped+approved 的含税额合计（日期 ≤ 今天）；
    领用 = 现场领用行 mapped+confirmed/corrected 的已知含税成本合计。
    与 workspace 指标同一口径（_project_card_from_facts），批量一次查询。
    """
    from app.models.maintenance_project_operations import (
        MaintenanceProjectExpenseAttribution,
    )
    from app.models.maintenance_project_operations import (
        MaintenanceSiteIssue,
        MaintenanceSiteIssueLine,
    )

    if not project_ids:
        return {}, {}
    today = as_of or business_today()
    expense_rows = db.execute(
        select(
            MaintenanceProjectExpenseAttribution.project_id,
            func.coalesce(
                func.sum(MaintenanceProjectExpenseAttribution.amount_inc_tax), 0
            ),
        )
        .where(
            MaintenanceProjectExpenseAttribution.project_id.in_(project_ids),
            MaintenanceProjectExpenseAttribution.status_mapping_state == "mapped",
            MaintenanceProjectExpenseAttribution.normalized_status == "approved",
            MaintenanceProjectExpenseAttribution.ownership_mapping_state == "mapped",
            MaintenanceProjectExpenseAttribution.project_contract_id.is_not(None),
            MaintenanceProjectExpenseAttribution.expense_date <= today,
        )
        .group_by(MaintenanceProjectExpenseAttribution.project_id)
    ).all()
    requisition_rows = db.execute(
        select(
            MaintenanceSiteIssue.project_id,
            func.coalesce(func.sum(MaintenanceSiteIssueLine.cost_amount_inc_tax), 0),
        )
        .select_from(MaintenanceSiteIssueLine)
        .join(
            MaintenanceSiteIssue,
            MaintenanceSiteIssue.issue_id == MaintenanceSiteIssueLine.issue_id,
        )
        .where(
            MaintenanceSiteIssue.project_id.in_(project_ids),
            MaintenanceSiteIssue.status_mapping_state == "mapped",
            MaintenanceSiteIssue.normalized_status.in_(["confirmed", "corrected"]),
            MaintenanceSiteIssue.issue_date <= today,
            MaintenanceSiteIssueLine.is_active.is_(True),
            MaintenanceSiteIssueLine.cost_amount_inc_tax.isnot(None),
        )
        .group_by(MaintenanceSiteIssue.project_id)
    ).all()
    # 有领用行但全无参照价 → None（「—」= 算不出）；完全没有领用行 → 0（可知的零）
    has_lines = {
        pid
        for (pid,) in db.execute(
            select(MaintenanceSiteIssue.project_id)
            .where(
                MaintenanceSiteIssue.project_id.in_(project_ids),
                MaintenanceSiteIssue.status_mapping_state == "mapped",
                MaintenanceSiteIssue.normalized_status.in_(["confirmed", "corrected"]),
                MaintenanceSiteIssue.issue_date <= today,
            )
            .distinct()
        )
    }
    requisition_costs: dict[str, Decimal] = {
        pid: Decimal(v or 0) for pid, v in requisition_rows
    }
    for pid in project_ids:
        if pid not in requisition_costs and pid not in has_lines:
            requisition_costs[pid] = Decimal(0)
    return (
        {pid: Decimal(v or 0) for pid, v in expense_rows},
        requisition_costs,
    )


def card_procured_qty(
    db: Session, window: tuple[date, date], project_ids: list[str]
) -> dict[str, Decimal]:
    """维保备件采购数 = 库房发货 + 直采直发（REQUIREMENTS #41 业务指定公式）。

    这两列在需求单上，属流转状态列家族；#41 是业务对这两列的**明文授权**，
    豁免范围见 PROCURED_QTY_COLUMNS 的注释，其余状态列一律不得入聚合。
    """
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
            func.coalesce(
                func.sum(
                    func.coalesce(FMaintenanceLine.warehouse_shipped_qty, 0)
                    + func.coalesce(FMaintenanceLine.direct_ship_qty, 0)
                ),
                0,
            ),
        )
        .select_from(FMaintenanceLine)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .join(MaintenanceSourceOrderAssignment, active)
        .where(
            MaintenanceSourceOrderAssignment.project_id.in_(project_ids),
            order_date_in_window(window),
            FMaintenanceLine.is_active.is_(True),
        )
        .group_by(MaintenanceSourceOrderAssignment.project_id)
    )
    rows = db.execute(active_orders(statement, FMaintenanceOrder)).all()
    return {pid: Decimal(qty or 0) for pid, qty in rows}


def pre_delivery_counts(db: Session, project_ids: list[str]) -> dict:
    """预交付单计数（方案 B 徽标）：project_raw 带前缀的已归属单。"""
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
            func.count(FMaintenanceOrder.id),
        )
        .select_from(FMaintenanceOrder)
        .join(MaintenanceSourceOrderAssignment, active)
        .where(
            MaintenanceSourceOrderAssignment.project_id.in_(project_ids),
            FMaintenanceOrder.project_raw.op("~")(r"^预交付[-—－–]"),
        )
        .group_by(MaintenanceSourceOrderAssignment.project_id)
    )
    rows = db.execute(active_orders(statement, FMaintenanceOrder)).all()
    return {pid: int(n) for pid, n in rows}
