"""首屏健康、时间窗统计及三源事实展示。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.security import UserContext
from app.services import maintenance_source_health
from app.services.query_filters import active_orders
from app.services.maintenance_board.costs import cost_bundle, scope_stmt
from app.services.maintenance_board.rules import (
    order_date_in_window,
    can_view_cost,
    not_imported,
    partial,
    previous_window,
    ready,
    resolve_window,
    restricted,
)


def health(db: Session) -> dict:
    return maintenance_source_health.source_health(db)


def window_counts(
    db: Session,
    window: tuple[date, date],
    *,
    project_id: str | None = None,
    unassigned_only: bool = False,
    allowed_project_ids: set[str] | None = None,
) -> tuple[int, int]:
    orders_stmt = select(func.count(func.distinct(FMaintenanceOrder.id))).where(
        order_date_in_window(window)
    )
    orders_stmt = scope_stmt(
        orders_stmt,
        project_id=project_id,
        unassigned_only=unassigned_only,
        allowed_project_ids=allowed_project_ids,
    )
    orders_stmt = active_orders(orders_stmt, FMaintenanceOrder)
    lines_stmt = (
        select(func.count(FMaintenanceLine.id))
        .select_from(FMaintenanceLine)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .where(order_date_in_window(window), FMaintenanceLine.is_active.is_(True))
    )
    lines_stmt = scope_stmt(
        lines_stmt,
        project_id=project_id,
        unassigned_only=unassigned_only,
        allowed_project_ids=allowed_project_ids,
    )
    lines_stmt = active_orders(lines_stmt, FMaintenanceOrder)
    return int(db.execute(orders_stmt).scalar_one()), int(
        db.execute(lines_stmt).scalar_one()
    )


def wbdd_imported(db: Session) -> bool:
    """WBDD 源是否已导入。

    未导入时首屏三个指标槽必须显示「尚未导入」而不是 0——「本期需求单 0」会被
    老板读成「本期没人提申请」，与「数据没传」是两件完全不同的事（铁律 5）。
    """
    return (
        maintenance_source_health.source_health(db)["sources"]["wbdd"]["readiness"]
        != "not_imported"
    )


def summary(
    db: Session,
    *,
    user_ctx: UserContext,
    date_from: date | None = None,
    date_to: date | None = None,
    allowed_project_ids: set[str] | None = None,
) -> dict:
    """本期变化：orders_ytd / lines_ytd / 成本五件套 + 环比基期（§4.4）。

    allowed_project_ids 非空 = 本人范围账号：全部计数与成本必须收敛到该范围
    （§6.2「经理 200（范围聚合）」），否则经理会拿到全公司口径，且与 /projects
    的范围不一致导致恒等式必然对不上。
    """
    window = resolve_window(date_from, date_to)
    prev = previous_window(window)
    can_cost = can_view_cost(user_ctx)
    if not wbdd_imported(db):
        empty = {
            "orders_ytd": not_imported(),
            "lines_ytd": not_imported(),
            "known_apply_cost_inc_tax": (
                restricted() if not can_cost else not_imported()
            ),
        }
        return {
            "window": {"from": window[0].isoformat(), "to": window[1].isoformat()},
            **empty,
            "prev_window": {
                "window": {"from": prev[0].isoformat(), "to": prev[1].isoformat()},
                **empty,
            },
        }
    orders, lines = window_counts(db, window, allowed_project_ids=allowed_project_ids)
    prev_orders, prev_lines = window_counts(
        db, prev, allowed_project_ids=allowed_project_ids
    )
    return {
        "window": {"from": window[0].isoformat(), "to": window[1].isoformat()},
        "orders_ytd": ready(orders),
        "lines_ytd": ready(lines),
        "known_apply_cost_inc_tax": cost_bundle(
            db,
            window=window,
            can_cost=can_cost,
            allowed_project_ids=allowed_project_ids,
        ),
        "prev_window": {
            "window": {"from": prev[0].isoformat(), "to": prev[1].isoformat()},
            "orders_ytd": ready(prev_orders),
            "lines_ytd": ready(prev_lines),
            "known_apply_cost_inc_tax": cost_bundle(
                db,
                window=prev,
                can_cost=can_cost,
                allowed_project_ids=allowed_project_ids,
            ),
        },
    }


FACT_FIELDS = ("shipped_qty", "returned_good_qty", "returned_bad_qty")


def fact_not_imported() -> dict:
    """三源事实位的 not_imported 信封。

    键集与 `partial` 对齐（带 `unlinked`）：`rows` 是一个同构数组，桶行与项目行
    的同名字段不能一个有 `unlinked` 一个没有，否则按数组统一取数的调用方在桶行
    上拿到 undefined。
    """
    env = not_imported()
    env["unlinked"] = None
    return env


def fact_envelopes(totals: dict | None, source_states: dict) -> dict:
    """三源事实按各自 readiness 包信封：未导入 → not_imported（绝不 0）。"""
    mapping_ = (
        ("shipped_qty", "ckd", "shipped"),
        ("returned_good_qty", "return_order", "returned_good"),
        ("returned_bad_qty", "rkd_inbound", "returned_bad"),
    )
    out = {}
    for field, source_key, fact_key in mapping_:
        state = source_states[source_key]["readiness"]
        if state == "not_imported":
            out[field] = fact_not_imported()
            continue
        value = (totals or {}).get(fact_key)
        value = value if value is not None else Decimal(0)
        if state == "partial":
            out[field] = partial(
                value, unlinked=source_states[source_key]["unlinked_rows"]
            )
        elif state == "stale":
            env = ready(value)
            env["state"] = "stale"
            env["as_of"] = source_states[source_key]["as_of"]
            out[field] = env
        else:
            out[field] = ready(value)
    return out


def project_window_counts(
    db: Session, window: tuple[date, date], project_ids: list[str]
) -> dict:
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
            func.count(func.distinct(FMaintenanceOrder.id)),
            func.count(FMaintenanceLine.id),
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
        .where(
            MaintenanceSourceOrderAssignment.project_id.in_(project_ids),
            order_date_in_window(window),
        )
        .group_by(MaintenanceSourceOrderAssignment.project_id)
    )
    rows = db.execute(active_orders(statement, FMaintenanceOrder)).all()
    return {pid: (int(o), int(l)) for pid, o, l in rows}
