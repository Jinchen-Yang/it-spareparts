"""预算与待返件关注队列。"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.models.maintenance import FMaintenanceLine, FMaintenanceOrder
from app.models.maintenance_project import MaintenanceProject
from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
from app.security import UserContext
from app.services import (
    maintenance_boss_facts,
    maintenance_cost_quality,
    maintenance_source_health,
)
from app.services.query_filters import active_orders
from app.services.maintenance_board.budget import attention_budget
from app.services.maintenance_board.costs import cost_bundles_by_project
from app.services.maintenance_board.rules import (
    FULL_LIFETIME_START,
    can_view_contract,
    can_view_cost,
    not_imported,
    ready,
)


# 需关注事项 kind 注册表（M3-6）：M0-A 拍板前只搭框架，不预置内容。
# M0-A 已于 2026-08-16 拍板（签署清单 / 增补包 AB-2）：只注册这两类。
# ②归档池件仍在流转、④无参照价占比高、⑤未归属单、⑥快照差异单 **未获选**，不得自行加。
ATTENTION_KINDS: tuple[str, ...] = ("budget_remaining", "pending_return")

# 「多」不设业务阈值——业务只指定了口径，没有指定分界线。因此本队列是**排序取前
# N**（多的排前面），不是「超过某阈值才报警」。响应里显式回传 ranking/threshold，
# 免得下游把它当成阈值告警。预算侧的红黄语义另有出处（budget_decision），沿用。
ATTENTION_RANKING = "budget_status_desc,pending_return_qty_desc"


def _attention_demand(db: Session) -> dict[str, dict]:
    """逐项目的需求侧数量：Σ需求数量 与 Σ退货（应返）数量。

    两列都在 AGGREGATE_SOURCE_COLUMNS 白名单内。**不碰**「已返/待返」这两个
    流转状态列（铁律 3：状态列只展示、不进聚合）——所以"已回收"一律取三源事实，
    不取单据自报。
    """
    active = and_(
        MaintenanceSourceOrderAssignment.source_order_id
        == FMaintenanceOrder.raw_order_id,
        MaintenanceSourceOrderAssignment.is_active.is_(True),
    )
    statement = (
        select(
            MaintenanceSourceOrderAssignment.project_id,
            func.coalesce(func.sum(FMaintenanceLine.qty), 0),
            func.coalesce(func.sum(FMaintenanceLine.return_qty), 0),
        )
        .select_from(FMaintenanceLine)
        .join(FMaintenanceOrder, FMaintenanceOrder.id == FMaintenanceLine.order_id)
        .join(MaintenanceSourceOrderAssignment, active)
        .where(FMaintenanceLine.is_active.is_(True))
        .group_by(MaintenanceSourceOrderAssignment.project_id)
    )
    rows = db.execute(active_orders(statement, FMaintenanceOrder)).all()
    return {
        pid: {"demand_qty": Decimal(d or 0), "demand_return_qty": Decimal(r or 0)}
        for pid, d, r in rows
    }


def _budget_item(project, budget: Decimal, bundle: dict) -> dict | None:
    """①超预算/预算余量。仅红/黄进队列；成本不完整时给 incomplete_cost，不报绿。"""
    from app import config

    value = bundle.get("value") or {}
    summary = {
        "known_cost_total": Decimal(str(value.get("known_amount") or 0)),
        "cost_quality": value.get("quality") or "incomplete",
    }
    decision = maintenance_cost_quality.budget_decision(
        summary, budget=budget, warn_pct=Decimal(str(config.MAINT_BUDGET_WARN_PCT))
    )
    status = decision["decision_status"]
    if status not in ("red", "yellow", "incomplete_cost"):
        return None
    return {
        "kind": "budget_remaining",
        "project_id": project.project_id,
        "project_code": project.project_code,
        "display_name": project.display_name,
        "evidence_link": f"/maintenance/boss-board/projects/{project.project_id}/orders",
        "value": {
            "status": status,
            "budget_inc_tax": budget,
            "known_spend_inc_tax": decision["known_spend_total"],
            "remaining": decision["remaining"],
            "remaining_pct": decision["remaining_pct"],
            # 成本不完整时余量是「已知下限」，不是结论（M0-C/铁律 5）
            "cost_quality": summary["cost_quality"],
        },
    }


def _pending_return_item(
    project, demand: dict, facts: dict | None, rkd_ready: bool
) -> dict | None:
    """③待返件多（既有关注项）。

    P4 尚未接入 #370 的需求单数量摘要。本段保留独立的旧关注项口径，
    不能作为 D-31 第 8 款方案 A 已发布的新待返结论；后续口径收敛另行处理。

    返件率分子 = **返件类**回收（维保拆旧返件＋旧库退返 → RKD 事实 returned_bad），
    分母 = 需求单「需求」数量（业务 2026-08-16 指定，不是领用列）。
    RKD 未导入 → 回收量「无法知道」，返件率与待返件给 not_imported 信封，
    **不按 0 算**（铁律 5）。
    """
    demand_return = demand.get("demand_return_qty") or Decimal(0)
    demand_qty = demand.get("demand_qty") or Decimal(0)
    if demand_return <= 0:
        return None
    recovered = (facts or {}).get("returned_bad") if rkd_ready else None
    if not rkd_ready:
        pending, rate = not_imported(), not_imported()
    else:
        recovered = recovered or Decimal(0)
        pending = ready(demand_return - recovered)
        rate = ready(round(recovered / demand_qty * 100, 1) if demand_qty > 0 else None)
    return {
        "kind": "pending_return",
        "project_id": project.project_id,
        "project_code": project.project_code,
        "display_name": project.display_name,
        "evidence_link": f"/maintenance/boss-board/projects/{project.project_id}/orders",
        "value": {
            "demand_return_qty": demand_return,
            "recovered_return_qty": ready(recovered) if rkd_ready else not_imported(),
            "pending_return_qty": pending,
            "return_rate_pct": rate,
        },
        "_rank": demand_return,
    }


def attention(
    db: Session,
    *,
    user_ctx: UserContext,
    limit: int = 10,
    allowed_project_ids: set[str] | None = None,
) -> dict:
    """需关注队列 ≤10 条（M0-A 已拍板：只有 ①超预算 与 ③待返件多）。

    无成本权限的账号看不到 ①——预算条目本身就是金额派生物，「它在不在队列里」
    已经泄露成本排名，所以整条略去而不是包 restricted 信封（无侧信道）。
    allowed_project_ids 非 None（行键 own_maintenance_projects_only 开）时，
    队列收敛到该范围，不得经「关注事项」泄露他人项目。
    """
    can_cost = can_view_cost(user_ctx)
    can_contract = can_view_contract(user_ctx)
    project_filters = [MaintenanceProject.is_active.is_(True)]
    if allowed_project_ids is not None:
        project_filters.append(
            MaintenanceProject.project_id.in_(allowed_project_ids or {""})
        )
    projects = (
        db.execute(select(MaintenanceProject).where(*project_filters)).scalars().all()
    )
    if not projects:
        return {
            "items": [],
            "registered_kinds": list(ATTENTION_KINDS),
            "ranking": ATTENTION_RANKING,
            "threshold": None,
        }
    project_ids = [p.project_id for p in projects]
    demand = _attention_demand(db)
    facts = maintenance_boss_facts.project_totals(db, project_ids=project_ids)
    rkd_ready = (
        maintenance_source_health.source_health(db)["sources"]["rkd_inbound"][
            "readiness"
        ]
        != "not_imported"
    )

    budget_items: list[dict] = []
    if can_cost and can_contract:
        budgets = attention_budget(db)
        bundles = cost_bundles_by_project(
            db,
            window=(FULL_LIFETIME_START, business_today()),
            project_ids=project_ids,
            can_cost=True,
        )
        for project in projects:
            budget = budgets.get(project.project_id)
            if budget is None or budget <= 0:
                continue  # 无台账合同额 → 谈不上预算余量，不编造
            item = _budget_item(project, budget, bundles.get(project.project_id, {}))
            if item is not None:
                budget_items.append(item)
    _STATUS_WEIGHT = {"red": 0, "yellow": 1, "incomplete_cost": 2}
    budget_items.sort(
        key=lambda i: (_STATUS_WEIGHT[i["value"]["status"]], i["project_code"])
    )

    return_items = [
        item
        for item in (
            _pending_return_item(
                p, demand.get(p.project_id, {}), facts.get(p.project_id), rkd_ready
            )
            for p in projects
        )
        if item is not None
    ]
    return_items.sort(key=lambda i: (-i.pop("_rank"), i["project_code"]))

    items = (budget_items + return_items)[:limit]
    return {
        "items": items,
        "registered_kinds": list(ATTENTION_KINDS),
        "ranking": ATTENTION_RANKING,
        # 显式为 null：业务只给了口径没给分界线，这是排序取前 N，不是阈值告警
        "threshold": None,
    }
