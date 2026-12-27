"""所有员工共享资料待办；不向客户端暴露原始工作簿业务字段。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field
from sqlalchemy import Numeric, and_, case, cast, func, or_, select, text, true
from sqlalchemy.orm import selectinload

from app.auth import AuthDep, SessionDep
from app.catalog_task_models import CatalogFieldAudit, CatalogTask
from app.models import PN, SKU, User
from app.people import active_person
from app.schema_base import StrictInput
from app.services.catalog_search import active_catalog, query_parts
from app.services.catalog_tasks import (
    assign,
    completeness,
    completeness_conditions,
    upstream_review_condition,
)
from app.services.gallery import lock_pn

router = APIRouter(tags=["资料待办"])


def sales_record_count():
    """只采用绑定当前 PN 与稳定 part_id 的可信聚合；脏 JSON 不触发强转异常。"""
    snapshot = PN.itsp_snapshot
    count = snapshot["sales_record_count"]
    part = snapshot["part_id"]
    trusted = and_(
        snapshot["status"].as_string() == "exact",
        func.jsonb_typeof(count) == "number",
        count.as_string().op("~")(r"^[0-9]+$"),
        func.jsonb_typeof(part) == "number",
        part.as_string().op("~")(r"^[1-9][0-9]*$"),
        part == snapshot["sales_record_count_part_id"],
        snapshot["sales_record_count_pn_norm"].as_string() == PN.pn_norm,
        func.jsonb_typeof(snapshot["sales_record_count_as_of"]) == "string",
        # 日历和UTC由输入适配器验证；SQL只接受其规范化UTC形状，缺失/脏值不排序。
        snapshot["sales_record_count_as_of"]
        .as_string()
        .op("~")(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{6})?Z$"),
    )
    # COUNT 来自 bigint；用无精度限制 NUMERIC 保留整数，避免浮点/整数溢出。
    return case((trusted, cast(count.as_string(), Numeric)))


@router.get("/catalog-tasks/assignees")
def assignees(database: SessionDep, auth: AuthDep):
    return {
        "items": [
            {"id": user.id, "display_name": user.display_name}
            for user in database.scalars(
                select(User).where(active_person(database)).order_by(User.display_name, User.id)
            )
        ]
    }


@router.get("/catalog-tasks")
def tasks(
    database: SessionDep,
    auth: AuthDep,
    q: Annotated[str, Query(max_length=256)] = "",
    status: Literal["incomplete", "complete", "all"] = "incomplete",
    scope: Literal["default", "all"] = "default",
    assignee: str | None = None,
    reason: Literal["missing", "conflict"] | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    # 鉴权已使用当前会话读取；先结束只读事务，再为count、页面和详情建立同一快照。
    actor_id = auth.user.id
    database.rollback()
    database.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    # 完整度表达式的估算成本会触发 JIT，但短请求的编译成本高于收益。
    # 只作用于本次只读事务，关闭会话后不影响连接池里的其他请求。
    database.execute(text("SET LOCAL jit = off"))
    predicate, _ = query_parts(database, q)
    conditions = list(active_catalog())
    # 保留按 PN 索引求和：刚导入、统计信息未更新时，全表聚合的外连接
    # 可能被估成逐 PN 重扫聚合结果的 nested loop，三万行会超时。
    stock_quantity = (
        select(func.coalesce(func.sum(SKU.qty_on_hand), 0))
        .where(SKU.pn_id == PN.id)
        .correlate(PN)
        .scalar_subquery()
    )
    if scope == "default":
        # 默认人口排除导入的零库存 PN：有库存（好坏件在手合计大于 0）、
        # 上游 needs_review 或已指派任一命中即保留；排序口径不变，
        # 计数与分页共用这里的全部条件（同一 REPEATABLE READ 快照）。
        conditions.append(
            or_(
                stock_quantity > 0,
                upstream_review_condition(),
                CatalogTask.assignee_id.is_not(None),
            )
        )
    if predicate is not None:
        conditions.append(predicate)
    if assignee == "unassigned":
        conditions.append(CatalogTask.assignee_id.is_(None))
    elif assignee:
        try:
            identity = actor_id if assignee == "me" else UUID(assignee)
        except ValueError:
            raise HTTPException(422, "负责人无效") from None
        conditions.append(CatalogTask.assignee_id == identity)
    missing, conflict = completeness_conditions()
    if status == "complete":
        conditions.extend([~missing, ~conflict])
    elif status == "incomplete":
        conditions.append(missing | conflict)
    if reason:
        conditions.append(missing if reason == "missing" else conflict)
    # 总数和页面复用同一份筛选结果，避免将昂贵的完整度谓词执行两遍。
    # 物化结果只保留 ID 和排序键，完整商品及 SKU 仍仅加载当前页。
    matches = (
        select(
            PN.id,
            stock_quantity.label("stock_quantity"),
            sales_record_count().label("sales_count"),
        )
        .outerjoin(CatalogTask, CatalogTask.pn_id == PN.id)
        .where(*conditions)
        .cte("catalog_task_matches")
        .prefix_with("MATERIALIZED")
    )
    count = select(func.count().label("total")).select_from(matches).cte("catalog_task_count")
    selected_page = (
        select(matches)
        .order_by(
            matches.c.stock_quantity.desc(), matches.c.sales_count.desc().nulls_last(), matches.c.id
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
        .cte("catalog_task_page")
    )
    result = database.execute(
        select(PN, CatalogTask, count.c.total)
        .select_from(count)
        .outerjoin(selected_page, true())
        .outerjoin(PN, PN.id == selected_page.c.id)
        .outerjoin(CatalogTask, CatalogTask.pn_id == PN.id)
        .options(selectinload(PN.skus))
        .order_by(
            selected_page.c.stock_quantity.desc(),
            selected_page.c.sales_count.desc().nulls_last(),
            selected_page.c.id,
        )
    ).all()
    # COUNT 始终返回一行；空结果或超末页也必须返回筛选后的总数。
    total = result[0][2]
    rows = [(pn, task) for pn, task, _ in result if pn is not None]
    assignees = {task.assignee_id for _, task in rows if task and task.assignee_id}
    users = {
        user.id: user.display_name
        for user in database.scalars(select(User).where(User.id.in_(assignees)))
    }
    items = []
    for pn, task in rows:
        complete = completeness(pn)
        items.append(
            {
                "pn_id": pn.id,
                "pn_display": pn.pn_display,
                "summary": pn.summary,
                "catalog_revision": pn.catalog_revision,
                "completeness": complete,
                "assignee": (
                    {
                        "id": task.assignee_id,
                        "display_name": users.get(task.assignee_id, "已停用员工"),
                    }
                    if task and task.assignee_id
                    else None
                ),
                "assignment_revision": task.revision if task else 0,
                "updated_at": pn.updated_at,
            }
        )
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


class Assignment(StrictInput):
    expected_revision: int = Field(ge=0)
    assignee_id: UUID | None


@router.post("/pn/{pn_id}/catalog-assignment")
def assignment(pn_id: UUID, payload: Assignment, database: SessionDep, auth: AuthDep):
    pn = lock_pn(database, pn_id)
    task = assign(database, pn, auth.user.id, payload.assignee_id, payload.expected_revision)
    database.commit()
    return {"pn_id": pn.id, "assignee_id": task.assignee_id, "revision": task.revision}


@router.get("/pn/{pn_id}/catalog-audit")
def audit(
    pn_id: UUID,
    database: SessionDep,
    auth: AuthDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    if database.get(PN, pn_id) is None:
        raise HTTPException(404, "PN不存在")
    from sqlalchemy import func

    query = (
        select(CatalogFieldAudit, User.display_name)
        .join(User, User.id == CatalogFieldAudit.actor_id)
        .where(CatalogFieldAudit.pn_id == pn_id)
        .order_by(CatalogFieldAudit.created_at.desc(), CatalogFieldAudit.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = database.execute(query).all()
    return {
        "items": [
            {
                "id": item.id,
                "field": item.field,
                "before": item.before.get("value"),
                "after": item.after.get("value"),
                "actor": {"id": item.actor_id, "display_name": name},
                "catalog_revision": item.catalog_revision,
                "created_at": item.created_at,
            }
            for item, name in rows
        ],
        "total": database.scalar(
            select(func.count())
            .select_from(CatalogFieldAudit)
            .where(CatalogFieldAudit.pn_id == pn_id)
        ),
        "page": page,
        "page_size": page_size,
    }
