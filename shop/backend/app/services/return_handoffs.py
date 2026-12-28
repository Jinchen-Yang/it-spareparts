"""D-0085。只通过交接视图及函数访问统一契约，实收档位、SN 和余额留在商城。"""

from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import column, exists, func, or_, select, table, text, true
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.catalog_import_models import CatalogImportConflict, CatalogPartLink
from app.schema_base import StrictInput
from app.services import shop_stock, warehouse
from app.services.catalog_mirror import NAMESPACE, lock_mirror
from app.warehouse_models import WarehouseBinding


class Reject(StrictInput):
    request_id: UUID
    version: int = Field(ge=1, le=2_147_483_647, strict=True)


class Receive(Reject):
    quantity: int = Field(ge=1, le=399960, strict=True)
    grade: Literal["good", "bad"]
    serials: list[warehouse.Serial] = Field(default_factory=list, max_length=500)


_FIELDS = (
    "handoff_id",
    "part_id",
    "pn",
    "condition",
    "qty",
    "received_qty",
    "remaining_qty",
    "status",
    "version",
    "created_at",
    "updated_at",
)
_VIEW = table("shop_return_handoffs", *(column(name) for name in _FIELDS), schema="unified")


def _active_links():
    conflict = exists().where(
        CatalogImportConflict.source_namespace == NAMESPACE,
        CatalogImportConflict.status == "open",
        or_(
            CatalogImportConflict.part_id == CatalogPartLink.part_id,
            CatalogImportConflict.pn_id == CatalogPartLink.pn_id,
        ),
    )
    return select(CatalogPartLink.part_id, CatalogPartLink.pn_id).where(
        CatalogPartLink.source_namespace == NAMESPACE,
        CatalogPartLink.status == "active",
        CatalogPartLink.merged_into_part_id.is_(None),
        CatalogPartLink.pn_id.is_not(None),
        ~conflict,
    )


def _with_tracking(rows):
    links = _active_links().subquery()
    return (
        select(rows, WarehouseBinding.tracked)
        .select_from(rows)
        .outerjoin(links, links.c.part_id == rows.c.part_id)
        .outerjoin(
            WarehouseBinding,
            (WarehouseBinding.pn_id == links.c.pn_id)
            & WarehouseBinding.completed
            & WarehouseBinding.local_stock,
        )
    )


def inbox(db: Session, scope: str, page: int, page_size: int):
    query = select(_VIEW)
    if scope == "open":
        query = query.where(_VIEW.c.status.in_(("pending", "partial")))
    # 总数与分页取同一快照，超出末页也返回正确总数。
    filtered = query.cte("filtered")
    counts = select(func.count().label("total")).select_from(filtered).subquery()
    rows = (
        select(filtered)
        .order_by(filtered.c.created_at.desc(), filtered.c.handoff_id.desc())
        .limit(page_size)
        .offset((page - 1) * page_size)
        .subquery()
    )
    tracked = _with_tracking(rows).subquery()
    stmt = (
        select(counts, tracked)
        .select_from(counts.outerjoin(tracked, true()))
        .order_by(tracked.c.created_at.desc(), tracked.c.handoff_id.desc())
    )
    result = db.execute(stmt).mappings().all()
    items = [
        {key: row[key] for key in (*_FIELDS, "tracked")}
        for row in result
        if row["handoff_id"] is not None
    ]
    return dict(items=items, total=result[0]["total"], page=page, page_size=page_size)


def detail(db: Session, handoff_id: UUID):
    stmt = _with_tracking(_VIEW).where(_VIEW.c.handoff_id == handoff_id)
    row = db.execute(stmt).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "找不到交接单")
    return dict(row)


def _linked_pn(db, part_id):
    # 与目录导入、身份变更遵守相同锁序，不能按 PN 文本重新匹配或创建商品。
    lock_mirror(db)
    stmt = _active_links().where(CatalogPartLink.part_id == part_id).with_for_update()
    link = db.execute(stmt).one_or_none()
    if link is None:
        raise HTTPException(409, "该零件未关联有效商城商品或存在目录冲突，请先核对")
    return link.pn_id


def apply(db: Session, actor: UUID, handoff_id: UUID, data: Receive | Reject):
    params = dict(id=handoff_id, version=data.version, actor=actor, key=str(data.request_id))
    if isinstance(data, Receive):
        params["quantity"] = data.quantity
        call = "unified.receive_return(:id, :version, :quantity, :actor, :key)"
    else:
        call = "unified.reject_return(:id, :version, :actor, :key)"
    # PG 函数锁定来源和原单、核实额度和幂等键。库房失败则回滚授权扣减与事件。
    try:
        db.execute(text("SET LOCAL lock_timeout='3s'"))
        statement = text(f"SELECT event_id, replayed, {', '.join(_FIELDS)} FROM {call}")
        row = dict(db.execute(statement, params).mappings().one())
        if isinstance(data, Receive):
            shop_stock.receive_handoff(
                db,
                actor,
                row["event_id"],
                handoff_id,
                data,
                replayed=row["replayed"],
                pn_id=None if row["replayed"] else _linked_pn(db, row["part_id"]),
            )
        db.commit()
        return row
    except (warehouse.WarehouseError, HTTPException):
        db.rollback()
        raise
    except DBAPIError as exc:
        db.rollback()
        state = getattr(exc.orig, "sqlstate", None)
        if state == "P0001":
            raise HTTPException(409, "交接单状态、数量或请求号冲突，请刷新并核对原单") from None
        if state in {"55P03", "40P01", "40001", "57014"}:
            raise HTTPException(503, "交接单或库房正忙，请保留原请求号重试") from None
        raise
