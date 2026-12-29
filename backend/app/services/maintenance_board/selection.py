"""可见项目母集、项目搜索及生命周期筛选。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models.maintenance import FMaintenanceOrder
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services import maintenance_periods
from app.services.query_filters import active_orders
from app.services.maintenance_board.rules import (
    BoardCostContractNotPermitted,
    business_type_clause as build_business_type_clause,
)


def project_filters(
    *, allowed_project_ids: set[str] | None, business_type: str, q_text: str | None,
):
    # 归档项目（is_active=False）**仍带着单**时必须留在列表里：它既不在项目行、
    # 也进不了未归属桶（归属还是活跃的），一旦滤掉，那些单就从看板上凭空消失，
    # §6.2 的母集恒等式跟着不成立——老板看到的总数会因为有人归档了一个项目而
    # 无声变小。已经空掉的归档项目照旧隐藏，不给列表添乱。
    carries_orders = (
        select(1)
        .select_from(MaintenanceSourceOrderAssignment)
        .where(
            MaintenanceSourceOrderAssignment.project_id
            == MaintenanceProject.project_id,
            MaintenanceSourceOrderAssignment.is_active.is_(True),
        )
        .exists()
    )
    filters = [or_(MaintenanceProject.is_active.is_(True), carries_orders)]
    if allowed_project_ids is not None:
        filters.append(MaintenanceProject.project_id.in_(allowed_project_ids or {""}))
    # 业务类型限制返回项目；回款成员计算还需覆盖隐藏计数的候选，见下方。
    business_type_clause = build_business_type_clause(business_type)
    if business_type_clause is not None:
        filters.append(business_type_clause)
    if q_text:
        needle = q_text.strip()
        # 除项目名/编号外还命中 XSDD 合同号（#37：搜项目名、项目单号）
        from app.models.maintenance_project import (
            MaintenanceProjectAlias,
            MaintenanceProjectContract,
        )
        from app.services import maintenance_demands

        by_contract = select(MaintenanceProjectContract.project_id).where(
            MaintenanceProjectContract.contract_no.icontains(needle, autoescape=True)
        )
        by_alias = select(MaintenanceProjectAlias.project_id).where(
            MaintenanceProjectAlias.alias_name.icontains(needle, autoescape=True)
        )
        active_assignment = and_(
            MaintenanceSourceOrderAssignment.source_order_id
            == FMaintenanceOrder.raw_order_id,
            MaintenanceSourceOrderAssignment.is_active.is_(True),
        )
        by_order_salesperson = active_orders(
            select(MaintenanceSourceOrderAssignment.project_id)
            .select_from(FMaintenanceOrder)
            .join(MaintenanceSourceOrderAssignment, active_assignment)
            .where(
                FMaintenanceOrder.salesperson.icontains(needle, autoescape=True),
                maintenance_demands.active_demand_condition(),
            ),
            FMaintenanceOrder,
        )
        filters.append(
            or_(
                MaintenanceProject.project_code.icontains(needle, autoescape=True),
                MaintenanceProject.display_name.icontains(needle, autoescape=True),
                MaintenanceProject.salesperson.icontains(needle, autoescape=True),
                MaintenanceProject.project_id.in_(by_contract),
                MaintenanceProject.project_id.in_(by_alias),
                and_(
                    MaintenanceProject.salesperson_override_active.is_(False),
                    or_(
                        MaintenanceProject.salesperson.is_(None),
                        MaintenanceProject.salesperson == "",
                    ),
                    MaintenanceProject.project_id.in_(by_order_salesperson),
                ),
            )
        )
    return filters, business_type_clause


def restrict_lifecycle(
    db: Session, filters: list, *, today: date, lifecycle: str, can_contract: bool,
    business_type_clause, paid_ids: Callable[[list[str]], set[str]],
) -> set[str] | None:
    lifecycle_expr = maintenance_periods.lifecycle_case(
        MaintenanceProject.period_from,
        MaintenanceProject.period_to,
        as_of=today,
    )
    # —— 回款已完成桶（2026-09-04 客户反馈：回款已完成的项目不用再盯）——
    # 判定复用卡片同一取数（_payment_complete_ids），桶成员与卡片上显示回款
    # 100% 的项目永远是同一批，不另立 SQL 口径。该桶由合同额+回款推得，属于
    # 合同财务数据：无 data_profit 权限的账号请求该桶直接 422，也不做「移出
    # 期限桶」的排除——否则仅凭各桶计数差就能反推哪些项目回款收满。
    payment_complete_ids: set[str] | None = None
    if lifecycle == "payment_complete" and not can_contract:
        raise BoardCostContractNotPermitted()
    if lifecycle == "payment_complete" or (
        lifecycle in ("ongoing", "ended", "missing") and can_contract
    ):
        # Both the selected rows and the hidden count need the same payment
        # membership after clearing only business type. Keep scope/search and
        # lifecycle constraints; one batched calculation serves both queries.
        scoped = [f for f in filters if f is not business_type_clause]
        if lifecycle != "payment_complete":
            scoped.append(lifecycle_expr == lifecycle)
        candidate_ids = list(
            db.execute(select(MaintenanceProject.project_id).where(*scoped)).scalars()
        )
        payment_complete_ids = paid_ids(candidate_ids)
        if lifecycle == "payment_complete":
            filters.append(
                MaintenanceProject.project_id.in_(
                    payment_complete_ids or {"__payment_complete_none__"}
                )
            )
        else:
            filters.append(lifecycle_expr == lifecycle)
            if payment_complete_ids:
                # 回款已完成的项目整体移出三个期限桶（含期限缺失）：不再需要盯。
                filters.append(
                    MaintenanceProject.project_id.not_in(payment_complete_ids)
                )
    elif lifecycle in ("ongoing", "ended", "missing"):
        filters.append(lifecycle_expr == lifecycle)
    return payment_complete_ids
