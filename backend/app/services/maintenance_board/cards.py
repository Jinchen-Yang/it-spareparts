"""按请求权限渲染卡片及未归属桶。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.security import UserContext
from app.services import maintenance_periods, maintenance_project_identity, project_names
from app.services.maintenance_quantity_review import quantity_review_scope
from app.services.maintenance_board.costs import bundle_from_row, cost_bundle
from app.services.maintenance_board.overview import (
    FACT_FIELDS,
    fact_envelopes,
    window_counts,
    fact_not_imported,
)
from app.services.maintenance_board.rules import (
    UNASSIGNED_BUCKET,
    business_type_code,
    card_status,
    not_imported,
    partial,
    ready,
    restricted,
)


def _manager_display_names(db: Session, usernames: list[str | None]) -> dict[str, str]:
    """账号 → 显示名（批量）。项目经理卡片展示用人名，不用账号串。"""
    from app.models.system import SysUser

    wanted = {u for u in usernames if u}
    if not wanted:
        return {}
    rows = db.execute(
        select(SysUser.username, SysUser.display_name).where(
            SysUser.username.in_(wanted)
        )
    ).all()
    return {u: (d or u) for u, d in rows}


def _card_fields(
    project,
    *,
    can_cost: bool,
    can_contract: bool,
    wbdd_ready: bool,
    contracts: dict | None,
    procured,
    collected,
    cost_ex,
    bundle: dict | None,
    manager_display: str | None = None,
    salesperson: str | None = None,
    expense_cost=None,
    requisition_cost=None,
) -> dict:
    """项目卡的补充字段（REQUIREMENTS #34/#35）。

    成本字段（已知成本、报销/领用成本、成本未税）挂 `data_purchase_cost`；
    合同额/回款/预算/余额挂 `data_profit`：均通过 `is_field_hidden` 判定，不按 role。
    成本率与三态同时依赖两组权限，缺任一均 restricted / None，避免侧信道。
    """
    money_cost = (lambda value: ready(value)) if can_cost else (lambda _v: restricted())
    money_contract = (
        (lambda value: ready(value)) if can_contract else (lambda _v: restricted())
    )
    contract_nos = (contracts or {}).get("contract_nos") or []
    contract_amount = (contracts or {}).get("amount_inc_tax")
    contract_incomplete = bool((contracts or {}).get("contract_incomplete"))
    known_inc = None
    if bundle is not None and bundle.get("state") in {"ready", "partial", "stale"}:
        value = bundle.get("value") or {}
        # 所有行缺价时 known_amount=0 仅是 SQL 聚合单位元。只在至少有一条
        # 已知成本，或项目确实没有需求明细（ready, coverage=None）时计算比例。
        if not (bundle.get("state") == "partial" and not value.get("coverage_pct")):
            known_inc = Decimal(str(value.get("known_amount") or 0))
    ratio = None
    if (
        can_cost
        and can_contract
        and not contract_incomplete
        and contract_amount
        and contract_amount > 0
        and known_inc is not None
    ):
        ratio = (known_inc / contract_amount * Decimal("100")).quantize(Decimal("0.1"))
    status_value = card_status(ratio) if (can_cost and can_contract) else None
    if (
        status_value == "normal"
        and bundle is not None
        and (bundle.get("value") or {}).get("quality") == "incomplete"
    ):
        # 已知下限低于 80% 并不能证明项目正常；补齐缺价后可能直接越线。
        status_value = None
    return {
        # XSDD 销售订单号即归属判定依据（#45）；多合同项目返回多个
        "contract_nos": contract_nos,
        # 2026-08-20 修复：此处曾误填 cmo_name（张冠李戴）。项目经理 =
        # project_manager_id 解析出的账号显示名（无账号回退原值）。
        "project_manager": manager_display
        or (
            getattr(project, "project_manager_id", None)
            if project is not None
            else None
        ),
        # 2026-08-21 客户反馈：卡片改显销售（台账 salesperson 优先，XSDD 众数兜底）；
        # project_manager 字段保留给老消费方兼容，前端不再展示。
        "salesperson": salesperson,
        "contract_amount_inc_tax": (
            restricted()
            if not can_contract
            else (
                partial(contract_amount)
                if contract_incomplete
                else ready(contract_amount)
            )
        ),
        # #51 诚实标注：XSDD 回退层的共用单/缺单提示（台账层恒 false）
        "contract_shared": bool((contracts or {}).get("contract_shared")),
        "contract_incomplete": contract_incomplete,
        "known_apply_cost_ex_tax": (
            (cost_ex or bundle_from_row(0, 0, 0, 0, 0))
            if wbdd_ready and can_cost
            else (restricted() if not can_cost else not_imported())
        ),
        "procured_qty": (
            ready(procured if procured is not None else None)
            if wbdd_ready and project is not None
            else not_imported()
        ),
        # 2026-08-22 客户反馈：报销/已领用成本上卡（金额位，成本权限门控，
        # 无权限 restricted 不泄露）
        "expense_cost_inc_tax": money_cost(expense_cost),
        "requisition_cost_inc_tax": money_cost(requisition_cost),
        "collection_preview_inc_tax": money_contract(collected),
        "cost_ratio_pct": (
            restricted() if not (can_cost and can_contract) else ready(ratio)
        ),
        # 三态只由成本率决定（#43）；算不出来是 None，前端显示「数据不足」
        "card_status": status_value,
    }


def render_cards(
    db: Session, rows, page_inputs: dict, source_states: dict, *, today: date,
    can_cost: bool, can_contract: bool, user_ctx: UserContext,
    payment_complete_ids: set[str] | None,
) -> list[dict]:
    project_ids = [p.project_id for p in rows]
    wbdd_ready = source_states["wbdd"]["readiness"] != "not_imported"
    manager_names = _manager_display_names(db, [p.project_manager_id for p in rows])
    aliases = maintenance_project_identity.aliases_by_project(db, project_ids)
    peer_names = maintenance_project_identity.peer_names_by_project(db, project_ids)

    review_projects = quantity_review_scope(db, user_ctx)
    out_rows = []
    for proj in rows:
        data = page_inputs[proj.project_id]
        orders_n, lines_n = data["counts"]
        # 快照包含完整金额。直接输出的成本信封也必须按当前用户重新遮罩。
        bundle = data["cost"] if can_cost else restricted()
        out_rows.append(
            {
                "project_id": proj.project_id,
                "receipt_return_rate": data["receipt_rate"],
                "quantity_summary": data["quantities"],
                "can_review_quantities": review_projects is None or proj.project_id in review_projects,
                "project_code": proj.project_code,
                "display_name": proj.display_name,
                # 原值 + 档位一起给：用户要能自证「这张卡为什么在 / 为什么不在」。
                "business_type": proj.business_type,
                "business_type_code": business_type_code(proj.business_type),
                "aliases": [
                    name
                    for name in aliases.get(proj.project_id, [])
                    if project_names.display_name_identity(name)
                    != project_names.display_name_identity(proj.display_name)
                ],
                "peer_names": [
                    name
                    for name in peer_names.get(proj.project_id, [])
                    if project_names.display_name_identity(name)
                    != project_names.display_name_identity(proj.display_name)
                ],
                "lifecycle": (
                    # 回款已完成仅在 compute 过该集合的请求⾥出现（payment_complete
                    # 桶或持有合同权限的三桶请求）；lifecycle=all/无权限请求保持
                    # 纯期限口径，避免经⾮门控字段泄露回款状态。
                    "payment_complete"
                    if payment_complete_ids is not None
                    and proj.project_id in payment_complete_ids
                    else maintenance_periods.lifecycle_status(
                        proj.period_from,
                        proj.period_to,
                        today,
                    )
                ),
                # 维保期限主数据（#51）：WBDD 聚合/名称解析回填，台账导入后为台账值
                "period_from": proj.period_from.isoformat()
                if proj.period_from
                else None,
                "period_to": proj.period_to.isoformat() if proj.period_to else None,
                # 归档但仍带单：留在列表里保住母集恒等式，用标记让老板知道它已归档
                "is_archived": not proj.is_active,
                "has_activity_in_window": bool(orders_n),
                "pre_delivery_order_count": data["pre_delivery"],
                "orders_ytd": ready(orders_n) if wbdd_ready else not_imported(),
                "lines_ytd": ready(lines_n) if wbdd_ready else not_imported(),
                "known_apply_cost_inc_tax": (
                    bundle
                    if wbdd_ready
                    else (restricted() if not can_cost else not_imported())
                ),
                **_card_fields(
                    proj,
                    can_cost=can_cost,
                    can_contract=can_contract,
                    wbdd_ready=wbdd_ready,
                    contracts=data["contract"],
                    procured=data["procured"],
                    collected=data["collected"],
                    cost_ex=data["cost_ex"],
                    bundle=bundle,
                    manager_display=manager_names.get(proj.project_manager_id or ""),
                    salesperson=(
                        proj.salesperson
                        if proj.salesperson_override_active
                        else (proj.salesperson or data["sales_mode"])
                    ),
                    expense_cost=data["expense"],
                    requisition_cost=data["requisition"],
                ),
                **fact_envelopes(data["facts"], source_states),
            }
        )
    return out_rows


def unassigned_card(
    db: Session, window: tuple[date, date], *, wbdd_ready: bool, can_cost: bool, can_contract: bool,
) -> dict:
    u_orders, u_lines = window_counts(db, window, unassigned_only=True)
    return {
        "project_id": UNASSIGNED_BUCKET,
        "project_code": UNASSIGNED_BUCKET,
        "display_name": "未归属（待人工确认）",
        "business_type": None,  # 键集与项目行保持一致
        "business_type_code": "unlabeled",
        "aliases": [],
        "peer_names": [],
        "lifecycle": "missing",
        "period_from": None,  # 桶不是项目，没有期限可言
        "period_to": None,
        "is_archived": False,  # 键集与项目行保持一致
        # 未归属桶不是项目，没有可发布的项目收货率；保留同构字段。
        "receipt_return_rate": None,
        "quantity_summary": None,
        "can_review_quantities": False,
        "has_activity_in_window": bool(u_orders),
        "pre_delivery_order_count": 0,
        "orders_ytd": ready(u_orders) if wbdd_ready else not_imported(),
        "lines_ytd": ready(u_lines) if wbdd_ready else not_imported(),
        "known_apply_cost_inc_tax": (
            cost_bundle(
                db, window=window, unassigned_only=True, can_cost=can_cost
            )
            if wbdd_ready
            else (restricted() if not can_cost else not_imported())
        ),
        # 桶不是项目：没有合同/经理/回款可言，一律 not_imported 而非 0
        **_card_fields(
            None,
            can_cost=can_cost,
            can_contract=can_contract,
            wbdd_ready=wbdd_ready,
            contracts=None,
            procured=None,
            collected=None,
            cost_ex=None,
            bundle=None,
            expense_cost=None,
            requisition_cost=None,
        ),
        # 未归属单没有项目口径的三源事实（CKD 靠归属才落项目）——系统「无法知道」，
        # 不是「等于 0」。用 not_imported 信封而非 ready(0)（铁律 5）。
        **{k: fact_not_imported() for k in FACT_FIELDS},
    }
