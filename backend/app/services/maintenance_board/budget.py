"""台账预算完整性与超支排序。"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import and_, func, or_, select, union_all
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    MaintenanceManualCostOverride,
)
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services.query_filters import active_orders
from app.services.maintenance_board.costs import cost_columns
from app.services.maintenance_board.rules import FULL_LIFETIME_START, order_date_in_window


def _current_contract_budget_stats():
    """One current, complete tax-inclusive budget aggregate for every consumer.

    Completeness matches the project read model: at least one current included
    contract, no unmapped current status, no missing included amount, no
    duplicate current relationship for one contract, and no cross-project
    ownership conflict.
    """
    from app.models.maintenance_project import MaintenanceProjectContract

    today = business_today()
    current = and_(
        MaintenanceProjectContract.effective_from <= today,
        or_(
            MaintenanceProjectContract.effective_to.is_(None),
            MaintenanceProjectContract.effective_to > today,
        ),
    )
    counted = and_(
        current,
        MaintenanceProjectContract.included_in_total.is_(True),
    )
    effective = (
        select(
            MaintenanceProjectContract.project_id.label("project_id"),
            MaintenanceProjectContract.contract_id.label("contract_id"),
            MaintenanceProjectContract.contract_no.label("contract_no"),
        )
        .where(counted)
        .cte("boss_current_effective_contract")
    )
    duplicate_by_project = _duplicate_counts(effective)
    conflict_by_project = _conflict_counts(effective)
    base = (
        select(
            MaintenanceProjectContract.project_id.label("project_id"),
            func.count().filter(counted).label("effective_count"),
            func.count()
            .filter(
                and_(
                    current,
                    MaintenanceProjectContract.status_mapping_state != "mapped",
                )
            )
            .label("unmapped_count"),
            func.count()
            .filter(
                and_(
                    counted,
                    MaintenanceProjectContract.amount_inc_tax.is_(None),
                )
            )
            .label("missing_count"),
            func.sum(MaintenanceProjectContract.amount_inc_tax)
            .filter(counted)
            .label("budget"),
        )
        .group_by(MaintenanceProjectContract.project_id)
        .subquery()
    )
    return (
        select(
            base,
            func.coalesce(duplicate_by_project.c.duplicate_count, 0).label(
                "duplicate_count"
            ),
            func.coalesce(conflict_by_project.c.conflict_count, 0).label(
                "conflict_count"
            ),
        )
        .outerjoin(
            duplicate_by_project,
            duplicate_by_project.c.project_id == base.c.project_id,
        )
        .outerjoin(
            conflict_by_project,
            conflict_by_project.c.project_id == base.c.project_id,
        )
        .subquery()
    )


def _duplicate_counts(effective):
    """同一项目下，同一合同 ID 或合同号被重复纳入。"""
    duplicate_contract_ids = (
        select(effective.c.project_id)
        .group_by(effective.c.project_id, effective.c.contract_id)
        .having(func.count() > 1)
    )
    duplicate_contract_nos = (
        select(effective.c.project_id)
        .group_by(effective.c.project_id, effective.c.contract_no)
        .having(func.count() > 1)
    )
    duplicate_contracts = union_all(
        duplicate_contract_ids,
        duplicate_contract_nos,
    ).subquery()
    return (
        select(
            duplicate_contracts.c.project_id,
            func.count().label("duplicate_count"),
        )
        .group_by(duplicate_contracts.c.project_id)
        .subquery()
    )


def _conflict_counts(effective):
    """同一份合同按 ID 或合同号计算有多个项目归属。"""
    conflicting_contract_ids = (
        select(effective.c.contract_id)
        .group_by(effective.c.contract_id)
        .having(func.count(func.distinct(effective.c.project_id)) > 1)
        .subquery()
    )
    conflicting_contract_nos = (
        select(effective.c.contract_no)
        .group_by(effective.c.contract_no)
        .having(func.count(func.distinct(effective.c.project_id)) > 1)
        .subquery()
    )
    conflict_id_projects = (
        select(effective.c.project_id)
        .join(
            conflicting_contract_ids,
            conflicting_contract_ids.c.contract_id == effective.c.contract_id,
        )
        .group_by(effective.c.project_id, effective.c.contract_id)
    )
    conflict_no_projects = (
        select(effective.c.project_id)
        .join(
            conflicting_contract_nos,
            conflicting_contract_nos.c.contract_no == effective.c.contract_no,
        )
        .group_by(effective.c.project_id, effective.c.contract_no)
    )
    conflicting_contracts = union_all(
        conflict_id_projects,
        conflict_no_projects,
    ).subquery()
    return (
        select(
            conflicting_contracts.c.project_id,
            func.count().label("conflict_count"),
        )
        .group_by(conflicting_contracts.c.project_id)
        .subquery()
    )


def _complete_contract_budget(stats):
    """Canonical current-contract completeness gate shared by budget consumers."""
    return and_(
        stats.c.effective_count > 0,
        stats.c.unmapped_count == 0,
        stats.c.missing_count == 0,
        stats.c.duplicate_count == 0,
        stats.c.conflict_count == 0,
        stats.c.budget.is_not(None),
    )


def attention_budget(db: Session) -> dict[str, Decimal]:
    """逐项目的台账合同额（含税）：只认 included_in_total 的合同行。

    口径出处 REQUIREMENTS #8/#31：正式金额列 = amount_inc_tax；是否计入总额由
    台账 included_in_total 明示，**不从 contract_status 文本猜**。
    """
    stats = _current_contract_budget_stats()
    rows = db.execute(
        select(stats.c.project_id, stats.c.budget).where(
            _complete_contract_budget(stats)
        )
    ).all()
    return {pid: Decimal(amount or 0) for pid, amount in rows}


def budget_overspend_stats():
    """逐项目「已知支出 − 台账合同额(含税)」子查询，供 sort=attention 排序用。

    正数=已超；负数=尚有余量。取值口径与 attention() 的 ①一致（合同额只认
    included_in_total，成本取回填含税列），差别只是这里要能进 ORDER BY。
    """
    contract_facts = _current_contract_budget_stats()
    contract = (
        select(contract_facts.c.project_id, contract_facts.c.budget)
        .where(_complete_contract_budget(contract_facts))
        .subquery()
    )
    known_actual_amount, known_estimated_amount, *_ = cost_columns()
    spend_stmt = (
        select(
            MaintenanceSourceOrderAssignment.project_id.label("project_id"),
            (known_actual_amount + known_estimated_amount).label("spend"),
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
        .join(
            MaintenanceSourceOrderAssignment,
            and_(
                MaintenanceSourceOrderAssignment.source_order_id
                == FMaintenanceOrder.raw_order_id,
                MaintenanceSourceOrderAssignment.is_active.is_(True),
            ),
        )
        .where(
            order_date_in_window((FULL_LIFETIME_START, business_today())),
            FMaintenanceLine.is_active.is_(True),
        )
        .group_by(MaintenanceSourceOrderAssignment.project_id)
    )
    spend = active_orders(spend_stmt, FMaintenanceOrder).subquery()
    return (
        select(
            contract.c.project_id.label("project_id"),
            (func.coalesce(spend.c.spend, 0) - contract.c.budget).label("overspend"),
        )
        .select_from(contract)
        .outerjoin(spend, spend.c.project_id == contract.c.project_id)
        .subquery()
    )
