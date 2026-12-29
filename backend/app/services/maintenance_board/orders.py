"""需求单范围分页与返还汇总展示。"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.business_time import business_today
from app.models.maintenance import FMaintenanceOrder
from app.security import UserContext
from app.services import (
    maintenance_board_store as board_store,
    maintenance_boss_facts,
    maintenance_source_health,
    project_names,
)
from app.services.maintenance_expense_integrity import (
    normalize_contract_no,
    normalized_contract_no_sql,
)
from app.services.query_filters import active_orders
from app.services.maintenance_board.costs import order_cost_bundles, scope_stmt
from app.services.maintenance_board.overview import (
    FACT_FIELDS,
    fact_envelopes,
    fact_not_imported,
)
from app.services.maintenance_board.rules import UNASSIGNED_BUCKET, can_view_cost


def query_project_orders(
    db: Session,
    *,
    return_summary: Callable,
    user_ctx: UserContext,
    project_id: str,
    page: int = 1,
    page_size: int = 20,
    contract_no: str | None = None,
    selected_source_order_id: str | None = None,
) -> dict:
    """单据下钻（project_id 可为 unassigned 伪桶）。

    contract_no（#259）：按需求单挂靠的销售订单 ``linked_sales_order_no`` 归一化
    相等过滤（与报销归属同一把 normalize_contract_no 尺子：去空白、大写、去
    ``XSDD-`` 前缀）；WBDD 单号本身不含 XSDD 号，字符串包含匹配永远为空。
    """
    from app.services.maintenance_order_contact import order_contact

    can_cost = can_view_cost(user_ctx)
    unassigned = project_id == UNASSIGNED_BUCKET
    result, response = _order_page(
        db, project_id, unassigned=unassigned, contract_no=contract_no,
        selected_source_order_id=selected_source_order_id, page=page, page_size=page_size,
    )
    rows = [row[0] for row in result if row[0] is not None]
    if not rows:
        return {**response, "rows": []}
    source_states, fact_totals = board_store.order_inputs(db, project_id, business_today())
    if source_states is None:
        source_states = maintenance_source_health.source_health(db)["sources"]
    if unassigned:
        fact_totals = {}
    elif fact_totals is None:
        fact_totals = maintenance_boss_facts.project_totals(db, project_ids=[project_id])
    # 单据成本与行数一次分组查出（M3-4：禁逐单 N+1）
    order_bundles = order_cost_bundles(db, [o.id for o in rows], can_cost=can_cost)
    return_summaries, return_summary_error = return_summary(db, rows, project_id, unassigned)
    out = []
    for item in result:
        order = item[0]
        if order is None:
            continue
        bundle, line_count = order_bundles[order.id]
        out.append(
            {
                "source_order_id": order.raw_order_id,
                "duplicate_order_no": item.duplicate_order_no,
                **order_contact(order, user_ctx),
                "order_no": order.order_no,
                "order_date": order.order_date.isoformat()
                if order.order_date
                else None,
                "data_status": order.data_status,  # 原样展示（铁律 3）
                "linked_sales_order_no": order.linked_sales_order_no,  # XSDD，合同筛选依据
                "project_raw": order.project_raw,
                "is_pre_delivery": project_names.is_pre_delivery(order.project_raw),
                "line_count": line_count,
                "known_apply_cost_inc_tax": bundle,
                "return_summary": return_summaries.get(order.raw_order_id),
                **({"return_summary_error": return_summary_error}
                   if return_summary_error else {}),
                # 自报四列原样返回；与事实**无判定并排**（M4-4，不产出 mismatch）
                "self_report": {
                    "head_demand_qty": order.head_demand_qty,
                    "head_purchase_qty": order.head_purchase_qty,
                    "head_shipped_qty": order.head_shipped_qty,
                    "head_returned_qty": order.head_returned_qty,
                },
                # facts 是**项目级**卷积（M0-D 粒度下 CKD/RKD 无单据行级键，无法分摊到
                # 单张需求单）。必须显式标注口径，否则与单据级自报列并排会被读成
                # 「这张单发了 800 件」；未归属桶没有项目口径事实，返回 not_imported。
                "facts": (
                    fact_envelopes(fact_totals.get(project_id), source_states)
                    if not unassigned
                    else {k: fact_not_imported() for k in FACT_FIELDS}
                ),
                "facts_scope": None if unassigned else "project",
            }
        )
    return {**response, "rows": out}


def _order_page(
    db: Session, project_id: str, *, unassigned: bool, contract_no: str | None,
    selected_source_order_id: str | None, page: int, page_size: int,
):
    model = FMaintenanceOrder
    # 仅在授权范围内的窄列上排位、判断同号。相同制单日和单号以稳定原单 ID 打破平局。
    base = active_orders(
        select(
            model.id, model.raw_order_id, model.order_no,
            func.row_number().over(order_by=(
                model.order_date.desc().nullslast(), model.order_no, model.raw_order_id,
            )).label("position"),
            (func.count().over(partition_by=model.order_no) > 1).label("duplicate_order_no"),
        ),
        model,
    )
    base = scope_stmt(
        base, project_id=None if unassigned else project_id, unassigned_only=unassigned
    )
    if contract_no is not None:
        base = base.where(
            normalized_contract_no_sql(FMaintenanceOrder.linked_sales_order_no)
            == normalize_contract_no(contract_no)
        )
    scoped = base.cte("scoped_orders")
    totals = select(func.count().label("total")).select_from(scoped).subquery()
    offset = (page - 1) * page_size
    # 以总数为主表，越界时仍能返回实际总数；只取当页的完整单头与下方成本、核对数据。
    query = (
        select(FMaintenanceOrder, scoped.c.duplicate_order_no, totals.c.total)
        .select_from(totals)
        .outerjoin(scoped, scoped.c.position.between(offset + 1, offset + page_size))
        .outerjoin(FMaintenanceOrder, FMaintenanceOrder.id == scoped.c.id)
        .order_by(scoped.c.position)
    )
    # 翻页或改派后复核选中单，只能从同一授权筛选集取标识。请求不携带时保留旧响应形状。
    if selected_source_order_id is not None:
        selected = scoped.alias("selected_order")
        query = query.add_columns(
            selected.c.raw_order_id.label("selected_id"),
            selected.c.order_no.label("selected_no"),
            selected.c.duplicate_order_no.label("selected_duplicate"),
        ).outerjoin(selected, selected.c.raw_order_id == selected_source_order_id)
    result = db.execute(query).all()
    meta = result[0]
    response = {"total": meta.total, "page": page, "page_size": page_size}
    if selected_source_order_id is not None:
        response["selected_order"] = None if meta.selected_id is None else {
            "source_order_id": meta.selected_id,
            "order_no": meta.selected_no,
            "duplicate_order_no": meta.selected_duplicate,
        }
    return result, response
