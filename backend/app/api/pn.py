"""PN 列表、详情、人工建档及新 PN 同事务补全入队。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.agents.jobs import enqueue_research, record_manual_fields
from app.auth import AuthDep, SessionDep
from app.models import PN, SKU, ImportBatch, ImportRow, StockTxn, now_utc
from app.schemas import FillStatus, PnCreate, PnDetail, PnPage, PnSuggestions, PnUpdate
from app.services.alias_guard import assert_pn_writable, resolve_pn
from app.services.catalog import catalog_sources, record_manual_catalog_fields, refresh_catalog
from app.services.catalog_search import matched_orders, query_parts
from app.services.gallery import StorageDep
from app.services.pn import normalize_pn
from app.services.product_views import serialize_pn

router = APIRouter(prefix="/pn", tags=["商品"])


@router.get("", response_model=PnPage)
def list_pn(
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    q: Annotated[str, Query(max_length=256)] = "",
    category: Annotated[str | None, Query(max_length=100)] = None,
    missing_image: bool | None = None,
    fill_status: FillStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    conditions = [PN.merged_into_id.is_(None), PN.catalog_active.is_(True)]
    predicate, rank = query_parts(database, q)
    if predicate is not None:
        conditions.append(predicate)
    if category is not None:
        conditions.append(PN.category_major == category)
    if missing_image is not None:
        conditions.append(PN.has_image.is_(not missing_image))
    if fill_status is not None:
        conditions.append(PN.fill_status == fill_status)
    total = database.scalar(select(func.count()).select_from(PN).where(*conditions))
    items = database.scalars(
        select(PN)
        .where(*conditions)
        .options(selectinload(PN.skus), selectinload(PN.images))
        .order_by(rank, PN.created_at.desc(), PN.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return PnPage(
        items=[_search_result(item, storage, q) for item in items],
        total=total,
        page=page,
        page_size=page_size,
    )


def _search_result(pn, storage, q):
    result = serialize_pn(pn, storage, detail=False)
    result.matched_ordered_pns = matched_orders(pn, q)
    return result


@router.get("/suggest", response_model=PnSuggestions)
def suggest_pn(
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
    q: Annotated[str, Query(max_length=256)] = "",
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
):
    if not q.strip() or not q.strip("*? "):
        return PnSuggestions(query=q, items=[])
    predicate, rank = query_parts(database, q)
    items = database.scalars(
        select(PN)
        .where(PN.catalog_active.is_(True), PN.merged_into_id.is_(None), predicate)
        .options(selectinload(PN.skus), selectinload(PN.images))
        .order_by(rank, PN.pn_norm, PN.id)
        .limit(limit)
    ).all()
    return PnSuggestions(query=q, items=[_search_result(pn, storage, q) for pn in items])


@router.get("/lookup", response_model=PnDetail)
def lookup_pn(
    raw: Annotated[str, Query(min_length=1, max_length=256)],
    database: SessionDep,
    auth: AuthDep,
    storage: StorageDep,
):
    pn = database.scalar(
        select(PN)
        .where(PN.pn_norm == normalize_pn(raw))
        .options(selectinload(PN.skus), selectinload(PN.images))
    )
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    if not pn.catalog_active:
        candidates = database.scalars(
            select(PN)
            .where(
                PN.catalog_active.is_(True),
                PN.merged_into_id.is_(None),
                PN.ordered_pns.contains([pn.pn_norm]),
            )
            .order_by(PN.pn_norm)
        ).all()
        raise HTTPException(
            409,
            {
                "message": "该编号作为下单 PN 使用，请搜索并选择实际收到的商品",
                "candidates": [
                    {"id": str(item.id), "pn_display": item.pn_display} for item in candidates
                ],
            },
        )
    return serialize_pn(resolve_pn(database, pn.id), storage)


@router.get("/{pn_id}", response_model=PnDetail)
def get_pn(pn_id: UUID, database: SessionDep, auth: AuthDep, storage: StorageDep):
    pn = database.scalar(
        select(PN).where(PN.id == pn_id).options(selectinload(PN.skus), selectinload(PN.images))
    )
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    if pn.merged_into_id is not None:
        return RedirectResponse(f"/api/pn/{resolve_pn(database, pn.id).id}", status_code=307)
    return serialize_pn(pn, storage)


@router.get("/{pn_id}/sources")
def get_sources(pn_id: UUID, database: SessionDep, auth: AuthDep):
    return catalog_sources(resolve_pn(database, pn_id))


@router.get("/{pn_id}/receipts")
def get_receipts(pn_id: UUID, database: SessionDep, auth: AuthDep):
    pn = resolve_pn(database, pn_id)
    columns = [
        ImportRow.ordered_pn,
        ImportRow.received_pn,
        ImportRow.grade,
        ImportRow.batch_id,
        ImportBatch.file_name.label("batch_name"),
    ]
    items = (
        database.execute(
            select(*columns, func.count().label("quantity"))
            .join(SKU, SKU.id == ImportRow.sku_id)
            .join(ImportBatch, ImportBatch.id == ImportRow.batch_id)
            .where(SKU.pn_id == pn.id, ImportBatch.status == "applied")
            .group_by(*columns)
            .order_by(
                ImportRow.ordered_pn, ImportRow.received_pn, ImportRow.batch_id, ImportRow.grade
            )
        )
        .mappings()
        .all()
    )
    adjustments = (
        database.execute(
            select(StockTxn.id, StockTxn.qty, StockTxn.reason, StockTxn.created_at, SKU.grade)
            .join(SKU, SKU.id == StockTxn.sku_id)
            .where(SKU.pn_id == pn.id, StockTxn.kind == "adjust")
            .order_by(StockTxn.created_at, StockTxn.id)
        )
        .mappings()
        .all()
    )
    return {
        "items": [dict(item) for item in items],
        "adjustments": [dict(item) for item in adjustments],
        "total_quantity": sum(item["quantity"] for item in items),
    }


@router.post("", response_model=PnDetail, status_code=201)
def create_pn(payload: PnCreate, database: SessionDep, auth: AuthDep, storage: StorageDep):
    existing = database.scalar(
        select(PN).where(PN.pn_norm == normalize_pn(payload.pn_display)).with_for_update()
    )
    if existing is not None:
        if existing.catalog_active or existing.merged_into_id is not None:
            raise HTTPException(409, "该 PN 已存在，请打开已有商品")
        pn = existing
        pn.catalog_active = True
    else:
        pn = PN(
            **payload.model_dump(),
            pn_norm=normalize_pn(payload.pn_display),
            created_by=auth.user.id,
            skus=[SKU(grade="good"), SKU(grade="bad")],
        )
        database.add(pn)
    try:
        database.flush()
        record_manual_catalog_fields(
            pn,
            {
                key: value
                for key, value in payload.model_dump().items()
                if key
                in {"brand", "manufacturer", "category_major", "category_minor", "summary", "specs"}
                and value
            },
        )
        refresh_catalog(database, pn)
        enqueue_research(database, pn)
        database.commit()
    except IntegrityError:
        database.rollback()
        raise HTTPException(409, "该 PN 已存在，请打开已有商品") from None
    return serialize_pn(pn, storage)


@router.patch("/{pn_id}", response_model=PnDetail)
def update_pn(
    pn_id: UUID, payload: PnUpdate, database: SessionDep, auth: AuthDep, storage: StorageDep
):
    pn = database.scalar(
        select(PN)
        .where(PN.id == pn_id)
        .options(selectinload(PN.skus), selectinload(PN.images))
        .with_for_update()
    )
    if pn is None:
        raise HTTPException(404, "PN 不存在")
    assert_pn_writable(database, pn)
    changes = {}
    for key, value in payload.model_dump(exclude_unset=True, exclude={"skus"}).items():
        if key == "specs_patch":
            # 显式增量保留编辑期间其他来源更新的参数；None 表示人工清空。
            if value:
                changes["specs"] = value
        elif key == "specs":
            old = pn.specs or {}
            delta = {
                name: value.get(name)
                for name in set(old) | set(value)
                if old.get(name) != value.get(name)
            }
            if delta:
                changes["specs"] = delta
        else:
            # 新客户端仅提交相对表单基线修改过的字段；即使并发来源恰好
            # 写入同值，也必须保留这一次明确的人工决定。
            changes[key] = value
    record_manual_catalog_fields(pn, changes)
    changed_fields = []
    if payload.skus:
        by_grade = {sku.grade: sku for sku in pn.skus}
        for changed in payload.skus:
            sku = by_grade[changed.grade]
            for key in ("title", "description"):
                if key not in changed.model_fields_set:
                    continue
                value = getattr(changed, key)
                setattr(sku, key, value)
                changed_fields.append(f"{changed.grade}_{key}")
                sku.desc_status = "confirmed"
                sku.desc_confidence = None
    record_manual_fields(pn, changed_fields)
    refresh_catalog(database, pn)
    pn.fill_status = "confirmed"
    pn.confidence = None
    pn.updated_at = now_utc()
    database.commit()
    return serialize_pn(pn, storage)
