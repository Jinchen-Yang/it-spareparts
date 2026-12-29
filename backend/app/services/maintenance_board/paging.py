"""项目全局排序、业务类型隐藏数及分页。查询已通过范围与金额权限校验。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.models.maintenance import (
    FMaintenanceLine,
    FMaintenanceOrder,
    MaintenanceManualCostOverride,
)
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.services.query_filters import active_orders
from app.services.maintenance_board.budget import budget_overspend_stats
from app.services.maintenance_board.costs import cost_columns
from app.services.maintenance_board.rules import order_date_in_window


def _aggregates(window, sort: str, can_show_budget: bool):
    # 窗口内的每项目计数/成本子查询：既用于 has_activity 过滤，也用于真实排序。
    # 不这么做的话 sort/has_activity 会变成「接收但静默忽略」的假参数——调用方
    # 以为已排序/已筛选，实际拿到的是 project_code 字典序全集。
    active = and_(
        MaintenanceSourceOrderAssignment.source_order_id
        == FMaintenanceOrder.raw_order_id,
        MaintenanceSourceOrderAssignment.is_active.is_(True),
    )
    known_actual_amount, known_estimated_amount, *_ = cost_columns()
    window_stats_stmt = (
        select(
            MaintenanceSourceOrderAssignment.project_id.label("project_id"),
            func.count(func.distinct(FMaintenanceOrder.id)).label("orders_n"),
            (known_actual_amount + known_estimated_amount).label("known_cost"),
        )
        .select_from(FMaintenanceOrder)
        .join(MaintenanceSourceOrderAssignment, active)
        .outerjoin(
            FMaintenanceLine,
            and_(
                FMaintenanceLine.order_id == FMaintenanceOrder.id,
                FMaintenanceLine.is_active.is_(True),
            ),
        )
        .outerjoin(
            MaintenanceManualCostOverride,
            and_(
                MaintenanceManualCostOverride.line_id == FMaintenanceLine.id,
                MaintenanceManualCostOverride.active.is_(True),
            ),
        )
        .where(order_date_in_window(window))
        .group_by(MaintenanceSourceOrderAssignment.project_id)
    )
    window_stats = active_orders(
        window_stats_stmt,
        FMaintenanceOrder,
    ).subquery()
    # sort=attention 的两个注册口径（AB-2）。都做成子查询，排序才是**全量**排序，
    # 而不是「先取一页再排」那种只在当页内成立的假排序。
    return_stats_stmt = (
        select(
            MaintenanceSourceOrderAssignment.project_id.label("project_id"),
            func.coalesce(func.sum(FMaintenanceLine.return_qty), 0).label(
                "demand_return_qty"
            ),
        )
        .select_from(FMaintenanceLine)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .join(MaintenanceSourceOrderAssignment, active)
        .where(FMaintenanceLine.is_active.is_(True))
        .group_by(MaintenanceSourceOrderAssignment.project_id)
    )
    return_stats = active_orders(
        return_stats_stmt,
        FMaintenanceOrder,
    ).subquery()
    budget_stats = (
        budget_overspend_stats()
        if sort == "attention" and can_show_budget
        else None
    )
    return window_stats, return_stats, budget_stats


def _candidates(
    window_stats, return_stats, budget_stats, *, shared: bool, has_activity: bool | None, sort: str,
):
    # 全周期普通排序和成本率排序不依赖明细聚合，避免对全部项目重复扫描。
    candidates = select(MaintenanceProject)
    if not shared or has_activity is not None or sort in ("orders", "known_cost", "attention"):
        candidates = candidates.outerjoin(
            window_stats, window_stats.c.project_id == MaintenanceProject.project_id
        )
    if not shared or sort == "attention":
        candidates = candidates.outerjoin(
            return_stats, return_stats.c.project_id == MaintenanceProject.project_id
        )
    if budget_stats is not None:
        candidates = candidates.outerjoin(
            budget_stats,
            budget_stats.c.project_id == MaintenanceProject.project_id,
        )
    if has_activity is True:
        candidates = candidates.where(func.coalesce(window_stats.c.orders_n, 0) > 0)
    elif has_activity is False:
        candidates = candidates.where(func.coalesce(window_stats.c.orders_n, 0) == 0)
    return candidates


def _sort_columns(sort: str, window_stats, return_stats, budget_stats):
    if sort == "orders":
        order_by = (
            func.coalesce(window_stats.c.orders_n, 0).desc(),
            MaintenanceProject.project_code,
        )
    elif sort == "known_cost":
        order_by = (
            func.coalesce(window_stats.c.known_cost, 0).desc(),
            MaintenanceProject.project_code,
        )
    elif sort == "attention":
        # M0-A 已拍板（AB-2）：注册口径 = ①超预算 ③待返件多。这里按注册口径中
        # **可在 SQL 表达**的两项排序：应返数量（Σ退货列，白名单内）优先，其次本期
        # 单量。预算红黄是成本派生物——无成本权限的账号若让它参与排序，顺序本身
        # 就泄露了金额排名（§6.2 无侧信道），故只有有成本权限时才计入。
        attn = [func.coalesce(return_stats.c.demand_return_qty, 0).desc()]
        if budget_stats is not None:
            attn.insert(0, func.coalesce(budget_stats.c.overspend, 0).desc())
        order_by = (
            *attn,
            func.coalesce(window_stats.c.orders_n, 0).desc(),
            MaintenanceProject.project_code,
        )
    else:
        order_by = (MaintenanceProject.project_code,)
    return order_by


def select_page(
    db: Session, filters: list, *, business_type_clause, window: tuple[date, date],
    shared: bool, has_activity: bool | None, sort: str, can_show_budget: bool,
    ordered_ids_for: Callable[[list[str]], list[str]], page: int, page_size: int,
):
    stats = _aggregates(window, sort, can_show_budget)
    candidates = _candidates(*stats, shared=shared, has_activity=has_activity, sort=sort)
    order_by = _sort_columns(sort, *stats)
    base = candidates.where(*filters)

    total = int(
        db.execute(select(func.count()).select_from(base.subquery())).scalar_one()
    )

    # R5：隐藏必须可计数、可撤销。hidden = 同条件下去掉业务类型子句的候选数 − total，
    # 不能拿全库总数硬减（那样切了期限档之后数字就不对了）。不过滤时不发这条 SQL，
    # 默认路径的 SELECT 条数与改动前一致（perf 基线不动）。
    business_type_hidden = 0
    if business_type_clause is not None:
        wide = candidates.where(*[f for f in filters if f is not business_type_clause])
        business_type_hidden = max(
            0,
            int(
                db.execute(
                    select(func.count()).select_from(wide.subquery())
                ).scalar_one()
            )
            - total,
        )
    # 成本率排序已验证成本和合同权限，卡片沿用排序时的分子和分母。
    # 其他排序仅按当前页及字段权限取数。
    if sort == "cost_ratio" and shared:
        candidate_ids = list(db.scalars(base.with_only_columns(MaintenanceProject.project_id)))
        ordered_ids = ordered_ids_for(candidate_ids)
        page_ids = ordered_ids[(page - 1) * page_size : page * page_size]
        by_id = {
            project.project_id: project
            for project in db.scalars(
                select(MaintenanceProject).where(MaintenanceProject.project_id.in_(page_ids))
            )
        } if page_ids else {}
        rows = [by_id[pid] for pid in page_ids]
    elif sort == "cost_ratio":
        by_id = {p.project_id: p for p in db.scalars(base.order_by(*order_by))}
        ordered_ids = ordered_ids_for(list(by_id))
        rows = [by_id[pid] for pid in ordered_ids[(page - 1) * page_size : page * page_size]]
    else:
        rows = (
            db.execute(
                base.order_by(*order_by).offset((page - 1) * page_size).limit(page_size)
            )
            .scalars()
            .all()
        )
    return rows, total, business_type_hidden
