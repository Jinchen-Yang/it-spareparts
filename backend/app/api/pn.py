"""PN 列表、详情、人工建档及新 PN 同事务补全入队。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.agents.jobs import enqueue_research, record_manual_fields
from app.auth import AuthDep, SessionDep
from app.models import PN, SKU, now_utc
from app.schemas import FillStatus, PnCreate, PnDetail, PnPage, PnUpdate
from app.services.alias_guard import assert_pn_writable, resolve_pn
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
    conditions = [PN.merged_into_id.is_(None)]
    if q.strip():
        normalized = normalize_pn(q)
        alias = database.scalar(select(PN).where(PN.pn_norm == normalized))
        alias_id = resolve_pn(database, alias.id).id if alias else None
        conditions.append(
            or_(
                PN.id == alias_id,
                PN.pn_norm.contains(normalized, autoescape=True),
                PN.brand.icontains(q.strip(), autoescape=True),
                PN.summary.icontains(q.strip(), autoescape=True),
            )
        )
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
        .order_by(PN.created_at.desc(), PN.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return PnPage(
        items=[serialize_pn(item, storage, detail=False) for item in items],
        total=total,
        page=page,
        page_size=page_size,
    )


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


@router.post("", response_model=PnDetail, status_code=201)
def create_pn(payload: PnCreate, database: SessionDep, auth: AuthDep, storage: StorageDep):
    pn = PN(
        **payload.model_dump(),
        pn_norm=normalize_pn(payload.pn_display),
        created_by=auth.user.id,
        skus=[SKU(grade="good"), SKU(grade="bad")],
    )
    database.add(pn)
    try:
        database.flush()
        record_manual_fields(
            pn,
            [
                key
                for key, value in payload.model_dump().items()
                if key in {"brand", "category_major", "category_minor", "summary", "specs"}
                and value
            ],
        )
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
    changed_fields = list(payload.model_dump(exclude_unset=True, exclude={"skus"}))
    assert_pn_writable(database, pn)
    for key, value in payload.model_dump(exclude_unset=True, exclude={"skus"}).items():
        setattr(pn, key, value)
    if payload.skus:
        by_grade = {sku.grade: sku for sku in pn.skus}
        for changed in payload.skus:
            sku = by_grade[changed.grade]
            sku.title = changed.title
            sku.description = changed.description
            sku.desc_status = "confirmed"
            sku.desc_confidence = None
            changed_fields.extend([f"{changed.grade}_title", f"{changed.grade}_description"])
    record_manual_fields(pn, changed_fields)
    pn.fill_status = "confirmed"
    pn.confidence = None
    pn.updated_at = now_utc()
    database.commit()
    return serialize_pn(pn, storage)
